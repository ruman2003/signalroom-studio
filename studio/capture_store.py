"""Durable capture-time ledger and rolling buffer on the recorder volume."""

import contextlib
from datetime import datetime, timezone
from fractions import Fraction
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import time
import uuid

from .capture_net import CaptureError, checksum, probe_file


def utc():
    return datetime.now(timezone.utc).isoformat()


def exclusive_lock(path, error_code):
    """The OS releases the lock on process exit, including after an unclean stop."""
    handle = path.open("a+b")
    try:
        if os.name == "nt":
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        raise CaptureError(error_code) from None
    return handle


class Ledger:
    def __init__(self, root: Path):
        self.root = root.resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        with self.db() as db:
            db.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS segment(
                  id INTEGER PRIMARY KEY, source TEXT NOT NULL, grant_id TEXT NOT NULL,
                  upstream TEXT NOT NULL, seq INTEGER NOT NULL, epoch TEXT NOT NULL,
                  start_ms INTEGER NOT NULL, end_ms INTEGER NOT NULL,
                  pts INTEGER NOT NULL, timebase TEXT NOT NULL, pts_end_ms INTEGER NOT NULL,
                  codec TEXT NOT NULL, recorded TEXT NOT NULL, received REAL NOT NULL,
                  sha TEXT NOT NULL, nbytes INTEGER NOT NULL, path TEXT NOT NULL,
                  delivered INTEGER NOT NULL DEFAULT 0, removed TEXT,
                  UNIQUE(source,upstream,seq));
                CREATE INDEX IF NOT EXISTS capture_pending ON segment(source,grant_id,delivered,id);
                CREATE TABLE IF NOT EXISTS incident(
                  id INTEGER PRIMARY KEY, source TEXT, at TEXT, code TEXT, detail TEXT);
                CREATE TABLE IF NOT EXISTS delivery(
                  epoch TEXT, start_ms INTEGER, end_ms INTEGER, source TEXT, attempts INTEGER DEFAULT 0,
                  parked INTEGER DEFAULT 0, PRIMARY KEY(epoch,start_ms,end_ms));
            """)

    @contextlib.contextmanager
    def db(self):
        db = sqlite3.connect(self.root / "ledger.sqlite3", timeout=20)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def incident(self, source, code, detail=""):
        with self.db() as db:
            db.execute(
                "INSERT INTO incident(source,at,code,detail) VALUES (?,?,?,?)", (source, utc(), code, detail)
            )

    def grant_for_epoch(self, source_id, epoch):
        with self.db() as db:
            row = db.execute(
                "SELECT grant_id FROM segment WHERE source=? AND epoch=? LIMIT 1", (source_id, epoch)
            ).fetchone()
        if not row:
            raise CaptureError("UNKNOWN_CAPTURE_EPOCH")
        return row["grant_id"]

    def ingest(self, src, upstream: str, seq: int, path: Path):
        # A gateway-owned sealed input is handed off exactly once, including after restart.
        with self.db() as db:
            prior = db.execute(
                "SELECT sha FROM segment WHERE source=? AND upstream=? AND seq=?",
                (src.source_id, upstream, seq),
            ).fetchone()
        if prior:
            if checksum(path) != prior["sha"]:
                raise CaptureError("SEGMENT_ID_COLLISION")
            path.unlink(missing_ok=True)
            return
        if path.stat().st_size > int(os.getenv("MAX_SEGMENT_BYTES", "67108864")):
            raise CaptureError("SEGMENT_SIZE_LIMIT")
        meta = probe_file(path, "mpegts")
        video = next(s for s in meta["streams"] if s["codec_type"] == "video")
        if (
            video["codec_name"] not in ("h264", "hevc")
            or "start_pts" not in video
            or "duration_ts" not in video
        ):
            raise CaptureError("UNSUPPORTED_LIVE_TIMELINE")
        tb = Fraction(video["time_base"])
        pts = int(video["start_pts"])
        pts_ms = round(pts * tb * 1000)
        duration = round(int(video["duration_ts"]) * tb * 1000)
        if not 0 < duration <= 60000:
            raise CaptureError("SEGMENT_DURATION_LIMIT")
        spec = json.dumps(
            [(s["codec_type"], s["codec_name"], s.get("width"), s.get("height")) for s in meta["streams"]]
        )
        store = self.root / "ring" / src.source_id / upstream
        store.mkdir(parents=True, exist_ok=True)
        final = store / f"{seq:09d}.ts"
        # Recovers an orphan created between os.replace() and the database commit.
        if not final.exists():
            tmp = final.with_suffix(".part")
            shutil.copyfile(path, tmp)
            tmp.replace(final)
        digest = checksum(final)
        if digest != checksum(path):
            raise CaptureError("SEGMENT_ID_COLLISION")
        with self.db() as db:
            prev = db.execute(
                "SELECT * FROM segment WHERE source=? ORDER BY id DESC LIMIT 1", (src.source_id,)
            ).fetchone()
            continuity = prev is not None and (
                prev["upstream"] == upstream
                and prev["seq"] + 1 == seq
                and prev["grant_id"] == src.rights_version
                and abs(pts_ms - prev["pts_end_ms"]) <= 80
                and prev["codec"] == spec
            )
            if continuity:
                epoch = prev["epoch"]
                start = max(0, prev["end_ms"] + pts_ms - prev["pts_end_ms"])
            else:
                epoch = str(uuid.uuid4())
                start = 0
                if prev is not None:
                    db.execute(
                        "INSERT INTO incident(source,at,code,detail) VALUES (?,?,?,?)",
                        (src.source_id, utc(), "CAPTURE_DISCONTINUITY", f"{prev['epoch']} -> {epoch}"),
                    )
            db.execute(
                """INSERT INTO segment(source,grant_id,upstream,seq,epoch,start_ms,end_ms,pts,timebase,
                        pts_end_ms,codec,recorded,received,sha,nbytes,path) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    src.source_id,
                    src.rights_version,
                    upstream,
                    seq,
                    epoch,
                    start,
                    start + duration,
                    pts,
                    str(tb),
                    pts_ms + duration,
                    spec,
                    utc(),
                    time.time(),
                    digest,
                    final.stat().st_size,
                    str(final.relative_to(self.root)),
                ),
            )
        path.unlink(missing_ok=True)

    def next_batch(self, src, window_ms: int, flush_after: int):
        with self.db() as db:
            records = db.execute(
                """SELECT * FROM segment WHERE source=? AND grant_id=? AND delivered=0
                ORDER BY id LIMIT 128""",
                (src.source_id, src.rights_version),
            ).fetchall()
        if not records:
            return []
        with self.db() as db:
            inflight = db.execute(
                "SELECT end_ms FROM delivery WHERE epoch=? AND start_ms=? AND parked=0",
                (records[0]["epoch"], records[0]["start_ms"]),
            ).fetchone()
        if inflight:
            return [
                row
                for row in records
                if row["epoch"] == records[0]["epoch"] and row["end_ms"] <= inflight["end_ms"]
            ]
        batch = []
        for row in records:
            if row["epoch"] != records[0]["epoch"]:
                return batch
            batch.append(row)
            if row["end_ms"] - records[0]["start_ms"] >= window_ms:
                return batch
        return batch if records[-1]["received"] <= time.time() - flush_after or len(records) == 128 else []

    def deliver(self, batch, on_window, active):
        first, last = batch[0], batch[-1]
        key = (first["epoch"], first["start_ms"], last["end_ms"])
        with self.db() as db:
            db.execute(
                "INSERT OR IGNORE INTO delivery(epoch,start_ms,end_ms,source) VALUES(?,?,?,?)",
                (*key, first["source"]),
            )
            state = db.execute(
                "SELECT * FROM delivery WHERE epoch=? AND start_ms=? AND end_ms=?", key
            ).fetchone()
        if state["parked"]:
            return False
        stage = self.root / "windows" / first["epoch"]
        stage.mkdir(parents=True, exist_ok=True)
        output = stage / f"{key[1]}-{key[2]}.mp4"
        try:
            if not output.exists():
                # Only validated MPEG-TS files can enter this closed, locally generated concat.
                temp_ts = output.with_suffix(".ts")
                try:
                    with temp_ts.open("wb") as merged:
                        for row in batch:
                            part = self.root / row["path"]
                            if checksum(part) != row["sha"]:
                                raise CaptureError("SEGMENT_CHECKSUM_MISMATCH")
                            with part.open("rb") as inp:
                                shutil.copyfileobj(inp, merged)
                    tmp = output.with_suffix(".part.mp4")
                    subprocess.run(
                        [
                            "ffmpeg",
                            "-hide_banner",
                            "-loglevel",
                            "error",
                            "-nostdin",
                            "-y",
                            "-protocol_whitelist",
                            "file",
                            "-f",
                            "mpegts",
                            "-i",
                            str(temp_ts),
                            "-map",
                            "0:v:0",
                            "-map",
                            "0:a:0?",
                            "-c",
                            "copy",
                            "-movflags",
                            "+faststart",
                            str(tmp),
                        ],
                        check=True,
                        capture_output=True,
                        timeout=60,
                    )
                    probe_file(tmp)
                    tmp.replace(output)
                finally:
                    temp_ts.unlink(missing_ok=True)
                    output.with_suffix(".part.mp4").unlink(missing_ok=True)
            if not active():
                return False
            on_window(first["source"], output, *key)
        except Exception as err:
            with self.db() as db:
                db.execute(
                    """UPDATE delivery SET attempts=attempts+1, parked=(attempts>=2)
                              WHERE epoch=? AND start_ms=? AND end_ms=?""",
                    key,
                )
                if state["attempts"] >= 2:
                    db.executemany("UPDATE segment SET delivered=-1 WHERE id=?", [(r["id"],) for r in batch])
            self.incident(
                first["source"],
                "WINDOW_PARKED" if state["attempts"] >= 2 else "WINDOW_RETRY",
                type(err).__name__,
            )
            return False
        with self.db() as db:
            db.executemany("UPDATE segment SET delivered=1 WHERE id=?", [(r["id"],) for r in batch])
        output.unlink(missing_ok=True)
        return True

    def cleanup(self, ttl: float):
        cutoff = time.time() - ttl
        with self.db() as db:
            old = db.execute(
                "SELECT id,path FROM segment WHERE delivered=1 AND removed IS NULL AND received<? LIMIT 128",
                (cutoff,),
            ).fetchall()
            for row in old:
                (self.root / row["path"]).unlink(missing_ok=True)
                db.execute("UPDATE segment SET removed=? WHERE id=?", (utc(), row["id"]))

    def health(self):
        with self.db() as db:
            return [
                dict(r)
                for r in db.execute("""SELECT source AS source_id,COUNT(*) AS segments, MAX(recorded) AS last_segment_utc,
                SUM(CASE WHEN removed IS NULL THEN nbytes ELSE 0 END) AS ring_bytes,
                SUM(CASE WHEN delivered=0 THEN 1 ELSE 0 END) AS pending_segments,
                SUM(CASE WHEN delivered=-1 THEN 1 ELSE 0 END) AS parked_segments,
                (SELECT COUNT(*) FROM incident i WHERE i.source=s.source AND code='CAPTURE_DISCONTINUITY') AS discontinuities
                FROM segment s GROUP BY source""")
            ]
