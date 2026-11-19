"""Stage 3, 4, then 5 independent replay senders with continuous discovery and full-resolution QC."""

import argparse
import json
from pathlib import Path
from types import SimpleNamespace
from .load_capture import run


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "--smoke", action="store_true", help="Use 12-second capacity smoke runs"
    )
    p.add_argument("--report-dir", type=Path, required=True)
    p.add_argument("--fixture", type=Path, default=Path("fixtures/night-run.mp4"))
    p.add_argument("--scratch", type=Path)
    args = p.parse_args()
    args.report_dir.mkdir(exist_ok=True, parents=True)
    for n, hours in ((3, 2), (4, 8), (5, 24)):
        window = 6 if args.smoke else 25
        result = run(
            SimpleNamespace(
                streams=n,
                seconds=12 if args.smoke else hours * 3600,
                segment=2 if args.smoke else 5,
                window=window,
                bitrate="5M",
                editor=True,
                width=1080,
                fixture=args.fixture,
                scratch=args.scratch,
            )
        )
        result["backlog_gate"] = (
            result["pending_to_analysis_p95_seconds"] or 0
        ) <= max(60, 3 * window) and result["peak_pending_windows"] <= n * 3
        result["passed"] = (
            result["passed"]
            and result["backlog_gate"]
            and all(result["hard_qc_passes"].values())
        )
        dest = args.report_dir / f"load-{n}.json"
        dest.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
        print(f"{n} feeds: {result['passed']}, {dest}", flush=True)
        if not result["passed"]:
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
