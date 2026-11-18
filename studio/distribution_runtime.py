"""Account cadence and windowed analytics on the shared workflow ledger."""

import json
import os
from datetime import UTC, datetime

from . import store as db
from .distribution import metrics
from .learning import WINDOWS


def cadence(row):
    """Refresh one reservation per intent; serialize all workers for this destination."""
    hourly = max(0, int(os.getenv("PUBLISH_MAX_PER_ACCOUNT_HOUR", "2")))
    daily = max(0, int(os.getenv("PUBLISH_MAX_PER_ACCOUNT_DAY", "8")))
    if not hourly or not daily:
        return False
    with db.transaction() as c:
        if db.engine.dialect.name == "postgresql":
            db.execute(
                c,
                "SELECT pg_advisory_xact_lock(hashtext(:key))",
                key=row["platform"] + "/" + row["account_id"],
            )
        for window, limit in ((3600, hourly), (86400, daily)):
            count = db.one(
                c,
                """SELECT COUNT(*) AS count FROM delivery_slots WHERE platform=:p
                             AND account_id=:a AND reserved_at>:since AND intent_id<>:iid""",
                p=row["platform"],
                a=row["account_id"],
                since=db.now() - window,
                iid=row["id"],
            )
            if count["count"] >= limit:
                return False
        db.execute(
            c,
            """INSERT INTO delivery_slots VALUES (:iid,:p,:a,:t) ON CONFLICT(intent_id)
                         DO UPDATE SET reserved_at=excluded.reserved_at""",
            iid=row["id"],
            p=row["platform"],
            a=row["account_id"],
            t=db.now(),
        )
        return True


def snapshot_due_at(payload, now):
    stamp = payload.get("proof", {}).get("timestamp")
    try:
        dt = datetime.fromisoformat(stamp)
        if dt.tzinfo is None:
            return None
        posted = int(dt.timestamp())
    except (ValueError, TypeError, OverflowError):
        return None
    if posted > now:
        return None
    return posted


def poll_once(*, fetch=metrics):
    with db.transaction() as c:
        lock = " FOR UPDATE SKIP LOCKED" if db.engine.dialect.name == "postgresql" else ""
        row = db.one(
            c,
            """SELECT * FROM intents WHERE state='VERIFIED' AND next_run<=:ts AND leased_until<=:ts
                       ORDER BY next_run LIMIT 1"""
            + lock,
            ts=db.now(),
        )
        if not row:
            return False
        token = db.uid()
        db.execute(
            c,
            "UPDATE intents SET lease=:lease,leased_until=:end WHERE id=:id",
            lease=token,
            end=db.now() + 600,
            id=row["id"],
        )
        recorded = {
            r["age_hours"]
            for r in db.rows(c, "SELECT age_hours FROM metric_windows WHERE intent_id=:id", id=row["id"])
        }
    payload = json.loads(row["payload"])
    # Use verification time solely to schedule observations if the provider omits publication time.
    # The resulting true post age remains null, making these snapshots ineligible for matched experiments.
    posted = snapshot_due_at(payload, db.now())
    verified = int(datetime.fromisoformat(payload["updated_at"]).timestamp())
    anchor = posted if posted is not None else verified
    elapsed = db.now() - anchor
    due = [h for h in WINDOWS if h * 3600 <= elapsed]
    window = due[-1] if due and due[-1] not in recorded else None
    report = None
    if window is not None:
        start = datetime.fromtimestamp(anchor, UTC).date().isoformat()
        report = fetch(row["platform"], row["account_id"], payload["remote_id"], start_date=start)
        report.update(
            window_hours=window, post_age_hours=(db.now() - posted) / 3600 if posted is not None else None
        )
    next_at = next((anchor + h * 3600 for h in WINDOWS if h * 3600 > elapsed), 4102444800)
    with db.transaction() as c:
        changed = db.execute(
            c,
            """UPDATE intents SET next_run=:next,lease='',leased_until=0 WHERE id=:id
                                 AND lease=:token""",
            next=next_at,
            id=row["id"],
            token=token,
        ).rowcount
        if changed and report is not None:
            oid = db.uid()
            db.execute(
                c,
                "INSERT INTO observations VALUES (:o,:i,:t,:d)",
                o=oid,
                i=row["id"],
                t=db.now(),
                d=json.dumps(report),
            )
            db.execute(c, "INSERT INTO metric_windows VALUES (:i,:h,:o)", i=row["id"], h=window, o=oid)
            db.audit(
                c, "Metrics " + report["state"].lower(), row["id"], row["platform"] + " " + str(window) + "h"
            )
    return True
