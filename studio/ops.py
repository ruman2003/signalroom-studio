"""Worker health and maintenance audit for the one-host deployment."""

import argparse
import json
import shutil
from . import store as db


def check(role):
    with db.engine.connect() as c:
        state = db.one(c, "SELECT ts,value FROM runtime WHERE id=:id", id=role)
        if state and db.now() - state["ts"] < 90:
            return True
        if role == "render":
            return bool(
                db.one(
                    c,
                    "SELECT id FROM jobs WHERE state='PROCESSING' AND leased_until>:ts LIMIT 1",
                    ts=db.now(),
                )
            )
        if role == "distribution":
            return bool(
                db.one(
                    c,
                    "SELECT id FROM intents WHERE leased_until>:ts LIMIT 1",
                    ts=db.now(),
                )
            )
    return False


def main():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("check").add_argument(
        "role", choices=["render", "capture", "distribution"]
    )
    a = sub.add_parser("incident")
    a.add_argument("role", choices=["render", "capture", "distribution", "api"])
    a.add_argument(
        "reason", choices=["watchdog_restart", "watchdog_parked", "backup_finished"]
    )
    sub.add_parser("status")
    sub.add_parser("notify")
    args = parser.parse_args()
    if args.command == "check":
        raise SystemExit(0 if check(args.role) else 1)
    if args.command == "notify":
        from .alerts import send_once

        send_once()
    elif args.command == "incident":
        with db.transaction() as c:
            db.audit(c, "Operations incident", args.role, args.reason)
            db.execute(
                c,
                "INSERT INTO ops_alerts (id,service,reason,created,next_ts) VALUES (:id,:s,:r,:t,:t)",
                id=db.uid(),
                s=args.role,
                r=args.reason,
                t=db.now(),
            )
    else:
        print(
            json.dumps(
                {
                    "free_media_bytes": shutil.disk_usage(db.DATA).free,
                    "healthy": {
                        r: check(r) for r in ("render", "capture", "distribution")
                    },
                }
            )
        )


if __name__ == "__main__":
    main()
