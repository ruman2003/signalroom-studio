"""Poll opt-in YouTube live chat and keep only short-lived keyed sender/phrase hashes."""

import hashlib
import hmac
import json
import os
from datetime import datetime

import httpx
from . import store as db
from .youtube_watch import request


def poll_once(transport=request):
    key = os.getenv("YOUTUBE_CHAT_HASH_SECRET", "")
    if len(key) < 32 or not os.getenv("YOUTUBE_DATA_API_KEY"):
        return False
    try:
        permissions = json.loads(os.getenv("YOUTUBE_CHAT_GRANTS", "{}"))
    except ValueError:
        return False
    if not isinstance(permissions, dict) or not permissions:
        return False
    with db.transaction() as c:
        suffix = (
            " FOR UPDATE SKIP LOCKED" if db.engine.dialect.name == "postgresql" else ""
        )
        chat = None
        for channel, sid in list(permissions.items())[:100]:
            grant = db.grant(c, sid) if isinstance(sid, str) else None
            if not db.allowed(grant) or grant["kind"] != "live" or not grant["active"]:
                continue
            chat = db.one(
                c,
                """SELECT t.*,v.channel_id FROM youtube_chats t JOIN youtube_catalog v ON v.video_id=t.video_id
                       WHERE v.channel_id=:channel AND v.ended='' AND t.next_poll<=:t AND t.state<>'ENDED'
                       ORDER BY t.next_poll LIMIT 1"""
                + suffix,
                t=db.now(),
                channel=channel,
            )
            if chat:
                break
        if not chat:
            return False
        token = db.uid()
        db.execute(
            c,
            "UPDATE youtube_chats SET next_poll=:t,lease=:l WHERE video_id=:v",
            t=db.now() + 120,
            l=token,
            v=chat["video_id"],
        )
    params = {
        "liveChatId": chat["chat_id"],
        "part": "snippet,authorDetails",
        "maxResults": 200,
    }
    if chat["next_token"]:
        params["pageToken"] = chat["next_token"]
    incoming = []
    cursor = chat["next_token"]
    delay = 60
    state = "ACTIVE"

    def hashed(value):
        return hmac.new(
            key.encode(), (sid + "/" + value).encode(), hashlib.sha256
        ).hexdigest()

    try:
        page = transport("liveChat/messages", params)
        delay = max(
            30,
            (int(page["pollingIntervalMillis"]) + 999) // 1000,
            int(os.getenv("YOUTUBE_CHAT_INTERVAL_SECONDS", "90")),
        )
        cursor = page.get("nextPageToken", "")
        if page.get("offlineAt"):
            state = "ENDED"
        for msg in page["items"]:
            snippet = msg["snippet"]
            if snippet.get("type") != "textMessageEvent":
                continue
            ts = round(
                datetime.fromisoformat(
                    snippet["publishedAt"].replace("Z", "+00:00")
                ).timestamp()
                * 1000
            )
            if not (db.now() - 3600) * 1000 <= ts <= (db.now() + 60) * 1000:
                continue
            incoming.append(
                {
                    "mid": "yt-" + hashed(msg["id"]),
                    "ts": ts,
                    "author": hashed(msg["authorDetails"]["channelId"]),
                    "text": hashed(
                        snippet["textMessageDetails"]["messageText"].strip().casefold()
                    ),
                }
            )
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        state, delay = "PROVIDER_UNAVAILABLE", 1800
    with db.transaction() as c:
        current = db.grant(c, sid, lock=True)
        if not db.execute(
            c,
            "UPDATE youtube_chats SET state=:s,lease='',next_poll=:t,next_token=:p WHERE video_id=:v AND lease=:l",
            s=state,
            t=db.now() + delay,
            p=cursor,
            v=chat["video_id"],
            l=token,
        ).rowcount:
            return True
        db.execute(
            c,
            "DELETE FROM chat_observations WHERE at_ms<:t",
            t=(db.now() - 3600) * 1000,
        )
        if (
            db.allowed(current)
            and current["active"]
            and current["grant_version"] == grant["grant_version"]
        ):
            for m in incoming:
                db.execute(
                    c,
                    "INSERT INTO chat_observations VALUES (:mid,:sid,:version,:ts,:author,:text) ON CONFLICT DO NOTHING",
                    sid=sid,
                    version=grant["grant_version"],
                    **m,
                )
    return True
