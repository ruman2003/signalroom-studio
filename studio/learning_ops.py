"""Ledger-backed study registration, enrollment, evidence and policy decisions."""

import argparse
import getpass
import hmac
import json
import os

from . import learning as stats
from . import store as db
from .distribution import IG_INSIGHTS, YT_COUNTS, YT_INSIGHTS

LAYOUTS = {"fit", "dual_view"}


def _row(c, study_id, lock=False):
    suffix = " FOR UPDATE" if lock and db.engine.dialect.name == "postgresql" else ""
    result = db.one(c, "SELECT * FROM experiments WHERE id=:id" + suffix, id=study_id)
    if not result:
        raise ValueError("Unknown study")
    return result


def _label(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 160:
        raise ValueError("Labels require 1–160 characters")
    return value.strip()


def register(
    owner, *, hypothesis, platform, metric, window, champion_layout, challenger_layout, holdout_creators
):
    _label(owner)
    _label(hypothesis)
    valid_metrics = {"instagram": IG_INSIGHTS, "youtube": YT_COUNTS + YT_INSIGHTS}
    if (
        metric not in valid_metrics.get(platform, ())
        or window not in stats.WINDOWS
        or {champion_layout, challenger_layout} != LAYOUTS
    ):
        raise ValueError("Select supported platform metric, snapshot window and two distinct safe layouts")
    holdout = sorted({_label(x) for x in holdout_creators})
    if not holdout:
        raise ValueError("Freeze the holdout creator list before enrolling footage")
    sid = db.uid()
    definition = dict(
        hypothesis=hypothesis,
        platform=platform,
        metric=metric,
        window=window,
        champion=champion_layout,
        challenger=challenger_layout,
        holdout_creators=holdout,
        owner=owner,
    )
    with db.transaction() as c:
        db.execute(
            c,
            "INSERT INTO experiments VALUES (:id,:d,'REGISTERED','{}',:t)",
            id=sid,
            d=json.dumps(definition),
            t=db.now(),
        )
        db.audit(c, "Experiment registered", sid, hypothesis)
    return sid


def enroll(owner, study_id, job_id, creator, language, story_type, period):
    labels = {
        k: _label(v)
        for k, v in dict(creator=creator, language=language, story_type=story_type, period=period).items()
    }
    _label(owner)
    with db.transaction() as c:
        study = _row(c, study_id, True)
        job = db.one(c, "SELECT * FROM jobs WHERE id=:id", id=job_id)
        if not job or not db.allowed(db.grant(c, job["source_id"])):
            raise ValueError("An authorized job is required")
        if db.one(c, "SELECT id FROM intents WHERE job_id=:jid", jid=job_id):
            raise ValueError("Freeze cohort labels before queuing publication")
        if study["state"] not in {"REGISTERED", "CANARY"}:
            raise ValueError("Enrollment is closed")
        if db.one(
            c,
            "SELECT job_id FROM experiment_enrollments WHERE study_id=:sid AND job_id=:jid",
            sid=study_id,
            jid=job_id,
        ):
            raise ValueError("Cohort labels already frozen")
        if study["state"] == "CANARY":
            assignment = db.one(c, "SELECT study_id FROM editorial_assignments WHERE job_id=:jid", jid=job_id)
            if not assignment or assignment["study_id"] != study_id:
                raise ValueError("Canary evaluation requires a job assigned under this rollout")
        db.execute(
            c,
            "INSERT INTO experiment_enrollments VALUES (:s,:j,:l,:stage,:t)",
            s=study_id,
            j=job_id,
            l=json.dumps(labels),
            stage=study["state"],
            t=db.now(),
        )
        db.audit(c, "Experiment enrollment", study_id, job_id + " " + owner)


def observations(c, study, stage):
    definition = json.loads(study["definition"])
    result = []
    enrolled = db.rows(
        c,
        """SELECT e.job_id,e.labels,j.digest,j.result,j.state,s.game,i.account_id,
                       o.data AS snapshot,a.policy AS assigned_policy FROM experiment_enrollments e
                       JOIN jobs j ON j.id=e.job_id JOIN sources s ON j.source_id=s.id
                       LEFT JOIN intents i ON j.id=i.job_id AND i.platform=:p AND i.state='VERIFIED'
                       LEFT JOIN metric_windows w ON i.id=w.intent_id AND w.age_hours=:window
                       LEFT JOIN observations o ON w.observation_id=o.id
                       LEFT JOIN editorial_assignments a ON a.job_id=j.id AND a.study_id=e.study_id
                       WHERE e.study_id=:sid AND e.stage=:stage ORDER BY e.job_id""",
        p=definition["platform"],
        window=definition["window"],
        sid=study["id"],
        stage=stage,
    )
    for job in enrolled:
        labels = json.loads(job["labels"])
        media = json.loads(job["result"])
        evidence = media.get("evidence", {})
        layout = evidence.get("spatial", {}).get("layout")
        snapshot = json.loads(job["snapshot"] or "{}")
        policy = job["assigned_policy"] if stage == "CANARY" else layout
        passed = media.get("hard_qc_passed") is True and job["state"] != "REJECTED" and layout == policy
        if not policy:
            policy = definition["champion"]
        # Preserve pending and failed enrollments so survivorship bias cannot qualify a rollout.
        result.append(
            dict(
                **labels,
                event_id=job["job_id"],
                platform=definition["platform"],
                game=job["game"],
                policy=policy,
                account_id=job["account_id"] or "",
                metric=definition["metric"],
                age_hours=snapshot.get("post_age_hours"),
                duration_ms=media.get("duration_ms"),
                value=snapshot.get("values", {}).get(definition["metric"]),
                hard_qc_passed=passed,
                split="holdout" if labels["creator"] in definition["holdout_creators"] else "evaluation",
            )
        )
    return result


def _report(c, study):
    stage = "CANARY" if study["state"] == "CANARY" else "REGISTERED"
    config = json.loads(study["definition"])
    report = stats.propose(
        observations(c, study, stage),
        champion=config["champion"],
        challenger=config["challenger"],
        metric=config["metric"],
    )
    if report["excluded"]:
        # Missing observations in a preregistered corpus may depend on treatment.
        report["decision"] = "HOLD"
        report["report_sha256"] = stats._hash({k: v for k, v in report.items() if k != "report_sha256"})
    return report


def evaluate(study_id):
    with db.transaction() as c:
        study = _row(c, study_id, True)
        report = _report(c, study)
        db.execute(
            c,
            "INSERT INTO experiment_reports VALUES (:id,:sid,:d,:t) ON CONFLICT(id) DO NOTHING",
            id=report["report_sha256"],
            sid=study_id,
            d=json.dumps(report),
            t=db.now(),
        )
        return report


def decision(owner, study_id, action, *, percent=10, reason=""):
    with db.transaction() as c:
        # Only one version chain drives the renderer, even across concurrent owner sessions.
        if db.engine.dialect.name == "postgresql":
            db.execute(c, "SELECT pg_advisory_xact_lock(5741166)")
        study = _row(c, study_id, True)
        active = db.one(c, "SELECT study_id FROM active_experiment WHERE id=1")
        rollout = json.loads(study["rollout"])
        if action == "rollback":
            if not active or active["study_id"] != study_id:
                raise ValueError("Only the serving rollout can be reverted")
            rollout = stats.rollback(rollout, owner, reason)
        else:
            report = _report(c, study)
            if action == "start":
                if study["state"] != "REGISTERED":
                    raise ValueError("Study already started")
                if active:
                    old = _row(c, active["study_id"])
                    prior = json.loads(old["rollout"])
                    if old["state"] == "CANARY" or report["champion"] != prior["champion"]:
                        raise ValueError(
                            "Study must begin from the serving champion with no other active canary"
                        )
                rollout = stats.start_canary(report, owner, percent=percent)
                db.execute(
                    c,
                    "INSERT INTO active_experiment VALUES (1,:sid) ON CONFLICT(id) DO UPDATE SET study_id=excluded.study_id",
                    sid=study_id,
                )
            elif action == "promote" and active and active["study_id"] == study_id:
                rollout = stats.promote(rollout, report, owner)
            else:
                raise ValueError("Invalid experiment transition")
            db.execute(
                c,
                "INSERT INTO experiment_reports VALUES (:id,:sid,:d,:t) ON CONFLICT(id) DO NOTHING",
                id=report["report_sha256"],
                sid=study_id,
                d=json.dumps(report),
                t=db.now(),
            )
        db.execute(
            c,
            "UPDATE experiments SET state=:s,rollout=:r WHERE id=:id",
            s=rollout["state"],
            r=json.dumps(rollout),
            id=study_id,
        )
        db.audit(c, "Policy " + rollout["state"].lower(), study_id, owner + " " + reason)
        return rollout


def editorial_options(job_id, options):
    """Freeze assignment across retries. Preserve explicit reviewer layout overrides."""
    if options.get("layout"):
        return options
    with db.transaction() as c:
        assignment = db.one(c, "SELECT layout FROM editorial_assignments WHERE job_id=:j", j=job_id)
        if not assignment:
            active = db.one(c, "SELECT study_id FROM active_experiment WHERE id=1")
            if not active:
                return options
            study = _row(c, active["study_id"])
            rollout = json.loads(study["rollout"])
            policy = stats.select_policy(rollout, job_id)
            if policy not in LAYOUTS:
                raise ValueError("Unknown editorial policy")
            db.execute(
                c,
                """INSERT INTO editorial_assignments VALUES (:j,:s,:p,:p)
                         ON CONFLICT(job_id) DO NOTHING""",
                j=job_id,
                s=study["id"],
                p=policy,
            )
            assignment = db.one(c, "SELECT layout FROM editorial_assignments WHERE job_id=:j", j=job_id)
            db.audit(c, "Editorial policy assigned", job_id, assignment["layout"])
        return dict(options, layout=assignment["layout"])


def main():
    p = argparse.ArgumentParser(description="Owner experiment ledger")
    cmd = p.add_subparsers(dest="action", required=True)
    cmd.add_parser("list")
    register_cmd = cmd.add_parser("register")
    for name in ("hypothesis", "platform", "metric", "champion-layout", "challenger-layout"):
        register_cmd.add_argument("--" + name, required=True)
    register_cmd.add_argument("--holdout-creator", action="append", required=True)
    register_cmd.add_argument("--window", type=int, choices=stats.WINDOWS, default=24)
    for action in ("enroll", "evaluate", "start", "promote", "rollback"):
        sub = cmd.add_parser(action)
        sub.add_argument("study")
        if action == "enroll":
            sub.add_argument("job")
            for key in ("creator", "language", "story-type", "period"):
                sub.add_argument("--" + key, required=True)
        if action == "start":
            sub.add_argument("--percent", type=int, default=10)
        if action == "rollback":
            sub.add_argument("--reason", required=True)
    args = p.parse_args()
    owner = getpass.getuser()
    if os.getenv("APP_ENV") == "production":
        secret = os.getenv("DASHBOARD_TOKEN", "")
        if len(secret) < 32 or not hmac.compare_digest(
            getpass.getpass("Owner token: ").encode(), secret.encode()
        ):
            p.exit(2, "Owner authentication failed.\n")
    db.initialize()
    if args.action == "list":
        with db.engine.connect() as c:
            result = db.rows(c, "SELECT id,state,definition,created FROM experiments ORDER BY created DESC")
    elif args.action == "register":
        result = register(
            owner,
            hypothesis=args.hypothesis,
            platform=args.platform,
            metric=args.metric,
            window=args.window,
            champion_layout=args.champion_layout,
            challenger_layout=args.challenger_layout,
            holdout_creators=args.holdout_creator,
        )
    elif args.action == "enroll":
        enroll(owner, args.study, args.job, args.creator, args.language, args.story_type, args.period)
        result = {"enrolled": args.job}
    elif args.action == "evaluate":
        result = evaluate(args.study)
    else:
        result = decision(
            owner,
            args.study,
            args.action,
            percent=getattr(args, "percent", 10),
            reason=getattr(args, "reason", ""),
        )
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
