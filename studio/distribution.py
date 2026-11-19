"""Official destination APIs. Persist each checkpoint under an exclusive intent lease."""

from __future__ import annotations

import hashlib
import json
import os
import re
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlencode, urlsplit

YT = "https://www.googleapis.com/youtube/v3"
UPLOAD = "https://www.googleapis.com/upload/youtube/v3/videos"
CHUNK = 8 * 1024 * 1024
MAX_POLLS = 180
ID = re.compile(r"[A-Za-z0-9_-]{1,128}\Z")


class Stop(Exception):
    def __init__(self, state, reason):
        super().__init__(reason)
        self.state, self.reason = state, reason


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


@dataclass
class Response:
    status: int
    data: dict
    headers: dict


def http(method, url, headers, body=None):
    """Single bounded HTTPS request. Never follow redirects carrying credentials."""
    request = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        response = urllib.request.build_opener(NoRedirect()).open(request, timeout=35)
    except urllib.error.HTTPError as error:
        response = error
    with response:
        raw = response.read(2_000_001)
        if len(raw) > 2_000_000:
            raise Stop("RECONCILE", "response_too_large")
        try:
            payload = json.loads(raw) if raw else {}
        except (ValueError, UnicodeDecodeError):
            payload = {}
        return Response(
            response.status,
            payload if isinstance(payload, dict) else {},
            {k.lower(): v for k, v in response.headers.items()},
        )


PROVIDER_HTTPS = http


def _id(value):
    if not isinstance(value, str) or not ID.fullmatch(value):
        raise Stop("BLOCKED", "invalid_identifier")
    return value


def _list(data, name):
    rows = data.get(name, [])
    return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []


def _success(response):
    if 200 <= response.status < 300:
        return response.data
    error = response.data.get("error", {})
    error = error if isinstance(error, dict) else {}
    reasons = {e.get("reason") for e in _list(error, "errors")}
    if (
        response.status == 429
        or error.get("code") in {4, 17, 32, 613}
        or reasons & {"quotaExceeded", "dailyLimitExceeded", "uploadLimitExceeded"}
    ):
        raise Stop("BLOCKED", "quota_exhausted")
    if response.status in (401, 403) or error.get("code") in {10, 190, 200}:
        raise Stop("NEEDS_AUTH", "platform_denied_access")
    if response.status >= 500:
        raise Stop("PENDING", "provider_unavailable")
    raise Stop("FAILED", "platform_http_" + str(response.status))


def _account(env, platform, expected):
    _id(expected)
    if platform not in {"youtube", "instagram"}:
        raise Stop("BLOCKED", "unsupported_destination")
    key = "YOUTUBE_CHANNEL_ID" if platform == "youtube" else "INSTAGRAM_ACCOUNT_ID"
    from .distribution_auth import credential_status

    if not env.get(key) or not credential_status(platform, env):
        raise Stop("NEEDS_AUTH", "account_authorization_missing")
    if env[key] != expected:
        raise Stop("BLOCKED", "configured_account_mismatch")


class Client:
    def __init__(self, platform, account, env, transport):
        _account(env, platform, account)
        self.account, self.platform = account, platform
        from .distribution_auth import token_for

        self.auth = {"Authorization": "Bearer " + token_for(platform, account, env, transport)}
        self.transport = transport
        version = env.get("INSTAGRAM_GRAPH_VERSION", "v27.0")
        if not re.fullmatch(r"v[1-9][0-9]*\.0", version):
            raise Stop("BLOCKED", "invalid_graph_version")
        self.graph = "https://graph.instagram.com/" + version

    def request(self, method, url, *, query=None, data=None, headers=None):
        if query:
            url += "?" + urlencode(query)
        return self.transport(method, url, self.auth | (headers or {}), data)

    def get(self, url, **query):
        return _success(self.request("GET", url, query=query))

    def identity(self):
        if self.platform == "youtube":
            result = self.get(YT + "/channels", part="id", mine="true")
            match = self.account in [r.get("id") for r in _list(result, "items")]
        else:
            result = self.get(self.graph + "/me", fields="user_id")
            match = str(result.get("user_id", "")) == self.account
        if not match:
            raise Stop("BLOCKED", "remote_account_mismatch")

    def video(self, remote_id, parts):
        result = self.get(YT + "/videos", id=_id(remote_id), part=parts)
        rows = _list(result, "items")
        if not rows:
            raise Stop("PENDING", "waiting_for_remote_media")
        video = rows[0]
        if video.get("id") != remote_id or video.get("snippet", {}).get("channelId") != self.account:
            raise Stop("BLOCKED", "remote_media_owner_mismatch")
        return video

    def reel(self, remote_id):
        media = self.get(
            self.graph + "/" + _id(remote_id),
            fields="id,owner,media_type,media_product_type,permalink,timestamp",
        )
        owner = media.get("owner")
        if (
            not isinstance(owner, dict)
            or str(owner.get("id", "")) != self.account
            or str(media.get("id")) != remote_id
        ):
            raise Stop("BLOCKED", "remote_media_owner_mismatch")
        if media.get("media_product_type") != "REELS":
            raise Stop("BLOCKED", "unexpected_media_type")
        return media


def _session(url):
    parts = urlsplit(url or "")
    if (
        parts.scheme != "https"
        or parts.netloc not in {"www.googleapis.com", "youtube.googleapis.com"}
        or not parts.path.startswith("/upload/youtube/v3/videos")
        or parts.fragment
    ):
        raise Stop("RECONCILE", "untrusted_upload_session")
    return url


def _binding(intent):
    fields = (
        "intent_id",
        "event_id",
        "platform",
        "account_id",
        "media_sha256",
        "title",
        "caption",
        "visibility",
    )
    canonical = json.dumps([intent.get(k) for k in fields], ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


class OutboxStep:
    def __init__(self, intent, checkpoint, gate, env, transport, reserve):
        self.i = dict(intent)
        self.checkpoint, self.gate, self.env, self.transport = checkpoint, gate, env, transport
        self.reserve = reserve

    def save(self, state, reason, **changes):
        self.i.update(changes, state=state, reason=reason, updated_at=datetime.now(UTC).isoformat())
        self.checkpoint(dict(self.i))
        return dict(self.i)

    def permitted(self):
        if self.env.get("APPROVAL_MODE", "DRAFT_ONLY") not in {"HUMAN_APPROVAL", "GUARDED_AUTOPUBLISH"}:
            raise Stop("BLOCKED", "draft_only")
        if self.i["visibility"] == "public" and self.env.get("PUBLIC_POSTS_ENABLED", "").lower() != "true":
            raise Stop("BLOCKED", "public_posts_disabled")
        if self.gate() is not True:
            raise Stop("BLOCKED", "current_approval_or_rights_missing")

    def before_write(self):
        self.permitted()
        if self.reserve() is not True:
            raise Stop("PENDING", "local_cadence")

    def run(self):
        i = self.i
        if i.get("state") in {"VERIFIED", "FAILED"}:
            return dict(i)
        if not all(
            isinstance(i.get(k), str) and i[k]
            for k in ("intent_id", "platform", "account_id", "media_path", "media_sha256", "title")
        ):
            raise Stop("BLOCKED", "incomplete_publish_intent")
        i.setdefault("caption", "")
        i.setdefault("visibility", "private" if i["platform"] == "youtube" else "public")
        if i["visibility"] not in {"private", "public"} or (
            i["platform"] == "instagram" and i["visibility"] != "public"
        ):
            raise Stop("BLOCKED", "unsupported_visibility")
        digest = _binding(i)
        if i.get("binding", digest) != digest:
            raise Stop("BLOCKED", "intent_changed_after_checkpoint")
        if i.get("state") == "RECONCILE" and not i.get("remote_id") and not i.get("session_url"):
            return dict(i)
        self.permitted()
        self.api = Client(i["platform"], i["account_id"], self.env, self.transport)
        if i.get("polls", 0) >= MAX_POLLS:
            raise Stop("RECONCILE", "poll_budget_exhausted")
        self.save("PENDING", "checking_remote_identity", binding=digest, polls=i.get("polls", 0) + 1)
        self.api.identity()
        if i.get("remote_id"):
            return self.verify()
        if i.get("publish_sent"):
            raise Stop("RECONCILE", "publish_outcome_unknown")
        try:
            media = Path(i["media_path"]).open("rb")
        except OSError:
            raise Stop("BLOCKED", "missing_approved_media") from None
        with media:
            size = os.fstat(media.fileno()).st_size
            if not size or hashlib.file_digest(media, "sha256").hexdigest() != i["media_sha256"]:
                raise Stop("BLOCKED", "approved_media_digest_mismatch")
            if i["platform"] == "youtube":
                return self.youtube(media, size)
            return self.instagram()

    def verify(self):
        i = self.i
        if i["platform"] == "youtube":
            item = self.api.video(i["remote_id"], "snippet,status,processingDetails")
            status = item.get("status", {})
            processing = item.get("processingDetails", {}).get("processingStatus")
            proof = {
                "id": i["remote_id"],
                "channel_id": i["account_id"],
                "visibility": status.get("privacyStatus"),
                "upload": status.get("uploadStatus"),
                "processing": processing,
                "timestamp": item["snippet"].get("publishedAt"),
            }
            if proof["upload"] in {"failed", "rejected", "deleted"} or processing in {"failed", "terminated"}:
                return self.save("FAILED", "remote_processing_failed", proof=proof)
            if proof["visibility"] != i["visibility"]:
                return self.save("RECONCILE", "remote_visibility_mismatch", proof=proof)
            if proof["upload"] != "processed" or processing != "succeeded":
                return self.save("PENDING", "remote_processing", proof=proof)
        else:
            proof = self.api.reel(i["remote_id"])
        proof["verification_transport"] = "provider_https" if self.transport is PROVIDER_HTTPS else "simulated"
        return self.save("VERIFIED", "remote_media_verified", proof=proof, session_url=None)

    def youtube(self, media, size):
        i, api = self.i, self.api
        if not i.get("session_url"):
            if len(i["title"]) > 100 or len(i["caption"].encode()) > 5000:
                raise Stop("BLOCKED", "youtube_copy_too_long")
            self.before_write()
            meta = {
                "snippet": {"title": i["title"], "description": i["caption"], "categoryId": "20"},
                "status": {"privacyStatus": i["visibility"]},
            }
            r = api.request(
                "POST",
                UPLOAD,
                query={"uploadType": "resumable", "part": "snippet,status"},
                data=json.dumps(meta).encode(),
                headers={
                    "Content-Type": "application/json",
                    "X-Upload-Content-Length": str(size),
                    "X-Upload-Content-Type": "video/mp4",
                },
            )
            _success(r)
            url = _session(r.headers.get("location"))
            return self.save("PENDING", "session_saved", session_url=url)
        url = _session(i["session_url"])
        probe = api.request(
            "PUT", url, data=b"", headers={"Content-Length": "0", "Content-Range": f"bytes */{size}"}
        )
        if probe.status in {404, 410}:
            raise Stop("RECONCILE", "upload_session_expired")
        if probe.status != 308:
            return self.accept_id(_success(probe))
        offset = 0
        received = probe.headers.get("range")
        if received:
            match = re.fullmatch(r"bytes=0-(\d+)", received)
            if not match:
                raise Stop("RECONCILE", "invalid_confirmed_offset")
            offset = int(match[1]) + 1
        if offset >= size:
            raise Stop("RECONCILE", "invalid_confirmed_offset")
        media.seek(offset)
        data = media.read(CHUNK)
        self.before_write()
        response = api.request(
            "PUT",
            url,
            data=data,
            headers={
                "Content-Type": "video/mp4",
                "Content-Range": f"bytes {offset}-{offset + len(data) - 1}/{size}",
            },
        )
        if response.status == 308:
            return self.save("PENDING", "continue_session")
        return self.accept_id(_success(response))

    def accept_id(self, data):
        value = data.get("id")
        if not isinstance(value, str) or not ID.fullmatch(value):
            raise Stop("RECONCILE", "missing_remote_id")
        return self.save("PENDING", "awaiting_remote_proof", remote_id=value)

    def ig_quota(self):
        response = self.api.get(
            self.api.graph + "/" + self.i["account_id"] + "/content_publishing_limit",
            fields="quota_usage,config",
        )
        rows = _list(response, "data")
        row = rows[0] if rows else {}
        used = row.get("quota_usage")
        config = row.get("config")
        total = config.get("quota_total") if isinstance(config, dict) else None
        if type(used) is not int or type(total) is not int or min(total, used) < 0:
            raise Stop("BLOCKED", "platform_quota_unknown")
        if used >= total:
            raise Stop("BLOCKED", "quota_exhausted")

    def ig_form(self, path, form):
        self.before_write()
        r = self.api.request(
            "POST",
            self.api.graph + "/" + self.i["account_id"] + path,
            data=urlencode(form).encode(),
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        return _success(r)

    def instagram(self):
        i = self.i
        if not i.get("container_id"):
            origin = urlsplit(self.env.get("INSTAGRAM_MEDIA_ORIGIN", ""))
            from .distribution_origin import media_url

            public_url = media_url(i, self.env)
            parts = urlsplit(public_url)
            if (
                origin.scheme != "https"
                or not origin.hostname
                or origin.username
                or origin.password
                or origin.query
                or origin.fragment
                or parts.scheme != "https"
                or parts.netloc != origin.netloc
                or parts.path != origin.path.rstrip("/") + "/" + i["media_sha256"] + ".mp4"
                or parts.fragment
            ):
                raise Stop("BLOCKED", "immutable_media_origin_required")
            if len(i["caption"]) > 2200:
                raise Stop("BLOCKED", "instagram_copy_too_long")
            self.ig_quota()
            data = self.ig_form(
                "/media", {"media_type": "REELS", "video_url": public_url, "caption": i["caption"]}
            )
            return self.save("PENDING", "container_saved", container_id=_id(data.get("id")))
        result = self.api.get(self.api.graph + "/" + _id(i["container_id"]), fields="id,status_code")
        status = result.get("status_code")
        if status in {"ERROR", "EXPIRED"}:
            raise Stop("FAILED", "container_" + status.lower())
        if status == "PUBLISHED":
            raise Stop("RECONCILE", "container_already_published")
        if status != "FINISHED":
            return self.save("PENDING", "waiting_for_container")
        self.ig_quota()
        self.before_write()
        self.save("PENDING", "publish_dispatched", publish_sent=True)
        try:
            data = self.ig_form("/media_publish", {"creation_id": i["container_id"]})
        except (OSError, Stop):
            raise Stop("RECONCILE", "publish_outcome_unknown") from None
        return self.accept_id(data)


def advance(intent, checkpoint, gate, *, transport=None, env=None, reserve=lambda: True):
    """Advance one step. Caller owns worker lease, uniqueness, scheduling and ledger."""
    job = OutboxStep(intent, checkpoint, gate, os.environ if env is None else env, transport or http, reserve)
    try:
        return job.run()
    except Stop as error:
        return job.save(error.state, error.reason)
    except (OSError, TimeoutError):
        state = "RECONCILE" if job.i.get("publish_sent") and not job.i.get("remote_id") else "PENDING"
        return job.save(state, "transport_unavailable")


YT_COUNTS = ("viewCount", "likeCount", "commentCount")
YT_INSIGHTS = (
    "engagedViews",
    "estimatedMinutesWatched",
    "averageViewDuration",
    "averageViewPercentage",
    "shares",
)
IG_INSIGHTS = ("views", "reach", "likes", "comments", "shares", "saved", "ig_reels_avg_watch_time")


def _number(value):
    if type(value) in {float, int}:
        return value
    if isinstance(value, str) and value.isascii() and value.isdigit() and len(value) < 30:
        return int(value)
    return None


def metrics(platform, account_id, remote_id, *, transport=None, env=None, start_date=None, end_date=None):
    """Return a JSON snapshot with source fields, raw measurements, date window and availability."""
    from datetime import date, timedelta

    today = datetime.now(UTC).date()
    start = date.fromisoformat(start_date) if start_date else today - timedelta(days=28)
    end = date.fromisoformat(end_date) if end_date else today
    if start > end or end > today:
        raise ValueError("invalid metrics reporting window")
    if platform not in {"youtube", "instagram"}:
        raise ValueError("unknown platform")
    fields = YT_COUNTS + YT_INSIGHTS if platform == "youtube" else IG_INSIGHTS
    result = {
        "schema_version": "MetricSnapshot.v1",
        "platform": platform,
        "account_id": account_id,
        "remote_id": remote_id,
        "observed_at_utc": datetime.now(UTC).isoformat(),
        "values": dict.fromkeys(fields),
        "raw": {},
        "errors": {},
        "state": "UNAVAILABLE",
        "report_window": {"start": start.isoformat(), "end": end.isoformat()}
        if platform == "youtube"
        else None,
    }
    settings = os.environ if env is None else env
    try:
        api = Client(platform, account_id, settings, transport or http)
        api.identity()
        if platform == "instagram":
            api.reel(remote_id)
            for name in fields:
                try:
                    raw = api.get(api.graph + "/" + remote_id + "/insights", metric=name)
                    result["raw"][name] = raw
                    for row in _list(raw, "data"):
                        values = _list(row, "values")
                        if row.get("name") == name and values:
                            result["values"][name] = _number(values[-1].get("value"))
                except Stop as exc:
                    result["errors"][name] = exc.reason
                    if exc.state in {"NEEDS_AUTH", "BLOCKED", "PENDING"}:
                        break
        else:
            video = api.video(remote_id, "snippet,statistics")
            stats = video.get("statistics", {})
            result["raw"]["statistics"] = stats
            for name in YT_COUNTS:
                result["values"][name] = _number(stats.get(name))
            raw = api.get(
                "https://youtubeanalytics.googleapis.com/v2/reports",
                ids="channel==MINE",
                filters="video==" + remote_id,
                startDate=start.isoformat(),
                endDate=end.isoformat(),
                metrics=",".join(YT_INSIGHTS),
            )
            result["raw"]["reports"] = raw
            names = [c.get("name") for c in _list(raw, "columnHeaders")]
            rows = raw.get("rows", [])
            if rows and isinstance(rows[0], list):
                for name, value in zip(names, rows[0]):
                    if name in YT_INSIGHTS:
                        result["values"][name] = _number(value)
    except Stop as exc:
        result["errors"]["account_or_report"] = exc.reason
        result["state"] = exc.state
    except OSError:
        result["errors"]["account_or_report"] = "transport_unavailable"
    available = sum(v is not None for v in result["values"].values())
    if available:
        result["state"] = "COLLECTED" if available == len(fields) else "PARTIAL"
    units = {
        "estimatedMinutesWatched": "minute",
        "averageViewDuration": "second",
        "averageViewPercentage": "percent",
        "ig_reels_avg_watch_time": "millisecond",
    }
    result["measurements"] = []
    for key, value in result["values"].items():
        version = (
            ("youtube-data-v3" if key in YT_COUNTS else "youtube-analytics-v2")
            if platform == "youtube"
            else settings.get("INSTAGRAM_GRAPH_VERSION", "v27.0")
        )
        error = result["errors"].get(key) or result["errors"].get("account_or_report")
        availability = (
            "reported"
            if value is not None
            else ("denied" if error == "platform_denied_access" else "unavailable")
        )
        result["measurements"].append(
            {
                "metric_key": key,
                "value_or_null": value,
                "availability": availability,
                "unit": units.get(key, "count"),
                "provider_api_version": version,
                "definition_version": "MetricSnapshot.v1/" + version + "/" + key,
            }
        )
    return result
