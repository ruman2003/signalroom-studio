"""One transaction creates a reviewed or explicitly guarded intent and its event reservation."""

import hmac
import json
import os
from pathlib import Path

from . import store as db
from .schedule_guard import release_checks
from .schedule_plan import account, event_for, lock_platform, recommendations


def queue(c, j, platform, visibility, version, slot, *, policy=None):
    from .worker import publish_gate

    lock_platform(c, platform)
    acct = account(platform)
    if not acct:
        raise ValueError("NEEDS_AUTH · Configure the destination account")
    if platform == "instagram" and visibility != "public":
        raise ValueError("Instagram requires explicit public visibility")
    existing = db.one(
        c,
        "SELECT id,state FROM intents WHERE job_id=:j AND platform=:p AND account_id=:a",
        j=j["id"],
        p=platform,
        a=acct,
    )
    if existing:
        return existing
    result = json.loads(j["result"])
    event = event_for(c, j, result)
    slot = max(slot, db.now())
    iid = db.uid()
    p = {
        "intent_id": iid,
        "platform": platform,
        "account_id": acct,
        "visibility": visibility,
        "review_version": version,
        "state": "READY",
        "event_id": j["id"],
        "scheduled_at": slot,
        "event_fingerprint": event["fingerprint"],
    }
    if policy:
        p["guarded_policy_id"] = policy["id"]
    if not publish_gate(c, {"job_id": j["id"]}, p, booking=True):
        raise ValueError(
            "Publication blocked by policy, source rights, visibility, or current review"
        )
    media = result.get("video", "")
    if not media or Path(media).name != media:
        raise ValueError("Approved render unavailable")
    path = db.DATA / "renders" / j["id"] / j["result_dir"] / media
    expected = result.get("evidence", {}).get("output_sha256", "")
    if not path.is_file() or not hmac.compare_digest(db.digest_file(path), expected):
        raise ValueError("Approved render hash mismatch")
    prior = db.one(
        c,
        "SELECT id FROM publication_artifacts WHERE digest=:d AND platform=:p AND account_id=:a",
        d=expected,
        p=platform,
        a=acct,
    )
    repeated = db.one(
        c,
        "SELECT intent_id FROM schedule_holds WHERE platform=:p AND account_id=:a AND fingerprint=:f",
        p=platform,
        a=acct,
        f=event["fingerprint"],
    )
    if prior or repeated:
        raise ValueError(
            "This render or underlying event already has a destination intent"
        )
    if policy:
        # Generated solely from verified source-relative timing. No unreviewed source titles, lore or claims.
        seconds = (j["offset_ms"] + event["peak_ms"]) // 1000
        title = f"Gameplay at {seconds // 60}:{seconds % 60:02d}"
        caption = f"Source credit: {db.grant(c, j['source_id'])['name']}. {title} in the recorded session."
    else:
        title = j["title"]
        copy = result.get("evidence", {}).get("copy", {})
        caption = " ".join(
            [copy.get("caption") or title, *copy.get("hashtags", [])]
        ).strip()
    p.update(media_path=str(path), media_sha256=expected, title=title, caption=caption)
    if platform == "instagram":
        p["media_url"] = (
            os.getenv("INSTAGRAM_MEDIA_ORIGIN", "").rstrip("/")
            + "/"
            + expected
            + ".mp4"
        )
    db.execute(
        c,
        "INSERT INTO intents VALUES (:id,:j,:p,:a,'READY',:data,'',0,:slot,:t)",
        id=iid,
        j=j["id"],
        p=platform,
        a=acct,
        data=json.dumps(p),
        slot=slot,
        t=db.now(),
    )
    db.execute(
        c,
        "INSERT INTO publication_artifacts VALUES (:d,:p,:a,:id)",
        d=expected,
        p=platform,
        a=acct,
        id=iid,
    )
    db.execute(
        c,
        "INSERT INTO schedule_holds VALUES (:id,:p,:a,:f,:cat,:s,:slot)",
        id=iid,
        p=platform,
        a=acct,
        f=event["fingerprint"],
        cat=event["category"],
        s=j["source_id"],
        slot=slot,
    )
    db.audit(
        c,
        "Guarded publication queued" if policy else "Publication queued",
        j["id"],
        platform + " · " + visibility,
    )
    return {"id": iid, "state": "READY"}


def guarded_once():
    if os.getenv("APPROVAL_MODE") != "GUARDED_AUTOPUBLISH":
        return False
    with db.transaction() as c:
        policies = db.rows(
            c,
            "SELECT * FROM schedule_policies WHERE active=1 AND expires>:t ORDER BY created",
            t=db.now(),
        )
        for policy in policies:
            p = policy["platform"]
            lock_platform(c, p)
            if release_checks(c, p, policy["visibility"], policy["benchmark_id"]):
                continue
            recs = recommendations(c, p, policy=policy, maximum=1)
            if not recs:
                continue
            r = recs[0]
            suffix = " FOR UPDATE" if db.engine.dialect.name == "postgresql" else ""
            j = db.one(c, "SELECT * FROM jobs WHERE id=:j" + suffix, j=r["job_id"])
            queue(c, j, p, policy["visibility"], r["version"], r["slot"], policy=policy)
            return True
    return False
