"""Owner-only scheduling API under the shared dashboard authentication middleware."""

import json
from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import Field

from . import store as db
from .contracts import Form
from .schedule_benchmark import import_trial
from .schedule_guard import OPT_IN, disable, enroll, release_checks
from .schedule_plan import (
    account,
    lock_platform,
    preferences,
    recommendations,
    save_preferences,
)
from .schedule_queue import queue
from .schedule_version import release_hash

router = APIRouter(prefix="/api/scheduling")
Platform = Literal["youtube", "instagram"]
Visibility = Literal["private", "public"]


class Window(Form):
    timezone: str = Field(min_length=1, max_length=100)
    start_hour: int = Field(ge=0, le=23)
    end_hour: int = Field(ge=0, le=24)
    minimum_gap: int = Field(ge=5, le=1440)
    version: int = Field(ge=0)


class Benchmark(Form):
    bundle: str = Field(pattern=r"^[A-Za-z0-9_-]{1,80}$")
    owner_attestation: bool


class Enable(Form):
    source_ids: list[str] = Field(min_length=1, max_length=50)
    visibility: Visibility
    expires: int
    benchmark_id: str = Field(min_length=1, max_length=80)
    confirmation: str = Field(max_length=80)
    note: str = Field(min_length=3, max_length=600)
    expected_policy: str | None = None


class Disable(Form):
    policy_id: str = Field(min_length=1, max_length=80)


class Book(Form):
    job_id: str = Field(min_length=1, max_length=80)
    version: int
    slot: int
    visibility: Visibility


@router.get("/{platform}")
def dashboard(platform: Platform, visibility: Visibility | None = None):
    with db.engine.connect() as c:
        active = db.one(
            c,
            "SELECT * FROM schedule_policies WHERE platform=:p AND active=1",
            p=platform,
        )
        benchmarks = db.rows(
            c,
            "SELECT id,created,details FROM schedule_benchmarks WHERE release_sha256=:h ORDER BY created DESC",
            h=release_hash(),
        )
        for b in benchmarks:
            b["details"] = json.loads(b["details"])
        sources = [
            {"id": s["id"], "name": s["name"]}
            for s in db.rows(
                c,
                "SELECT * FROM sources WHERE revoked=0 AND grant_until>:t ORDER BY name",
                t=db.now(),
            )
            if s["kind"] in {"upload", "url", "live"}
            and db.allowed(s)
            and platform in json.loads(s["destinations"])
        ]
        target = visibility or ("public" if platform == "instagram" else "private")
        b = (
            active["benchmark_id"]
            if active
            else (benchmarks[0]["id"] if benchmarks else None)
        )
        return {
            "preferences": preferences(c, platform),
            "recommendations": recommendations(c, platform),
            "benchmarks": benchmarks,
            "sources": sources,
            "account_id": account(platform),
            "active_policy": active,
            "visibility": target,
            "confirmation": OPT_IN,
            "blockers": release_checks(c, platform, target, b),
        }


@router.post("/{platform}/window")
def set_window(platform: Platform, body: Window):
    with db.transaction() as c:
        return save_preferences(
            c,
            platform,
            body.timezone,
            body.start_hour,
            body.end_hour,
            body.minimum_gap,
            body.version,
        )


@router.post("/{platform}/benchmark")
def benchmark(platform: Platform, body: Benchmark):
    if not body.owner_attestation:
        raise ValueError("Confirm the corpus is licensed and independently human-rated")
    with db.engine.begin() as c:
        bid = import_trial(c, body.bundle)
        db.audit(c, "Owner attested licensed blind benchmark", bid, platform)
        return {"benchmark_id": bid}


@router.post("/{platform}/enable")
def enable(platform: Platform, body: Enable):
    with db.transaction() as c:
        pid = enroll(
            c,
            platform,
            body.visibility,
            body.source_ids,
            body.expires,
            body.benchmark_id,
            body.confirmation,
            body.note,
            body.expected_policy,
        )
        return {"policy_id": pid}


@router.post("/{platform}/disable")
def turn_off(platform: Platform, body: Disable):
    with db.transaction() as c:
        disable(c, platform, body.policy_id)
        return {"active": False}


@router.post("/{platform}/book")
def book(platform: Platform, body: Book):
    with db.transaction() as c:
        lock_platform(c, platform)
        chosen = next(
            (r for r in recommendations(c, platform) if r["job_id"] == body.job_id),
            None,
        )
        if (
            not chosen
            or chosen["slot"] != body.slot
            or chosen["version"] != body.version
        ):
            raise HTTPException(
                409, "This recommendation changed. Refresh the schedule"
            )
        suffix = " FOR UPDATE" if db.engine.dialect.name == "postgresql" else ""
        job = db.one(c, "SELECT * FROM jobs WHERE id=:j" + suffix, j=body.job_id)
        return queue(c, job, platform, body.visibility, body.version, body.slot)
