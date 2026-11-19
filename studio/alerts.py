"""Deliver anonymous operations notices to one explicitly configured HTTPS receiver."""

import os
from urllib.parse import urlsplit
import httpx
from . import store as db


def send_once(transport=httpx.post):
    url = os.getenv("OPS_ALERT_WEBHOOK", "")
    parsed = urlsplit(url)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
    ):
        return False
    with db.transaction() as c:
        suffix = (
            " FOR UPDATE SKIP LOCKED" if db.engine.dialect.name == "postgresql" else ""
        )
        row = db.one(
            c,
            """SELECT * FROM ops_alerts WHERE delivered=0 AND next_ts<=:ts AND attempts<8
                  ORDER BY created LIMIT 1"""
            + suffix,
            ts=db.now(),
        )
        if not row:
            return False
        db.execute(
            c,
            "UPDATE ops_alerts SET attempts=attempts+1,next_ts=:t WHERE id=:id",
            t=db.now() + min(3600, 60 * 2 ** row["attempts"]),
            id=row["id"],
        )
    try:
        r = transport(
            url,
            json={
                "notice_id": row["id"],
                "service": row["service"],
                "event": row["reason"],
                "occurred_at": row["created"],
            },
            headers={"Idempotency-Key": row["id"]},
            timeout=8,
            follow_redirects=False,
        )
        r.raise_for_status()
    except httpx.HTTPError:
        return True
    with db.transaction() as c:
        db.execute(c, "UPDATE ops_alerts SET delivered=1 WHERE id=:id", id=row["id"])
    return True
