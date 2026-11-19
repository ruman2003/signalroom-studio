"""Receive authorized chat metadata. Keep short-lived keyed hashes, never raw messages."""

import hashlib
import hmac
import json
import math
import os
from collections import Counter
from datetime import datetime

from . import store as db


def receive(headers, raw):
    secret = os.getenv("TWITCH_EVENTSUB_SECRET", "")
    if len(secret) < 32:
        raise PermissionError("EventSub is unconfigured")
    mid = headers.get("twitch-eventsub-message-id", "")
    stamp = headers.get("twitch-eventsub-message-timestamp", "")
    sig = headers.get("twitch-eventsub-message-signature", "")
    expected = (
        "sha256="
        + hmac.new(
            secret.encode(), mid.encode() + stamp.encode() + raw, hashlib.sha256
        ).hexdigest()
    )
    if (
        not mid
        or len(mid) > 200
        or not hmac.compare_digest(expected.encode(), sig.encode())
    ):
        raise PermissionError("Invalid notification signature")
    when = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    if when.tzinfo is None or abs(db.now() - when.timestamp()) > 600:
        raise PermissionError("Stale notification")
    body = json.loads(raw)
    sub = body["subscription"]
    broadcaster = sub["condition"]["broadcaster_user_id"]
    lifecycle = sub["type"] in {"stream.online", "stream.offline"}
    links = json.loads(
        os.getenv(
            "TWITCH_LIFECYCLE_GRANTS" if lifecycle else "TWITCH_CHAT_GRANTS", "{}"
        )
    )
    sid = links.get(broadcaster)
    if (not lifecycle and sub["type"] != "channel.chat.message") or not sid:
        raise PermissionError("Unregistered chat source")
    kind = headers.get("twitch-eventsub-message-type")
    with db.transaction() as c:
        s = db.grant(c, sid, lock=True)
        if not db.allowed(s) or s["kind"] != "live":
            raise PermissionError("Chat source grant expired")
        if kind == "webhook_callback_verification":
            return body["challenge"]
        if kind == "revocation":
            db.audit(
                c, "Chat subscription revoked", sid, str(sub.get("status", "revoked"))
            )
            return None
        if kind != "notification" or (not lifecycle and not s["active"]):
            return None
        e = body["event"]
        if e.get("broadcaster_user_id") != broadcaster:
            raise PermissionError("Chat source mismatch")
        if lifecycle:
            notified = round(when.timestamp() * 1000)
            started = (
                datetime.fromisoformat(e["started_at"].replace("Z", "+00:00"))
                if sub["type"] == "stream.online"
                else when
            )
            if started.tzinfo is None or started.timestamp() > when.timestamp() + 60:
                raise ValueError("Invalid broadcast clock.")
            db.execute(
                c,
                """INSERT INTO stream_transitions VALUES (:id,:sid,:v,:state,:n,:e)
                       ON CONFLICT(message_id) DO NOTHING""",
                id=mid,
                sid=sid,
                v=s["grant_version"],
                state=sub["type"].split(".")[1],
                n=notified,
                e=round(started.timestamp() * 1000),
            )
            return None

        def pseudonym(v):
            return hmac.new(
                secret.encode(), (sid + "/" + v).encode(), hashlib.sha256
            ).hexdigest()

        db.execute(
            c,
            "DELETE FROM chat_observations WHERE at_ms<:old",
            old=(db.now() - 3600) * 1000,
        )
        db.execute(
            c,
            """INSERT INTO chat_observations VALUES (:message,:sid,:v,:ts,:a,:t)
                   ON CONFLICT(message_id) DO NOTHING""",
            message=mid,
            sid=sid,
            v=s["grant_version"],
            ts=round(when.timestamp() * 1000),
            a=pseudonym(e["chatter_user_id"]),
            t=pseudonym(e["message"]["text"].strip().casefold()),
        )
    return None


def score(rows, start_ms, duration_ms):
    """Compare five-second bursts to a preceding two-minute baseline. Deduplicate authors and repeated text."""
    results = []
    for rel in range(0, duration_ms, 5000):
        t = start_ms + rel
        recent = [
            r for r in rows if t <= r["at_ms"] < min(t + 5000, start_ms + duration_ms)
        ]
        authors = Counter(r["author_hash"] for r in recent)
        phrases = Counter(r["text_hash"] for r in recent)
        if (
            len(authors) < 4
            or len(phrases) < 3
            or max(phrases.values()) > len(recent) * 0.5
        ):
            continue
        old = [r for r in rows if t - 120000 <= r["at_ms"] < t]
        base = len(old) / 24
        ratio = len(recent) / max(1, base)
        if ratio >= 3 and len(recent) >= 6:
            entropy = -sum(
                n / len(recent) * math.log2(n / len(recent)) for n in authors.values()
            )
            results.append(
                dict(
                    source_ms=min(duration_ms - 1, rel + 2500),
                    messages_per_minute=12 * len(recent),
                    unique_authors=len(authors),
                    velocity_ratio=round(ratio, 2),
                    author_entropy=round(entropy, 2),
                )
            )
    return results


def signals_for(job):
    with db.engine.connect() as c:
        span = db.one(c, "SELECT * FROM window_alignment WHERE job_id=:j", j=job["id"])
        if not span:
            return []
        start = span["start_utc_ms"]
        length = span["duration_ms"]
        observations = db.rows(
            c,
            """SELECT at_ms,author_hash,text_hash FROM chat_observations
               WHERE source_id=:sid AND grant_version=:v AND at_ms>=:lo AND at_ms<:hi ORDER BY at_ms LIMIT 30000""",
            sid=job["source_id"],
            v=job["grant_version"],
            lo=start - 120000,
            hi=start + length,
        )
    return score(observations, start, length)
