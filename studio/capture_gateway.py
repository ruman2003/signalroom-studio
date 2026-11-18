"""Receive a creator's MPEG-TS over an authenticated transport's stdin."""

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import uuid

from .capture import CaptureError, LiveSource, segment_writer
from .capture_store import exclusive_lock


def receive(root, spec, incoming, enabled, *, segment_seconds=5):
    """Seal segments atomically. A persistent gateway command is bound to one registry source."""
    if spec.url != f"spool://{spec.source_id}" or not enabled():
        raise CaptureError("INACTIVE_SOURCE_GRANT")
    inbox = Path(root).resolve() / "inbox" / spec.source_id
    inbox.mkdir(parents=True, exist_ok=True)
    with exclusive_lock(inbox / ".gateway-lock", "SENDER_ALREADY_CONNECTED"):
        folder = inbox / str(uuid.uuid4())
        folder.mkdir()
        (folder / "grant.json").write_text(
            json.dumps({"source_id": spec.source_id, "rights_version": spec.rights_version}), encoding="utf-8"
        )
        floor = int(os.getenv("CAPTURE_MIN_FREE_BYTES", "536870912"))
        args = segment_writer(folder, segment_seconds)
        connected = time.time()
        with subprocess.Popen(
            args, stdin=incoming, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        ) as proc:
            try:
                while proc.poll() is None:
                    if not enabled() or shutil.disk_usage(inbox).free < floor:
                        raise CaptureError("GATEWAY_PAUSED")
                    playlist = folder / "index.m3u8"
                    advanced = playlist.stat().st_mtime if playlist.exists() else connected
                    if time.time() - advanced > 30:
                        raise CaptureError("GATEWAY_STALLED")
                    time.sleep(0.5)
                if proc.returncode:
                    raise CaptureError("GATEWAY_INPUT_ERROR")
            finally:
                if proc.poll() is None:
                    proc.kill()


def main():
    from . import store

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--source", required=True, help="Provisioned source ID, fixed by the server-side authorized key"
    )
    args = parser.parse_args()

    def source():
        with store.engine.connect() as conn:
            return store.grant(conn, args.source)

    initial = source()
    if not store.allowed(initial) or not initial["active"] or initial["kind"] != "live":
        parser.exit(2, "INACTIVE_SOURCE_GRANT\n")
    spec = LiveSource(args.source, initial["locator"], initial["grant_version"])

    def enabled():
        current = source()
        return bool(
            store.allowed(current) and current["active"] and current["grant_version"] == spec.rights_version
        )

    try:
        receive(store.DATA / "capture", spec, sys.stdin.buffer, enabled)
    except CaptureError as err:
        parser.exit(2, str(err) + "\n")


if __name__ == "__main__":
    main()
