"""Independent capture, ingest and delivery loops. Run one supervisor per volume."""

from dataclasses import dataclass
import json
import os
from pathlib import Path
import random
import re
import shutil
import subprocess
import threading
import time
import uuid

from .capture_net import CaptureError, download_url, media_response, _host
from .capture_store import Ledger, exclusive_lock

__all__ = ["CaptureSupervisor", "LiveSource", "CaptureError", "download_url"]
SOURCE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,95}")
SEQUENCE = re.compile(r"[0-9]{9}\.ts")


@dataclass(frozen=True)
class LiveSource:
    source_id: str
    url: str
    rights_version: str = "1"

    def __post_init__(self):
        if (
            not SOURCE_ID.fullmatch(self.source_id)
            or not isinstance(self.rights_version, str)
            or not self.rights_version
        ):
            raise CaptureError("INVALID_SOURCE_IDENTITY")
        if self.url != f"spool://{self.source_id}":
            _host(self.url)


def _epoch_dir(path: Path) -> bool:
    try:
        return str(uuid.UUID(path.name)) == path.name and path.is_dir() and not path.is_symlink()
    except ValueError:
        return False


def segment_writer(folder: Path, seconds: int) -> list[str]:
    return [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-nostdin",
        "-y",
        "-protocol_whitelist",
        "pipe",
        "-f",
        "mpegts",
        "-i",
        "pipe:0",
        "-map",
        "0:v:0",
        "-map",
        "0:a:0?",
        "-c",
        "copy",
        "-f",
        "hls",
        "-hls_time",
        str(seconds),
        "-hls_list_size",
        "3",
        "-hls_flags",
        "temp_file",
        "-hls_segment_filename",
        str(folder / "%09d.ts"),
        str(folder / "index.m3u8"),
    ]


class _Feed:
    def __init__(self, owner, spec):
        self.owner, self.spec = owner, spec
        self.stop = threading.Event()
        self.inbox = owner.root / "inbox" / spec.source_id
        self.inbox.mkdir(parents=True, exist_ok=True)
        self.state = "WAITING_FOR_SOURCE"
        self.last_activity = time.monotonic()
        self.proc = None
        self.threads = []
        self.direct = spec.url.startswith("https://")
        self.last_error = None
        self.faults = {}
        for target in [self.scan, self.deliver] + ([self.pull] if self.direct else []):
            thread = threading.Thread(
                target=self.guarded, args=(target,), name=f"{target.__name__}-{spec.source_id}", daemon=True
            )
            self.threads.append(thread)
            thread.start()

    def guarded(self, target):
        for attempt in range(1, self.owner.retries + 1):
            try:
                target()
                return
            except Exception as err:
                state = "WORKER_PARKED" if attempt == self.owner.retries else "WORKER_RETRY"
                self.faults[target.__name__] = {
                    "state": state,
                    "attempt": attempt,
                    "error": type(err).__name__,
                }
                if self.stop.wait(min(30, 2**attempt)):
                    return

    def incident(self, code):
        if self.last_error != code:
            self.owner.ledger.incident(self.spec.source_id, code)
            self.last_error = code
        self.state = code

    def cancel(self):
        self.stop.set()
        proc = self.proc
        if proc and proc.poll() is None:
            proc.kill()

    def scan(self):
        while not self.stop.is_set():
            try:
                if not self.owner.has_space():
                    self.incident("DISK_BACKPRESSURE")
                else:
                    self.read_sealed()
                    if time.monotonic() - self.last_activity > self.owner.stall:
                        self.incident("CAPTURE_STALLED")
                        proc = self.proc
                        if proc and proc.poll() is None:
                            proc.kill()
            except (OSError, ValueError, RuntimeError) as err:
                self.incident(err.args[0] if isinstance(err, CaptureError) else "SPOOL_READ_ERROR")
            self.stop.wait(self.owner.poll)

    def read_sealed(self):
        # Gateway creates a UUID for each new upstream connection.
        dirs = sorted(filter(_epoch_dir, self.inbox.iterdir()), key=lambda p: (p.stat().st_mtime_ns, p.name))
        for folder in dirs:
            try:
                header = folder / "grant.json"
                if header.is_symlink() or header.stat().st_size > 2048:
                    continue
                marker = json.loads(header.read_text(encoding="utf-8"))
            except (FileNotFoundError, ValueError):
                continue
            if marker != {"source_id": self.spec.source_id, "rights_version": self.spec.rights_version}:
                continue
            for seg in sorted(folder.glob("*.ts")):
                if self.stop.is_set() or not self.owner.has_space():
                    return
                if not SEQUENCE.fullmatch(seg.name) or seg.is_symlink() or not seg.is_file():
                    continue
                try:
                    self.owner.ledger.ingest(self.spec, folder.name, int(seg.stem), seg)
                    self.last_activity = time.monotonic()
                    self.state = "CAPTURING"
                    self.last_error = None
                except CaptureError as err:
                    # Keep rejected bytes and receipt for operator investigation.
                    seg.replace(seg.with_suffix(".rejected"))
                    self.owner.ledger.incident(self.spec.source_id, str(err), f"{folder.name}/{seg.name}")

    def deliver(self):
        while not self.stop.is_set():
            batch = self.owner.ledger.next_batch(self.spec, self.owner.window_ms, self.owner.stall)
            if batch and self.owner.ledger.deliver(
                batch, self.owner.on_window, lambda: not self.stop.is_set()
            ):
                continue
            self.stop.wait(self.owner.poll)

    def pull(self):
        failures = 0
        while not self.stop.is_set() and failures < self.owner.retries:
            if not self.owner.has_space():
                self.incident("DISK_BACKPRESSURE")
                self.stop.wait(self.owner.poll)
                continue
            connected = time.monotonic()
            try:
                with media_response(self.spec.url) as response:
                    if response.getheader("Content-Type", "").split(";")[0].lower().strip() not in (
                        "video/mp2t",
                        "application/octet-stream",
                    ):
                        raise CaptureError("DIRECT_TS_REQUIRED")
                    if self.stop.is_set():
                        return
                    folder = self.inbox / str(uuid.uuid4())
                    folder.mkdir()
                    (folder / "grant.json").write_text(
                        json.dumps(
                            {"source_id": self.spec.source_id, "rights_version": self.spec.rights_version}
                        ),
                        encoding="utf-8",
                    )
                    args = segment_writer(folder, self.owner.segment_seconds)
                    with subprocess.Popen(
                        args, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
                    ) as proc:
                        self.proc = proc
                        self.last_activity = connected
                        try:
                            while not self.stop.is_set() and self.owner.has_space():
                                chunk = response.read1(65536)
                                if not chunk:
                                    break
                                proc.stdin.write(chunk)
                            proc.stdin.close()
                            proc.wait(timeout=8)
                        finally:
                            if proc.poll() is None:
                                proc.kill()
                            self.proc = None
                if self.stop.is_set():
                    return
                self.incident("SOURCE_DISCONNECTED")
            except (CaptureError, OSError, subprocess.SubprocessError) as err:
                if self.stop.is_set():
                    return
                self.incident(str(err) if isinstance(err, CaptureError) else "CAPTURE_PROCESS_ERROR")
            # Only a sustained interval with committed segments resets the retry budget.
            if time.monotonic() - connected > 60 and self.last_activity > connected:
                failures = 0
            failures += 1
            self.stop.wait(min(60, 2**failures) * random.uniform(0.85, 1.15))
        if not self.stop.is_set():
            self.incident("RECORDER_PARKED")


class CaptureSupervisor:
    def __init__(self, root: Path, on_window, *, window_seconds=25, poll_seconds=1, stall_seconds=30):
        self.root = Path(root).resolve()
        self.on_window = on_window
        self.ledger = Ledger(self.root)
        self.window_ms = int(window_seconds * 1000)
        self.poll = poll_seconds
        self.stall = stall_seconds
        self.ttl = int(os.getenv("BUFFER_MINUTES", "15")) * 60
        self.retries = 5
        self.limit = min(5, max(1, int(os.getenv("MAX_LIVE_SOURCES", "4"))))
        self.floor = int(os.getenv("CAPTURE_MIN_FREE_BYTES", "536870912"))
        self.segment_seconds = 5
        self.feeds = {}
        self.lock = threading.Lock()
        self.volume_lock = exclusive_lock(self.root / ".recorder-lock", "RECORDER_VOLUME_IN_USE")
        self.cleanup_due = 0

    def has_space(self):
        return shutil.disk_usage(self.root).free >= self.floor

    def sync(self, permitted):
        specs = list(permitted)
        if len({s.source_id for s in specs}) != len(specs):
            raise CaptureError("DUPLICATE_LIVE_SOURCE")
        desired = {s.source_id: s for s in specs[: self.limit]}
        with self.lock:
            if self.volume_lock.closed:
                raise CaptureError("RECORDER_CLOSED")
            if time.monotonic() >= self.cleanup_due:
                self.ledger.cleanup(self.ttl)
                self.cleanup_due = time.monotonic() + 30
            for name, feed in list(self.feeds.items()):
                if feed.spec != desired.get(name) or feed.stop.is_set():
                    feed.cancel()
                    if not any(t.is_alive() for t in feed.threads):
                        del self.feeds[name]
            for name, spec in desired.items():
                if name not in self.feeds and len(self.feeds) < self.limit:
                    self.feeds[name] = _Feed(self, spec)
            return [s.source_id for s in specs[self.limit :]]

    def health(self):
        rows = {r["source_id"]: r for r in self.ledger.health()}
        with self.lock:
            for name, feed in self.feeds.items():
                row = rows.setdefault(name, {"source_id": name, "segments": 0})
                row["state"] = "STOPPING" if feed.stop.is_set() else feed.state
                row["worker_threads_alive"] = sum(t.is_alive() for t in feed.threads)
                row["worker_faults"] = dict(feed.faults)
        for row in rows.values():
            row.setdefault("state", "PAUSED")
        return list(rows.values())

    def close(self):
        with self.lock:
            feeds = list(self.feeds.values())
            for feed in feeds:
                feed.cancel()
        for feed in feeds:
            for thread in feed.threads:
                thread.join(timeout=12)
        if any(t.is_alive() for f in feeds for t in f.threads):
            raise CaptureError("RECORDER_STOP_TIMEOUT")
        self.volume_lock.close()
