"""Index a 90-minute controlled source, restart the index, and report actual stored coverage."""

import argparse
import json
import subprocess
import tempfile
import time
from pathlib import Path

from sqlalchemy import create_engine
from studio import discovery, store as db


def run():
    with tempfile.TemporaryDirectory(prefix="signalroom-vod-") as folder:
        root = Path(folder)
        old_engine, old_data = db.engine, db.DATA
        db.engine = create_engine("sqlite:///" + (root / "index.db").as_posix())
        db.DATA = root
        try:
            source = root / "long.mp4"
            subprocess.run(
                [
                    "ffmpeg",
                    "-nostdin",
                    "-v",
                    "error",
                    "-f",
                    "lavfi",
                    "-i",
                    "color=c=gray:s=128x72:r=1",
                    "-vf",
                    "drawbox=x=30:y=20:w=60:h=20:c=white:t=fill:enable='between(t,5200,5204)'",
                    "-t",
                    "5400",
                    "-threads",
                    "2",
                    "-c:v",
                    "libx264",
                    "-g",
                    "20",
                    "-pix_fmt",
                    "yuv420p",
                    str(source),
                ],
                check=True,
            )
            db.initialize()
            with db.transaction() as c:
                db.register(
                    c,
                    "Original timed fixture",
                    "fixture",
                    "controlled test",
                    "",
                    "Owned synthetic media",
                    db.now() + 86400,
                    [],
                    source_id="test",
                )
            jid = db.import_file(source, "test", "Late visual change")
            with db.engine.connect() as c:
                j = db.one(c, "SELECT * FROM jobs WHERE id=:j", j=jid)
            t = time.monotonic()
            aid = discovery.index_asset(j, source)
            first = time.monotonic() - t
            discovery.index_asset(j, source)
            with db.engine.connect() as c:
                windows = db.one(
                    c,
                    "SELECT COUNT(*) n,SUM(end_ms-start_ms) ms,MAX(end_ms) last_ms FROM discovery_windows WHERE asset_id=:a",
                    a=aid,
                )
                events = db.rows(
                    c,
                    "SELECT category,status,peak_ms FROM discovery_candidates WHERE asset_id=:a ORDER BY peak_ms",
                    a=aid,
                )
            assert (
                windows["n"] == 270 and windows["ms"] == windows["last_ms"] == 5400000
            )
            return {
                "source": "Generated 128x72 1 fps, 90 minutes, no audio; a rectangle appears at 5200 seconds",
                "sha256": j["digest"],
                "windows": windows,
                "candidates": events,
                "first_pass_seconds": round(first, 3),
                "restart_seconds": round(time.monotonic() - t - first, 3),
                "late_change_detected": any(
                    abs(x["peak_ms"] - 5200000) <= 5100 for x in events
                ),
            }
        finally:
            db.engine.dispose()
            db.engine, db.DATA = old_engine, old_data


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    text = json.dumps(run(), indent=2)
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(text + "\n", encoding="utf-8")
    print(text)
