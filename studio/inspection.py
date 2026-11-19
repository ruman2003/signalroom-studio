"""Read-only evidence views over the artifacts each specialist actually produced."""

import json
import sqlite3
from contextlib import closing

from . import store as db


def inspect_role(role):
    if role not in {f"A{i:02d}" for i in range(1, 16)}:
        raise ValueError("Unknown specialist")
    with db.engine.connect() as c:
        if role == "A01":
            return db.rows(
                c,
                "SELECT id,name,rights_note,grant_until,destinations,revoked FROM sources ORDER BY created DESC LIMIT 40",
            )
        if role in {"A02", "A03", "A04", "A05", "A06", "A07"}:
            records = []
            for job in db.rows(
                c, "SELECT id,result FROM jobs WHERE result_dir<>'' ORDER BY updated DESC LIMIT 25"
            ):
                e = json.loads(job["result"]).get("evidence", {})
                for r in e.get("agent_receipts", []):
                    if r["agent_id"] == role:
                        key = {
                            "A02": "signals",
                            "A03": "source_probe",
                            "A04": "story",
                            "A05": "spatial",
                            "A06": "hard_qc",
                            "A07": "copy",
                        }[role]
                        records.append(
                            {
                                "receipt": r,
                                "artifact": e.get(key),
                                "indexed_source": e.get("discovery_index") if role in {"A02","A03","A07"} else None,
                                "independent_review": e.get("supervisor") if role == "A06" else None,
                            }
                        )
            return records
        if role in {"A08", "A09"}:
            intents = db.rows(
                c,
                "SELECT id,state,payload FROM intents WHERE platform=:p ORDER BY created DESC LIMIT 30",
                p="youtube" if role == "A08" else "instagram",
            )
            for record in intents:
                p = json.loads(record.pop("payload"))
                record.update(
                    {
                        k: p.get(k)
                        for k in (
                            "intent_id",
                            "event_id",
                            "media_sha256",
                            "reason",
                            "proof",
                            "remote_id",
                            "container_id",
                        )
                    }
                )
            return intents
        if role == "A10":
            return db.rows(c, "SELECT * FROM events ORDER BY ts DESC LIMIT 80")
        if role == "A11":
            return [
                {**r, "value": json.loads(r["value"])}
                for r in db.rows(c, "SELECT * FROM runtime WHERE id IN ('capture','render','distribution')")
            ]
        if role == "A12":
            ledger = db.DATA / "capture/ledger.sqlite3"
            if not ledger.is_file():
                return []
            with closing(sqlite3.connect(ledger.as_uri() + "?mode=ro", uri=True, timeout=2)) as ring:
                ring.row_factory = sqlite3.Row
                return [
                    dict(row)
                    for row in ring.execute("""SELECT source,epoch,seq,nbytes,sha,recorded,delivered,removed
                                                         FROM segment ORDER BY id DESC LIMIT 80""")
                ]
        if role == "A13":
            return [
                {**r, "data": json.loads(r["data"])}
                for r in db.rows(c, "SELECT * FROM observations ORDER BY ts DESC LIMIT 50")
            ]
        if role == "A14":
            return [
                {**r, "data": json.loads(r["data"])}
                for r in db.rows(c, "SELECT * FROM experiment_reports ORDER BY ts DESC LIMIT 30")
            ]
        return [
            {**r, "rollout": json.loads(r["rollout"]), "definition": json.loads(r["definition"])}
            for r in db.rows(c, "SELECT * FROM experiments ORDER BY created DESC LIMIT 30")
        ]
