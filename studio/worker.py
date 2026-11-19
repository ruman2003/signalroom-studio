"""Durable recording, rendering, distribution and analytics services."""

import argparse
import json
import logging
import os
import shutil
import threading
from contextlib import contextmanager

from . import store as db

log = logging.getLogger("signalroom")


@contextmanager
def renewal(table, row_id, token):
    if table not in {"jobs", "intents", "montages"}:
        raise ValueError("Invalid lease table")
    stop = threading.Event()

    def renew():
        while not stop.wait(20):
            try:
                with db.transaction() as c:
                    db.execute(
                        c,
                        f"UPDATE {table} SET leased_until=:end WHERE id=:id AND lease=:lease",
                        end=db.now() + 90,
                        id=row_id,
                        lease=token,
                    )
            except Exception:
                log.exception("Lease renewal failed")

    t = threading.Thread(target=renew, daemon=True)
    t.start()
    try:
        yield
    finally:
        stop.set()
        t.join(5)


def render_once():
    from .media import render_job

    job = db.claim()
    if not job:
        return False
    jid, token = job["id"], job["lease"]
    out = db.DATA / "renders" / jid / token
    result, reason = {}, ""
    with renewal("jobs", jid, token):
        try:
            with db.engine.connect() as c:
                source = db.grant(c, job["source_id"])
            if (
                not db.allowed(source)
                or job["grant_version"] != source["grant_version"]
            ):
                raise ValueError("Source permission changed.")
            asset = db.DATA / "assets" / job["asset"]
            if db.digest_file(asset) != job["digest"]:
                raise ValueError("Input hash mismatch.")
            out.mkdir(parents=True, exist_ok=True)
            from .learning_ops import editorial_options

            options = editorial_options(jid, json.loads(job["options"]))
            if source["kind"] == "live":
                from .chat import signals_for

                options["chat_signals"] = signals_for(job)
            if "caption_cues" not in options and os.getenv("ASR_MODEL_PATH"):
                from .speech import captions

                options["caption_cues"] = captions(asset)
                options["caption_origin"] = "local_asr"
            from . import discovery, grok

            def fence(c):
                if not db.one(
                    c,
                    "SELECT id FROM jobs WHERE id=:id AND lease=:lease AND leased_until>:ts",
                    id=jid,
                    lease=token,
                    ts=db.now(),
                ):
                    raise ValueError("Render lease changed.")

            aid = discovery.index_asset(
                job,
                asset,
                cues=options.get("caption_cues") or [],
                chat=options.get("chat_signals") or [],
                fence=fence,
            )
            event = discovery.select_event(aid, options)
            advisory = {"state": "NO_CANDIDATE"}
            if event:
                options["world_event"] = json.loads(event["data"])
                advisory = grok.suggest(job, event, asset)
            result = render_job(
                asset,
                out,
                title=job["title"],
                job_id=jid,
                source_id=source["id"],
                capture_epoch=job["epoch"],
                capture_offset_ms=job["offset_ms"],
                **options,
            )
            result["evidence"]["discovery_index"] = {
                "asset_id": aid,
                "candidate_id": event["id"] if event else None,
                "xai": advisory,
            }
            updated = out / "indexed-evidence.next.json"
            updated.write_text(
                json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False),
                encoding="utf-8",
            )
            updated.replace(out / "evidence.json")
            state = (
                "REVIEW"
                if result["hard_qc_passed"] and not result.get("editorial_blocked")
                else "PARKED"
            )
            if result.get("editorial_blocked"):
                reason = "The independent reviewer recorded defects. Inspect the evidence and revise."
            if not result["hard_qc_passed"]:
                reason = "Technical checks need operator attention."
        except ValueError as exc:
            state, reason = "PARKED", str(exc)[:320]
        except Exception as exc:
            state, reason = (
                "FAILED",
                f"Processing failed ({type(exc).__name__}). See worker diagnostics.",
            )
            log.exception("Render failed for %s", jid)
        with db.transaction() as c:
            source = db.grant(c, job["source_id"], lock=True)
            if (
                not db.allowed(source)
                or job["grant_version"] != source["grant_version"]
            ):
                state, reason = "PARKED", "Source permission changed."
            changed = db.execute(
                c,
                """UPDATE jobs SET state=:state, updated=:ts,result=:res,
                       result_dir=:folder,reason=:reason,lease='',leased_until=0,version=version+1
                       WHERE id=:id AND lease=:lease""",
                state=state,
                ts=db.now(),
                res=json.dumps(result),
                folder=token,
                reason=reason,
                id=jid,
                lease=token,
            ).rowcount
            if changed:
                if result:
                    db.execute(
                        c,
                        """INSERT INTO render_history VALUES (:j,:v,:folder,:r,:ts)
                                ON CONFLICT(job_id,revision) DO NOTHING""",
                        j=jid,
                        v=job["version"] + 1,
                        folder=token,
                        r=json.dumps(result),
                        ts=db.now(),
                    )
                db.audit(
                    c,
                    "Draft ready" if state == "REVIEW" else state.title(),
                    jid,
                    reason or job["title"],
                )
                if state == "REVIEW" and source["kind"] in {"upload", "url"}:
                    db.enqueue_alternates(c, job, result)
                    if event and not json.loads(job["options"]):
                        indexed = db.one(
                            c, "SELECT * FROM discovery_assets WHERE id=:id", id=aid
                        )
                        selected = [event["peak_ms"]]
                        for row in db.rows(
                            c,
                            "SELECT id,data FROM discovery_candidates WHERE asset_id=:a AND reviewed<>'DISMISSED' AND status<>'NOT_SHOWN' ORDER BY score DESC,peak_ms LIMIT 100",
                            a=aid,
                        ):
                            other = json.loads(row["data"])
                            if all(
                                abs(other["peak_ms"] - p) >= 12000 for p in selected
                            ):
                                discovery.create_excerpt(
                                    c,
                                    indexed,
                                    other["start_ms"],
                                    other["end_ms"],
                                    other["peak_ms"],
                                    "discovery/" + row["id"],
                                    job["title"] + " · discovery",
                                )
                                selected.append(other["peak_ms"])
                            if len(selected) >= 6:
                                break
    return True


def publish_gate(c, row, payload, *, booking=False):
    job = db.one(c, "SELECT * FROM jobs WHERE id=:id", id=row["job_id"])
    source = db.grant(c, job["source_id"])
    enabled = db.one(c, "SELECT value FROM runtime WHERE id='publish_switch'")
    mode = os.getenv("APPROVAL_MODE", "DRAFT_ONLY")
    configured = mode in {"HUMAN_APPROVAL", "GUARDED_AUTOPUBLISH"}
    authorized = job["state"] == "APPROVED"
    if payload.get("guarded_policy_id"):
        from .schedule_guard import dispatch_ok

        authorized = mode == "GUARDED_AUTOPUBLISH" and dispatch_ok(
            c, job, payload, booking=booking
        )
    public_ok = (
        payload["visibility"] == "private"
        or os.getenv("PUBLIC_POSTS_ENABLED", "false").lower() == "true"
    )
    if (
        public_ok
        and payload["platform"] == "youtube"
        and payload["visibility"] == "public"
    ):
        proofs = db.rows(
            c,
            "SELECT payload FROM intents WHERE platform='youtube' AND account_id=:a AND state='VERIFIED'",
            a=payload["account_id"],
        )
        public_ok = any(
            json.loads(p["payload"]).get("proof", {}).get("visibility") == "private"
            for p in proofs
        )
    return bool(
        configured
        and public_ok
        and not (enabled and enabled["value"] == "false")
        and db.allowed(source)
        and source["grant_version"] == job["grant_version"]
        and payload["platform"] in json.loads(source["destinations"])
        and authorized
        and job["version"] == payload["review_version"]
        and json.loads(job["result"]).get("hard_qc_passed")
    )


def distribute_once():
    from .distribution import advance
    from .distribution_runtime import cadence

    with db.transaction() as c:
        suffix = (
            " FOR UPDATE SKIP LOCKED" if db.engine.dialect.name == "postgresql" else ""
        )
        row = db.one(
            c,
            """SELECT * FROM intents WHERE state IN ('READY','PENDING','IN_FLIGHT') AND
                     next_run<=:ts AND leased_until<=:ts ORDER BY next_run LIMIT 1"""
            + suffix,
            ts=db.now(),
        )
        if not row:
            return False
        token = db.uid()
        db.execute(
            c,
            "UPDATE intents SET lease=:token,leased_until=:end WHERE id=:id",
            token=token,
            end=db.now() + 90,
            id=row["id"],
        )

    def gate():
        with db.engine.connect() as c:
            current = db.one(
                c, "SELECT lease,leased_until FROM intents WHERE id=:id", id=row["id"]
            )
            valid = (
                current["lease"] == token
                and current["leased_until"] > db.now()
                and publish_gate(c, row, payload)
            )
        return valid

    def checkpoint(p):
        with db.transaction() as c:
            if (
                db.execute(
                    c,
                    "UPDATE intents SET payload=:p WHERE id=:id AND lease=:lease",
                    p=json.dumps(p),
                    id=row["id"],
                    lease=token,
                ).rowcount
                != 1
            ):
                raise RuntimeError("Publication lease lost")

    payload = json.loads(row["payload"])
    with renewal("intents", row["id"], token):
        try:
            result = advance(payload, checkpoint, gate, reserve=lambda: cadence(row))
        except Exception:
            log.error("Distribution interrupted for %s", row["id"])
            with db.engine.connect() as c:
                saved = db.one(
                    c, "SELECT payload FROM intents WHERE id=:id", id=row["id"]
                )
            result = json.loads(saved["payload"])
            result.update(
                state="RECONCILE",
                reason="Interrupted publication requires reconciliation",
            )
        with db.transaction() as c:
            delay = 600 if result["reason"] == "local_cadence" else 60
            if db.execute(
                c,
                """UPDATE intents SET state=:s,payload=:p,next_run=:ts,lease='',leased_until=0
                       WHERE id=:id AND lease=:token""",
                s=result["state"],
                p=json.dumps(result),
                ts=db.now() + delay,
                id=row["id"],
                token=token,
            ).rowcount:
                db.audit(
                    c,
                    "Destination " + result["state"].lower(),
                    row["job_id"],
                    row["platform"],
                )
    return True


def analytics_once():
    from .distribution_runtime import poll_once

    return poll_once()


def capture_loop(stop):
    from .capture import CaptureError, CaptureSupervisor, LiveSource

    def ingest(sid, path, epoch, start_ms, end_ms):
        with db.engine.connect() as c:
            s = db.grant(c, sid)
        if not db.allowed(s) or not s["active"]:
            raise ValueError("Source inactive")
        grant = sup.ledger.grant_for_epoch(sid, epoch)
        with sup.ledger.db() as ledger:
            first = ledger.execute(
                "SELECT received,end_ms FROM segment WHERE epoch=? AND start_ms=? AND source=?",
                (epoch, start_ms, sid),
            ).fetchone()
        alignment = (
            None
            if first is None
            else (
                round(1000 * first["received"]) - (first["end_ms"] - start_ms),
                end_ms - start_ms,
            )
        )
        db.import_file(
            path,
            sid,
            s["name"],
            epoch=epoch,
            offset_ms=start_ms,
            expected_grant=grant,
            alignment=alignment,
        )

    sup = CaptureSupervisor(db.DATA / "capture", ingest)
    try:
        while not stop.is_set():
            with db.engine.connect() as c:
                settings = db.capture_settings(c)
                sup.limit = settings["slots"]
                sup.ttl = settings["buffer_minutes"] * 60
                sources = db.rows(
                    c,
                    """SELECT * FROM sources s WHERE kind='live' AND active=1 AND revoked=0
                              AND grant_until>:ts AND COALESCE((SELECT state FROM stream_transitions tr
                              WHERE tr.source_id=s.id AND tr.grant_version=s.grant_version
                              ORDER BY effective_ms DESC,notified_ms DESC LIMIT 1),'online')<>'offline'
                              ORDER BY priority DESC,created""",
                    ts=db.now(),
                )
            permitted, issues = [], []
            for source in sources:
                try:
                    permitted.append(
                        LiveSource(
                            source["id"], source["locator"], source["grant_version"]
                        )
                    )
                except CaptureError as exc:
                    issues.append({"source_id": source["id"], "state": str(exc)})
            overflow = sup.sync(permitted)
            issues.extend(
                {"source_id": sid, "state": "CAPACITY_LIMIT"} for sid in overflow
            )
            db.heartbeat("capture", sup.health() + issues)
            stop.wait(2)
    finally:
        sup.close()


def service(kind, stop):
    db.initialize()
    if kind == "distribution":
        from .youtube_radar import monitor

        threading.Thread(
            target=monitor, args=(stop,), daemon=True, name="public-youtube-discovery"
        ).start()
    while not stop.is_set():
        try:
            db.heartbeat(kind, {"free_bytes": shutil.disk_usage(db.DATA).free})
            if kind == "capture":
                capture_loop(stop)
            elif kind == "render":
                from .discovery import backfill_once
                from .montage import process_once

                rendered = render_once()
                recovered = backfill_once()
                compiled = process_once()
                from .youtube_watch import archive_once

                archived = archive_once()
                if not any((rendered, recovered, compiled, archived)):
                    stop.wait(2)
            elif kind == "distribution":
                from .schedule_queue import guarded_once

                sent = distribute_once()
                observed = analytics_once()
                queued = guarded_once()
                from .youtube_watch import scan_once

                scan_once()
                from .youtube_chat import poll_once as poll_chat

                poll_chat()
                if not queued and not observed and not sent:
                    stop.wait(5)
        except Exception:
            log.exception("%s worker iteration failed", kind)
            stop.wait(5)


if __name__ == "__main__":
    import signal

    parser = argparse.ArgumentParser()
    parser.add_argument("role", choices=["render", "capture", "distribution"])
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    service(parser.parse_args().role, stop)
