"""Check publication authorization and calibration from the ledger on every guarded dispatch."""

import json
import os

from . import store as db
from .distribution_auth import credential_status
from .schedule_benchmark import (
    FIXTURE_DIGEST,
    clean_visual,
    review_identity,
    silent_source,
)
from .schedule_plan import account, event_for, lock_platform, preferences, within_window
from .schedule_version import release_hash

OPT_IN = "Enable guarded delivery for these sources"


def private_trial(c, platform, acct):
    rows = db.rows(
        c,
        "SELECT id,payload FROM intents WHERE platform=:p AND account_id=:a AND state='VERIFIED' ORDER BY created DESC",
        p=platform,
        a=acct,
    )
    for row in rows:
        data = json.loads(row["payload"])
        proof = data.get("proof", {})
        if (
            proof.get("verification_transport") != "provider_https"
            or not proof.get("id")
            or proof.get("id") != data.get("remote_id")
        ):
            continue
        if platform == "youtube":
            if (
                proof.get("channel_id") == acct
                and proof.get("processing") == "succeeded"
                and proof.get("upload") == "processed"
                and proof.get("visibility") == "private"
            ):
                return row["id"]
        elif (
            str(proof.get("owner", {}).get("id")) == acct
            and proof.get("media_product_type") == "REELS"
        ):
            return row["id"]
    return None


def release_checks(c, platform, visibility, benchmark_id):
    acct = account(platform)
    result = []
    if os.getenv("APPROVAL_MODE", "DRAFT_ONLY") != "GUARDED_AUTOPUBLISH":
        result.append("GUARDED_MODE_DISABLED")
    if (
        visibility == "public"
        and os.getenv("PUBLIC_POSTS_ENABLED", "false").lower() != "true"
    ):
        result.append("PUBLIC_POSTS_DISABLED")
    if platform == "instagram" and visibility != "public":
        result.append("INSTAGRAM_PUBLIC_ONLY")
    if not acct or not credential_status(platform, os.environ):
        result.append("NEEDS_AUTH")
    if not acct or not private_trial(c, platform, acct):
        result.append("REAL_ACCOUNT_TEST_REQUIRED")
    if db.one(
        c,
        "SELECT id FROM intents WHERE platform=:p AND account_id=:a AND state='RECONCILE' LIMIT 1",
        p=platform,
        a=acct,
    ):
        result.append("OUTCOME_RECONCILIATION_REQUIRED")
    kill = db.one(c, "SELECT value FROM runtime WHERE id='publish_switch'")
    if kill and kill["value"] == "false":
        result.append("PUBLISHING_PAUSED")
    b = db.one(
        c, "SELECT * FROM schedule_benchmarks WHERE id=:id", id=benchmark_id or ""
    )
    if not b or b["release_sha256"] != release_hash():
        result.append("MATCHING_BLIND_CALIBRATION_REQUIRED")
    if not os.getenv("REVIEW_MODEL", "").strip():
        result.append("INDEPENDENT_REVIEWER_UNAVAILABLE")
    return result


def enroll(
    c,
    platform,
    visibility,
    source_ids,
    expires,
    benchmark_id,
    confirmation,
    note,
    expected_policy,
):
    if (
        confirmation != OPT_IN
        or not note.strip()
        or not db.now() < expires <= db.now() + 90 * 86400
        or not 1 <= len(set(source_ids)) <= 50
    ):
        raise ValueError(
            "Explicit owner consent, a note, sources and a validity period of up to 90 days are required"
        )
    lock_platform(c, platform)
    active = db.one(
        c, "SELECT id FROM schedule_policies WHERE platform=:p AND active=1", p=platform
    )
    if (active or {}).get("id") != expected_policy:
        raise ValueError("Serving policy changed. Reload the page")
    blocks = release_checks(c, platform, visibility, benchmark_id)
    if blocks:
        raise ValueError(", ".join(blocks))
    grants = {}
    for sid in sorted(set(source_ids)):
        s = db.grant(c, sid, lock=True)
        if (
            not db.allowed(s)
            or s["kind"] not in {"url", "upload", "live"}
            or platform not in json.loads(s["destinations"])
        ):
            raise ValueError(
                "Each enrolled source needs a current destination-specific grant"
            )
        grants[sid] = s["grant_version"]
    pid = db.uid()
    acct = account(platform)
    db.execute(
        c,
        "UPDATE schedule_policies SET active=0 WHERE platform=:p AND active=1",
        p=platform,
    )
    db.execute(
        c,
        "INSERT INTO schedule_policies VALUES (:id,:p,:a,:v,:g,:b,:proof,:now,:expires,1,:note)",
        id=pid,
        p=platform,
        a=acct,
        v=visibility,
        g=json.dumps(grants),
        b=benchmark_id,
        proof=private_trial(c, platform, acct),
        now=db.now(),
        expires=expires,
        note=note.strip(),
    )
    db.audit(
        c,
        "Owner enabled guarded publication",
        pid,
        f"{platform} / {len(grants)} source grants / {benchmark_id}",
    )
    return pid


def disable(c, platform, pid):
    lock_platform(c, platform)
    if (
        db.execute(
            c,
            "UPDATE schedule_policies SET active=0 WHERE platform=:p AND id=:id AND active=1",
            p=platform,
            id=pid,
        ).rowcount
        != 1
    ):
        raise ValueError("Serving policy changed")
    db.audit(c, "Guarded publication disabled", pid, platform)


def candidate_block(c, j, result, event, policy):
    if policy["active"] != 1 or policy["expires"] <= db.now():
        return "POLICY_INACTIVE"
    if j["digest"] == FIXTURE_DIGEST:
        return "FIXTURE_EXCLUDED"
    if (
        j["state"] not in {"REVIEW", "APPROVED"}
        or not result.get("hard_qc_passed")
        or result.get("editorial_blocked")
    ):
        return "EDITORIAL_GATE"
    s = db.grant(c, j["source_id"])
    if (
        not db.allowed(s)
        or s["kind"] not in {"upload", "url", "live"}
        or json.loads(policy["source_grants"]).get(s["id"]) != s["grant_version"]
        or j["grant_version"] != s["grant_version"]
        or policy["platform"] not in json.loads(s["destinations"])
    ):
        return "SOURCE_OUTSIDE_POLICY"
    e = result.get("evidence", {})
    bench = db.one(
        c, "SELECT * FROM schedule_benchmarks WHERE id=:id", id=policy["benchmark_id"]
    )
    if (
        not bench
        or e.get("release_sha256") != release_hash()
        or bench["release_sha256"] != release_hash()
        or review_identity(e) != bench["reviewer_sha256"]
        or e.get("supervisor", {}).get("model") != os.getenv("REVIEW_MODEL")
    ):
        return "UNCALIBRATED_REVIEWER"
    if not silent_source(e):
        return "HUMAN_AUDIO_REVIEW_REQUIRED"
    if (
        not clean_visual(e)
        or e.get("job_id") != j["id"]
        or e.get("source_id") != s["id"]
        or e.get("input_sha256") != j["digest"]
        or e.get("capture_epoch") != j["epoch"]
        or not e.get("output_sha256")
        or e.get("captions", {}).get("cues")
    ):
        return "OUTPUT_EVIDENCE_INCOMPLETE"
    if not event["id"] or event["status"] not in {"OBSERVED", "CONFIRMED"}:
        return "EVENT_NOT_VERIFIED"
    if (
        e.get("story", {}).get("peak_ms", -1000) < 0
        or abs(event["peak_ms"] - e["story"]["peak_ms"]) > 1500
    ):
        return "EVENT_PROOF_OUTSIDE_EDIT"
    return None


def dispatch_ok(c, j, payload, *, booking=False):
    policy = db.one(
        c,
        "SELECT * FROM schedule_policies WHERE id=:id AND active=1",
        id=payload.get("guarded_policy_id", ""),
    )
    if (
        not policy
        or policy["account_id"] != account(policy["platform"])
        or policy["account_id"] != payload["account_id"]
        or policy["platform"] != payload["platform"]
        or policy["visibility"] != payload["visibility"]
        or release_checks(
            c, policy["platform"], policy["visibility"], policy["benchmark_id"]
        )
    ):
        return False
    result = json.loads(j["result"])
    event = event_for(c, j, result)
    if candidate_block(c, j, result, event, policy) or event[
        "fingerprint"
    ] != payload.get("event_fingerprint"):
        return False
    # Require the booked slot and current local window before the first remote side effect.
    # Later verification/read probes and already-started transfers must complete safely across window boundaries.
    if not payload.get("remote_id"):
        when = payload["scheduled_at"] if booking else db.now()
        if not within_window(when, preferences(c, policy["platform"])):
            return False
    return True
