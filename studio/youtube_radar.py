"""Refresh public GTA VI video metadata. Local and scheduled cloud runs use the same ranking."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import html
import json
import math
from pathlib import Path
import re
import time
import xml.etree.ElementTree as ET

import httpx

CREATORS = {
    "CarryMinati": "UCj22tfcQrWG7EMEKS0qLeEg",
    "CarryisLive": "UC0IWRLai-BAwci_e9MylNGw",
    "Mythpat": "UCx6F-rETGiz7xf_vkMmX2yQ",
    "Techno Gamerz": "UCX8pnu3DYUnx8qy8V_c6oHg",
    "GamerFleet": "UCWxcAUWjF3B_S6fFLqOh7Rw",
    "TWO-SIDE GAMERS": "UCjcznDheq78TNlCQb6dKz0g",
    "IShowSpeed": "UCWsDFcIhY2DBi3GB5uykGXA",
    "Typical Gamer": "UC2wKfjlioOCLP4xQMOWNcgg",
    "TGG": "UChLDRvS2OeJ0f5Xi2j7uofA",
    "theRadBrad": "UCpqXJOEqGS-TCnazcHCo0rA",
}
TOPIC = re.compile(r"\b(?:gta|grand theft auto)\s*(?:6|vi)\b", re.I)
NUM = r"[\d,.]+[KMB]?"


def number(text):
    m = re.fullmatch(r"([\d,.]+)([KMB]?)", text.strip(), re.I)
    return (
        int(
            float(m[1].replace(",", ""))
            * {"": 1, "K": 1000, "M": 1000000, "B": 1000000000}[m[2].upper()]
        )
        if m
        else None
    )


def get(url):
    r = httpx.get(url, timeout=12, follow_redirects=True)
    r.raise_for_status()
    return r.text


def feed(name):
    cid = CREATORS[name]
    root = ET.fromstring(
        get("https://www.youtube.com/feeds/videos.xml?channel_id=" + cid)
    )
    out = []
    for entry in root.findall("{*}entry"):
        title = entry.findtext("{*}title", "")
        if not TOPIC.search(title):
            continue
        vid = entry.findtext("{*}videoId", "")
        stats = entry.find(".//{*}statistics")
        if re.fullmatch(r"[\w-]{11}", vid):
            out.append(
                dict(
                    id=vid,
                    title=title,
                    creator=name,
                    channel_id=cid,
                    published=entry.findtext("{*}published"),
                    views=int(stats.get("views", 0)) if stats is not None else None,
                    metric_source="youtube_feed",
                )
            )
    if out:
        try:
            s = get("https://www.youtube.com/channel/" + cid)
            vanity = re.search(
                r'"vanityChannelUrl":"https://(?:www\.)?youtube\.com/(@[^"/]+)"',
                s,
                re.I,
            )
            m = (
                re.search(
                    r'"subtitle":\{"content":"[^"]{0,12}'
                    + re.escape(vanity[1])
                    + r'[^"]{1,20}?('
                    + NUM
                    + r") subscribers",
                    s,
                    re.I,
                )
                if vanity
                else None
            )
            for row in out:
                row["subscribers"] = number(m[1]) if m else None
        except httpx.HTTPError:
            pass
    return out


def chart(region):
    s = get("https://yt50.app/" + region + "/gaming")
    matches = re.findall(
        r'<h2\b[^>]*>\s*<a[^>]+href="/'
        + region
        + r'/v/([\w-]{11})"[^>]*>(.*?)</a></h2>(.*?)</div>',
        s,
        re.S,
    )
    if not matches:
        raise ValueError("Chart format unavailable")
    out = []
    for rank, (vid, raw, details) in enumerate(matches, 1):
        title = html.unescape(re.sub("<[^>]+>", "", raw))
        if not TOPIC.search(title):
            continue
        fields = [
            html.unescape(re.sub("<[^>]+>", "", v)).strip()
            for v in re.findall(r"<p\b[^>]*>(.*?)</p>", details, re.S)
        ]
        if len(fields) < 3:
            continue
        views = re.search("Views\\s*(" + NUM + ")", fields[1], re.I)
        out.append(
            dict(
                id=vid,
                title=title,
                creator=fields[0],
                views=number(views[1]) if views else None,
                likes=number(fields[2].split("·")[0]),
                region=region,
                rank=rank,
                metric_source="chart_" + region,
            )
        )
    return out


def prioritize(rows, previous, now):
    old = {v["id"]: v for v in previous.get("videos", [])}
    for r in rows:
        p = old.get(r["id"], {})
        age = now - previous.get("checked_at", now)
        rate = None
        if (
            300 <= age <= 86400
            and r.get("metric_source") == p.get("metric_source")
            and r.get("views") is not None
            and p.get("views") is not None
        ):
            rate = max(0, round((r["views"] - p["views"]) * 3600 / age))
        r["views_per_hour"] = rate
        size = min(1, math.log10(1 + (r.get("subscribers") or 0)) / 8)
        trend = max(
            (1 - (rank - 1) / 50 for rank in r.get("chart_ranks", {}).values()),
            default=0,
        )
        growth = min(1, math.log10(1 + (rate or 0)) / 6)
        r["priority"] = round(100 * (0.25 * size + 0.40 * trend + 0.35 * growth), 2)
        r["url"] = "https://www.youtube.com/watch?v=" + r["id"]
    return sorted(rows, key=lambda r: (-r["priority"], -(r.get("views") or 0), r["id"]))


def refresh(path):
    previous = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    rows = {}
    sources = {}
    now = int(time.time())
    with ThreadPoolExecutor(max_workers=8) as pool:
        jobs = [(name, pool.submit(feed, name)) for name in CREATORS] + [
            (r, pool.submit(chart, r)) for r in ("in", "us")
        ]
        for name, f in jobs:
            try:
                batch = f.result()
            except (httpx.HTTPError, ValueError, ET.ParseError) as exc:
                sources[name] = type(exc).__name__
                continue
            sources[name] = "ok"
            for item in batch:
                r = rows.setdefault(item["id"], dict(item))
                if item.get("rank"):
                    r.setdefault("chart_ranks", {})[name] = item["rank"]
                    if item.get("likes") is not None:
                        r["likes"] = item["likes"]
    if not any(v == "ok" for v in sources.values()):
        raise RuntimeError("All discovery sources unavailable")
    data = {
        "checked_at": now,
        "utc": datetime.fromtimestamp(now, timezone.utc).isoformat(),
        "sources": sources,
        "videos": prioritize(list(rows.values()), previous, now),
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".next")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)
    return data


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--output", type=Path, default=Path("var/youtube-radar.json"))
    report = refresh(p.parse_args().output)
    print(report["utc"], len(report["videos"]), "video candidates;", report["sources"])


def monitor(stop):
    import logging
    import os
    from . import store as db

    logger = logging.getLogger(__name__)
    path = db.DATA / "youtube-radar.json"
    while not stop.is_set():
        try:
            age = time.time() - path.stat().st_mtime if path.exists() else float("inf")
            interval = max(
                900, int(os.environ.get("YOUTUBE_RADAR_INTERVAL_SECONDS", "3600"))
            )
            if age >= interval:
                data = refresh(path)
                enqueue_permitted(data)
        except Exception:
            logger.exception("Public YouTube discovery refresh failed")
        stop.wait(60)


def enqueue_permitted(data):
    """One versioned direct-media grant per creator, pointing to their video-ID archive template."""
    import os
    from . import store as db

    mapping = json.loads(os.getenv("YOUTUBE_ARCHIVE_GRANTS", "{}"))
    if not isinstance(mapping, dict) or not mapping:
        return
    with db.transaction() as c:
        for row in data["videos"]:
            auth = mapping.get(row.get("channel_id"))
            if not isinstance(auth, dict) or not row.get("published"):
                continue
            src = db.grant(c, auth.get("source_id"), lock=True)
            if (
                not db.allowed(src)
                or src["kind"] != "url"
                or src["grant_version"] != auth.get("grant_version")
            ):
                continue
            if "{video_id}" not in src["locator"]:
                continue
            from urllib.parse import urlsplit

            if "{video_id}" not in urlsplit(src["locator"]).path:
                continue
            db.execute(
                c,
                """INSERT INTO youtube_catalog VALUES (:id,:channel_id,:creator,:title,:published,'',:views,:now)
                        ON CONFLICT(video_id) DO NOTHING""",
                **{**row, "views": row.get("views") or 0, "now": data["checked_at"]},
            )
            db.execute(
                c,
                """INSERT INTO archive_links VALUES (:v,:s,:g,NULL,'QUEUED','',0,0,'')
                         ON CONFLICT(video_id) DO NOTHING""",
                v=row["id"],
                s=src["id"],
                g=src["grant_version"],
            )
            db.execute(
                c,
                """INSERT INTO youtube_priorities VALUES (:v,:s) ON CONFLICT(video_id)
                       DO UPDATE SET score=excluded.score""",
                v=row["id"],
                s=row["priority"],
            )
