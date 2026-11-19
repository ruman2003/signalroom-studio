"""Scoped posting windows, observed performance and immutable event reservations."""

import json
import math
import os
from collections import Counter, defaultdict
from datetime import datetime
from statistics import median
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import store as db
from .discovery import asset_key
from .schedule_benchmark import digest


def account(platform):
    if platform not in {"youtube", "instagram"}:
        raise ValueError("Unknown destination")
    return os.getenv(
        "YOUTUBE_CHANNEL_ID" if platform == "youtube" else "INSTAGRAM_ACCOUNT_ID", ""
    )


def preferences(c, platform):
    return db.one(
        c, "SELECT * FROM schedule_preferences WHERE platform=:p", p=platform
    ) or {
        "platform": platform,
        "timezone": "UTC",
        "start_hour": 0,
        "end_hour": 24,
        "minimum_gap": 60,
        "version": 0,
    }


def save_preferences(c, platform, tz, start, end, gap, version):
    account(platform)
    try:
        ZoneInfo(tz)
    except (ZoneInfoNotFoundError, ValueError):
        raise ValueError(
            "Choose an installed IANA timezone, such as UTC or Asia/Kolkata"
        ) from None
    if (
        not 0 <= start < 24
        or not 0 <= end <= 24
        or start == end
        or not 5 <= gap <= 1440
    ):
        raise ValueError("Choose a nonempty window and a 5–1440 minute gap")
    lock_platform(c, platform)
    if preferences(c, platform)["version"] != version:
        raise ValueError("The schedule changed. Reload before saving")
    db.execute(
        c,
        """INSERT INTO schedule_preferences VALUES (:p,:tz,:a,:b,:g,:v) ON CONFLICT(platform)
                 DO UPDATE SET timezone=excluded.timezone,start_hour=excluded.start_hour,
                 end_hour=excluded.end_hour,minimum_gap=excluded.minimum_gap,version=excluded.version""",
        p=platform,
        tz=tz,
        a=start,
        b=end,
        g=gap,
        v=version + 1,
    )
    db.audit(c, "Posting window changed", platform, tz)
    return preferences(c, platform)


def lock_platform(c, platform):
    if db.engine.dialect.name == "postgresql":
        db.execute(
            c,
            "SELECT pg_advisory_xact_lock(hashtext(:key))",
            key="schedule/" + platform,
        )


def event_for(c, j, result):
    peak = result.get("evidence", {}).get("story", {}).get("peak_ms", -1)
    start = result.get("start_ms", 0)
    end = result.get("end_ms", 0)
    row = db.one(
        c,
        """SELECT * FROM discovery_candidates WHERE asset_id=:a AND peak_ms>=:start AND peak_ms<:end
                   ORDER BY ABS(peak_ms-:peak), score DESC, id LIMIT 1""",
        a=asset_key(j),
        start=start,
        end=end,
        peak=peak,
    )
    if row:
        return {
            "id": row["id"],
            "fingerprint": row["fingerprint"],
            "category": row["category"],
            "status": row["reviewed"] or row["status"],
            "peak_ms": row["peak_ms"],
        }
    return {
        "id": None,
        "fingerprint": digest([j["digest"], peak]),
        "category": "unclassified",
        "status": "UNCERTAIN",
        "peak_ms": peak,
    }


def committed(c, platform, acct):
    # Old intents predate slot reservations. Use the best corresponding dispatch time for spacing.
    rows = db.rows(
        c,
        """SELECT i.created,i.state,i.next_run,h.slot,h.category,h.source_id,h.fingerprint
                    FROM intents i LEFT JOIN schedule_holds h ON h.intent_id=i.id WHERE i.platform=:p AND i.account_id=:a
                    AND (i.created>=:past OR i.next_run BETWEEN :now AND :horizon OR h.slot>=:past)""",
        p=platform,
        a=acct,
        past=db.now() - 86400,
        now=db.now(),
        horizon=db.now() + 8 * 86400,
    )
    for r in rows:
        r["slot"] = r["slot"] or (
            r["next_run"] if r["state"] == "READY" else r["created"]
        )
    return rows


def history(c, platform, acct, tz):
    rows = db.rows(
        c,
        """SELECT i.payload,o.data FROM observations o JOIN metric_windows w ON w.observation_id=o.id
                  JOIN intents i ON i.id=o.intent_id WHERE i.platform=:p AND i.account_id=:a AND i.state='VERIFIED'
                  AND w.age_hours=24 AND o.ts>=:t""",
        p=platform,
        a=acct,
        t=db.now() - 90 * 86400,
    )
    cohorts = defaultdict(list)
    for r in rows:
        p, obs = json.loads(r["payload"]), json.loads(r["data"])
        proof = p.get("proof", {})
        if (
            proof.get("verification_transport") != "provider_https"
            or p.get("visibility") != "public"
        ):
            continue
        value = obs.get("values", {}).get(
            "viewCount" if platform == "youtube" else "views"
        )
        age = obs.get("post_age_hours")
        if (
            type(value) not in (int, float)
            or not math.isfinite(value)
            or value < 0
            or age is None
            or not 24 <= age <= 27.6
        ):
            continue
        try:
            stamp = datetime.fromisoformat(proof["timestamp"])
            if stamp.tzinfo is not None:
                cohorts[stamp.astimezone(tz).hour].append(float(value))
        except (KeyError, ValueError, TypeError):
            continue
    # Limit adaptation to hours supported by independent posts at comparable exposure.
    return {
        h: (median(vals), len(vals)) for h, vals in cohorts.items() if len(vals) >= 3
    }


def within_window(ts, prefs):
    hour = datetime.fromtimestamp(ts, ZoneInfo(prefs["timezone"])).hour
    start, end = prefs["start_hour"], prefs["end_hour"]
    return start <= hour < end if start < end else (hour >= start or hour < end)


def cadence_allows(ts, around, span, limit):
    endpoints = [ts] + [t for t in around if ts < t < ts + span]
    return all(
        sum(end - span < t <= end for t in around) + 1 <= limit for end in endpoints
    )


def slot_options(prefs, reservations, histories, now, expiry):
    tz = ZoneInfo(prefs["timezone"])
    times = sorted(r["slot"] for r in reservations)
    gap = prefs["minimum_gap"] * 60
    hour_cap = max(0, int(os.getenv("PUBLISH_MAX_PER_ACCOUNT_HOUR", "2")))
    day_cap = max(0, int(os.getenv("PUBLISH_MAX_PER_ACCOUNT_DAY", "8")))
    if min(hour_cap, day_cap) == 0:
        return None
    first = ((now + 899) // 900) * 900
    matches = []
    for ts in range(first, min(now + 7 * 86400, expiry), 900):
        if not within_window(ts, prefs) or any(abs(ts - t) < gap for t in times):
            continue
        # Inserting a slot must preserve earlier AND later reservations' sliding windows.
        around = [t for t in times if ts - 86400 < t < ts + 86400]

        if not cadence_allows(ts, around, 3600, hour_cap) or not cadence_allows(
            ts, around, 86400, day_cap
        ):
            continue
        if matches and ts - matches[0][0] >= 6 * 3600:
            break
        score, n = histories.get(datetime.fromtimestamp(ts, tz).hour, (0, 0))
        matches.append((ts, score, n))
    return max(matches, key=lambda x: (x[1], -x[0])) if matches else None


def recommendations(c, platform, *, policy=None, maximum=30):
    now = db.now()
    acct = account(platform)
    prefs = preferences(c, platform)
    bookings = committed(c, platform, acct)
    perf = history(c, platform, acct, ZoneInfo(prefs["timezone"]))
    jobs = db.rows(
        c,
        """SELECT j.* FROM jobs j JOIN sources s ON s.id=j.source_id
                 WHERE j.state IN ('APPROVED','REVIEW') AND s.revoked=0 AND s.grant_until>:t
                 AND NOT EXISTS(SELECT 1 FROM intents i WHERE i.job_id=j.id AND i.platform=:p AND i.account_id=:a)
                 ORDER BY j.created DESC,j.id LIMIT 500""",
        t=now,
        p=platform,
        a=acct,
    )
    candidate_rows = []
    category_counts = Counter(r["category"] for r in bookings if r["category"])
    for j in jobs:
        s = db.grant(c, j["source_id"])
        if (
            not db.allowed(s)
            or s["grant_version"] != j["grant_version"]
            or platform not in json.loads(s["destinations"])
        ):
            continue
        res = json.loads(j["result"])
        if res.get("hard_qc_passed") is not True or res.get("editorial_blocked"):
            continue
        e = event_for(c, j, res)
        if db.one(
            c,
            "SELECT intent_id FROM schedule_holds WHERE platform=:p AND account_id=:a AND fingerprint=:f",
            p=platform,
            a=acct,
            f=e["fingerprint"],
        ):
            continue
        if policy:
            from .schedule_guard import candidate_block

            if candidate_block(c, j, res, e, policy):
                continue
        approved = j["state"] == "APPROVED"
        fresh = max(0, 1 - max(0, now - j["created"]) / (7 * 86400))
        novel = 1 / (1 + category_counts[e["category"]])
        quality = 1 if approved else (0.8 if clean_candidate(res) else 0.4)
        score = 0.45 * quality + 0.30 * novel + 0.25 * fresh
        candidate_rows.append((score, j, s, e, approved))
    output = []
    seen = set()
    for score, j, s, e, approved in sorted(
        candidate_rows, key=lambda x: (-x[0], x[1]["id"])
    ):
        if e["fingerprint"] in seen:
            continue
        chosen = slot_options(
            prefs,
            bookings,
            perf,
            now,
            min(s["grant_until"], policy["expires"] if policy else s["grant_until"]),
        )
        if not chosen:
            continue
        slot, views, n = chosen
        output.append(
            {
                "job_id": j["id"],
                "version": j["version"],
                "title": j["title"],
                "source": s["name"],
                "event_id": e["id"],
                "category": e["category"],
                "status": e["status"],
                "fingerprint": e["fingerprint"],
                "state": j["state"],
                "slot": slot,
                "timezone": prefs["timezone"],
                "score": round(score, 3),
                "quality": "owner_approved" if approved else "technical_qc",
                "history_n": n,
                "median_24h_views": views if n else None,
                "age_hours": round((now - j["created"]) / 3600, 1),
                "recent_same_category": category_counts[e["category"]],
            }
        )
        bookings.append({"slot": slot})
        seen.add(e["fingerprint"])
        if len(output) >= maximum:
            break
    return output


def clean_candidate(result):
    from .schedule_benchmark import clean_visual

    return clean_visual(result["evidence"])
