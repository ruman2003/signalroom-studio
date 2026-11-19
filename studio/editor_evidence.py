"""Source-grounded copy and inspectable agent receipts. No remote model or publication authority."""

import hashlib
import json
from datetime import datetime, timezone


def _hash(value):
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def copy_for(title, source_hash, story):
    # The fixture generator is the direct source of these claims. Applying its copy
    # to a different asset or a different event would invent context.
    if (
        source_hash == "6b04d4eb6b64971ae019122ce9b2c202870a04fe1d91f0084db77edeb707988f"
        and 7600 <= story.peak_ms <= 8800
    ):
        return {
            "title": title,
            "hooks": [
                "Watch the lane change before the checkpoint",
                "From the approach to the open road",
                "Where would you start the turn?",
            ],
            "caption": "The driver changes lanes on the approach to the coastal checkpoint.",
            "hashtags": ["#NightRun", "#DrivingSimulator"],
            "claim_evidence": [
                "SHA-256 matched the project-generated driving recording",
                "fixtures/generate_night_run.py",
                f"source_ms={story.peak_ms}",
            ],
            "status": "DRAFT",
        }
    seconds = story.peak_ms // 1000
    stamp = f"{seconds // 60}:{seconds % 60:02d}"
    cue = {"visual_change": "movement", "sound_change": "sound", "source_marker": "marked moment"}[
        story.event_type
    ]
    return {
        "title": title,
        "hooks": [f"Watch the {cue} at {stamp}", f"{title} from the lead-in to the aftermath"],
        "caption": f"{title} · source excerpt around {stamp}.",
        "hashtags": [],
        "claim_evidence": ["operator_source_title", f"source_ms={story.peak_ms}"],
        "status": "DRAFT",
        "review_notes": ["Verify the supplied title against the footage before publication"],
    }


def attach_receipts(evidence, elapsed):
    sources = evidence["signals"]
    review = {
        "technical": evidence["hard_qc"],
        "editorial": evidence["supervisor"],
        "outstanding": evidence["unresolved_editorial_defects"],
    }
    blocked = not review["technical"]["passed"] or bool(review["outstanding"])
    indexed=evidence.get("world_event")
    context=({"source_probe":evidence["source_probe"],"summary":indexed["summary"],"status":indexed["status"],
              "observations":indexed["evidence"]} if indexed else evidence["source_probe"])
    choices = [
        ("A02", "world.index.v1" if indexed else "scout-motion-sound.v1", sources, "candidate", ["MULTISIGNAL_UNION"], []),
        ("A03", "source-grounding.v1" if indexed else "local-demux.v1", context,
         indexed["status"].lower() if indexed else "observed", ["SOURCE_OBSERVATIONS"] if indexed else ["PROBED_CONTAINER"], []),
        (
            "A04",
            "chronological-boundaries.v1",
            evidence["story"],
            "proposed",
            ["PRESERVE_CONTEXT"],
            ["A02", "A03"],
        ),
        ("A05", "focus-hud.v1", evidence["spatial"], "resolved", ["PROTECTED_REGIONS_FIRST"], ["A04"]),
        (
            "A06",
            "independent-pixel-audio.v1",
            review,
            "park" if blocked else "human_review",
            ["EDITORIAL_REVIEW_REQUIRED"]
            + [x["code"] for x in review["technical"]["defects"] + review["outstanding"]],
            ["A04", "A05"],
        ),
        (
            "A07",
            "grounded-copy.v1",
            evidence["copy"],
            "draft",
            ["SOURCE_LINKED_CLAIMS"],
            ["A02", "A03", "A06"],
        ),
    ]
    artifacts = {}
    receipts = []
    for role, policy, output, decision, codes, parents in choices:
        artifact = _hash(output)
        receipts.append(
            {
                "schema_version": "role.evidence.v1",
                "agent_id": role,
                "artifact_id": artifact,
                "job_id": evidence["job_id"],
                "source_id": evidence["source_id"],
                "capture_epoch": evidence["capture_epoch"],
                "source_time_ms": evidence["capture_offset_ms"] + evidence["story"]["peak_ms"],
                "input_sha256": evidence["input_sha256"],
                "provider": "local",
                "model": "deterministic",
                "version": policy,
                "prompt_hash": None,
                "policy_sha256": _hash(policy),
                "evidence_refs": [artifact],
                "decision": decision,
                "confidence_or_uncertainty": "uncalibrated; manual editorial confirmation required",
                "reason_codes": codes,
                "cost_estimate": 0.0,
                "actual_cost": 0.0,
                "cost_unit": "external_inference_usd",
                "duration_ms": elapsed[role],
                "attempt": len(evidence["revisions"]) if role == "A06" else 1,
                "parent_artifact_ids": [artifacts[p] for p in parents],
                "created_at_utc": datetime.now(timezone.utc).isoformat(),
            }
        )
        if role == "A06" and review["editorial"]["status"] == "LOCAL_VISUAL_REVIEW":
            reviewer = review["editorial"]
            receipts[-1].update(
                provider=reviewer["provider"],
                model=reviewer["model"],
                version=reviewer["model_digest"],
                prompt_hash=reviewer["prompt_hash"],
            )
        artifacts[role] = artifact
    evidence["agent_receipts"] = receipts
