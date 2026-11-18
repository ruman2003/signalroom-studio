"""Encrypted cold backup and fresh-root restore for a local Signalroom SQLite pilot."""

import argparse
from contextlib import ExitStack, closing
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import tempfile

from studio.capture_store import exclusive_lock

TAG = "signalroom-sqlite-pilot-v1"
DATABASES = ("studio.db", "capture/ledger.sqlite3")


class DrillError(ValueError):
    pass


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def root_identity(path):
    return hashlib.sha256(os.fsencode(os.path.normcase(str(path.resolve())))).hexdigest()


def separate(a, b):
    if a.is_relative_to(b) or b.is_relative_to(a):
        raise DrillError("Repository, data root and destination must use separate directory trees.")


def files(root):
    result = {}
    for path in root.rglob("*"):
        if path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction()):
            raise DrillError("The pilot tree contains a link or junction.")
        if path.is_file():
            result[path.relative_to(root).as_posix()] = path
        elif not path.is_dir():
            raise DrillError("The pilot tree contains a special file.")
    return result


def transient(name):
    basename = name.rsplit("/", 1)[-1]
    if basename in {".recorder-lock", ".gateway-lock"}:
        return True
    return any(name == db + suffix for db in DATABASES for suffix in ("-wal", "-shm", "-journal"))


def signature(root):
    return {
        name: (path.stat().st_size, path.stat().st_mtime_ns)
        for name, path in files(root).items()
        if not transient(name)
    }


def sqlite_connect(path, mode):
    return sqlite3.connect(path.as_uri() + "?mode=" + mode, uri=True, timeout=0)


def verified_path(root, path, expected):
    full = (root / path).resolve()
    if not full.is_relative_to(root.resolve()) or not full.is_file() or digest(full) != expected:
        raise DrillError("A database media reference failed its SHA-256 check.")


def validate(root):
    summary = {"databases": [], "job_inputs": 0, "renders": 0, "ring_segments": 0}
    for db in DATABASES:
        path = root / db
        if not path.exists() and db == DATABASES[1]:
            continue
        with closing(sqlite_connect(path, "ro")) as conn:
            conn.row_factory = sqlite3.Row
            if (
                conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok"
                or conn.execute("PRAGMA foreign_key_check").fetchone()
            ):
                raise DrillError("SQLite integrity or foreign-key checks failed.")
            if db == DATABASES[0]:
                # Checking DB-to-media references also catches a consistently backed-up broken source tree.
                for row in conn.execute("SELECT id,asset,digest,result_dir,result FROM jobs"):
                    verified_path(root / "assets", row["asset"], row["digest"])
                    summary["job_inputs"] += 1
                    result = json.loads(row["result"])
                    if row["result_dir"] and result.get("video"):
                        base = root / "renders" / row["id"] / row["result_dir"]
                        if not base.resolve().is_relative_to(root.resolve()):
                            raise DrillError("Invalid render directory.")
                        verified_path(base, result["video"], result["evidence"]["output_sha256"])
                        summary["renders"] += 1
            else:
                for row in conn.execute("SELECT path,sha FROM segment WHERE removed IS NULL"):
                    verified_path(root / "capture", row["path"], row["sha"])
                    summary["ring_segments"] += 1
            summary["databases"].append(db)
    return summary


class Restic:
    def __init__(self, repo, password_file, binary):
        self.repo = Path(repo).resolve()
        self.password_file = Path(password_file).resolve(strict=True)
        separate(self.repo, self.password_file)
        if not self.password_file.is_file() or not self.password_file.stat().st_size:
            raise DrillError("A nonempty external password file is required.")
        self.binary = binary

    def run(self, *args, cwd=None):
        environment = {k: v for k, v in os.environ.items() if not k.startswith("RESTIC_")}
        res = subprocess.run(
            [
                str(self.binary),
                "-r",
                str(self.repo),
                "--password-file",
                str(self.password_file),
                "--no-cache",
                "--json",
                *args,
            ],
            cwd=cwd,
            env=environment,
            capture_output=True,
            text=True,
        )
        if res.returncode:
            raise DrillError(f"restic {args[0]} failed with exit code {res.returncode}.")
        return res.stdout

    def ensure(self):
        if not (self.repo / "config").is_file():
            if self.repo.exists() and any(self.repo.iterdir()):
                raise DrillError("Refusing to initialize a nonempty repository directory.")
            self.repo.mkdir(parents=True, exist_ok=True)
            self.run("init")


def backup(data, restic, *, writers_stopped):
    if not writers_stopped:
        raise DrillError("Stop all pilot writers and confirm --writers-stopped.")
    data = Path(data).resolve(strict=True)
    separate(data, restic.repo)
    separate(data, restic.password_file)
    if not (data / "studio.db").is_file():
        raise DrillError("Expected a local SQLite pilot containing studio.db.")
    before = signature(data)
    with tempfile.TemporaryDirectory(prefix="signalroom-cold-stage-") as stage_name:
        stage = Path(stage_name)
        tree = stage / "data"
        tree.mkdir()
        with ExitStack() as locks:
            # SQLite write reservations decline an active writer. Read-only connections
            # take logical DB snapshots including committed WAL. No application rows are written.
            for db in DATABASES:
                path = data / db
                if path.exists():
                    conn = locks.enter_context(closing(sqlite_connect(path, "rw")))
                    try:
                        conn.execute("BEGIN IMMEDIATE")
                    except sqlite3.OperationalError:
                        raise DrillError(
                            "A SQLite writer is active. Stop every writer before backing up."
                        ) from None
            capture = data / "capture"
            if capture.is_dir():
                locks.enter_context(exclusive_lock(capture / ".recorder-lock", "CAPTURE_WRITER_ACTIVE"))
                for lock in (capture / "inbox").glob("*/.gateway-lock"):
                    locks.enter_context(exclusive_lock(lock, "CAPTURE_GATEWAY_ACTIVE"))
            for name in before:
                src, dst = data / name, tree / name
                dst.parent.mkdir(parents=True, exist_ok=True)
                if name in DATABASES:
                    with (
                        closing(sqlite_connect(src, "ro")) as reader,
                        closing(sqlite3.connect(dst)) as output,
                    ):
                        reader.backup(output)
                        output.execute("PRAGMA journal_mode=DELETE")
                else:
                    shutil.copy2(src, dst)
            if before != signature(data):
                raise DrillError("Pilot files changed during the snapshot.")
            for name in before:
                if name not in DATABASES and digest(tree / name) != digest(data / name):
                    raise DrillError("Source and staged media hashes differed.")
        summary = validate(tree)
        records = {
            name: {"bytes": path.stat().st_size, "sha256": digest(path)}
            for name, path in sorted(files(tree).items())
        }
        manifest = {
            "format": TAG,
            "created_utc": datetime.now(timezone.utc).isoformat(),
            "files": records,
            "checks": summary,
            "original_root": root_identity(data),
            "root_parents": [root_identity(p) for p in data.parents],
        }
        (stage / "manifest.json").write_text(json.dumps(manifest, sort_keys=True), encoding="utf-8")
        restic.ensure()
        output = restic.run(
            "backup", "--host", "signalroom-pilot", "--tag", TAG, "data", "manifest.json", cwd=stage
        )
        result = next(
            (e for e in map(json.loads, output.splitlines()) if e.get("message_type") == "summary"), {}
        )
        snapshot = result.get("snapshot_id")
        if not snapshot:
            raise DrillError("restic did not return a snapshot ID.")
        return {"snapshot": snapshot, "file_count": len(records), "checks": summary}


def restore(target, restic, snapshot="latest"):
    target = Path(target).resolve()
    separate(target, restic.repo)
    separate(target, restic.password_file)
    if target.exists():
        raise DrillError("Restore requires a fresh destination path.")
    snaps = json.loads(restic.run("snapshots", "--tag", TAG, "--host", "signalroom-pilot"))
    candidates = [
        s
        for s in (snaps or [])
        if snapshot == "latest" or s["id"] == snapshot or s.get("short_id") == snapshot
    ]
    if not candidates or (snapshot != "latest" and len(candidates) != 1):
        raise DrillError("No matching pilot snapshot.")
    selected = max(candidates, key=lambda s: s["time"])["id"]
    manifest = json.loads(restic.run("dump", selected, "/manifest.json"))
    if manifest.get("original_root") in {
        root_identity(p) for p in (target, *target.parents)
    } or root_identity(target) in manifest.get("root_parents", []):
        raise DrillError("Select a fresh root distinct from the original pilot tree.")
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent, prefix=".signalroom-restore-") as staging:
        stage = Path(staging)
        restic.run("restore", selected, "--target", str(stage), "--verify")
        files(stage)  # Reject links before opening the restored manifest.
        if json.loads((stage / "manifest.json").read_text(encoding="utf-8")) != manifest:
            raise DrillError("Restored manifest differs from the selected snapshot.")
        tree = stage / "data"
        actual = {
            name: {"bytes": path.stat().st_size, "sha256": digest(path)}
            for name, path in sorted(files(tree).items())
        }
        if manifest["format"] != TAG or actual != manifest["files"]:
            raise DrillError("Restored files failed manifest verification.")
        summary = validate(tree)
        if summary != manifest["checks"]:
            raise DrillError("Restored database evidence differs from the recorded snapshot.")
        # Reserve the new root only after all media and SQL checks pass.
        if target.exists():
            raise DrillError("The restore destination appeared during validation.")
        tree.rename(target)
    return {"snapshot": selected, "file_count": len(actual), "checks": summary}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--restic", default="restic")
    parser.add_argument("--repository", type=Path, required=True)
    parser.add_argument("--password-file", type=Path, required=True)
    sub = parser.add_subparsers(dest="command", required=True)
    save = sub.add_parser("backup")
    save.add_argument("--data", type=Path, required=True)
    save.add_argument("--writers-stopped", action="store_true")
    load = sub.add_parser("restore")
    load.add_argument("--to", type=Path, required=True)
    load.add_argument("--snapshot", default="latest")
    args = parser.parse_args()
    try:
        repository = Restic(args.repository, args.password_file, args.restic)
        result = (
            backup(args.data, repository, writers_stopped=args.writers_stopped)
            if args.command == "backup"
            else restore(args.to, repository, args.snapshot)
        )
    except (OSError, ValueError, sqlite3.DatabaseError) as err:
        parser.exit(1, str(err) + "\n")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
