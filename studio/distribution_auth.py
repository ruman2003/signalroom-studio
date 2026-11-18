"""Owner-initiated OAuth setup and renewal. Token material lives in a private mounted directory."""

import argparse
import base64
import getpass
import hashlib
import hmac
import json
import os
import secrets
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

YT_SCOPES = tuple(
    "https://www.googleapis.com/auth/" + s
    for s in ("youtube.upload", "youtube.readonly", "yt-analytics.readonly")
)


def credential_status(platform, env):
    return bool(env.get(platform.upper() + "_ACCESS_TOKEN") or env.get(platform.upper() + "_OAUTH_FILE"))


def _location(platform, env):
    loc = env.get(platform.upper() + "_OAUTH_FILE", "")
    if not loc or not Path(loc).is_absolute():
        raise ValueError("Configure an absolute token-file path in a private secret directory")
    return Path(loc)


@contextmanager
def _locked(path):
    lockpath = path.with_suffix(path.suffix + ".lock")
    fd = os.open(lockpath, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        if os.name == "nt":
            import msvcrt

            if not os.fstat(fd).st_size:
                os.write(fd, b"0")
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
        else:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def _write(path, grant):
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=".oauth-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(grant, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def _form(transport, url, data):
    return transport(
        "POST", url, {"Content-Type": "application/x-www-form-urlencoded"}, urlencode(data).encode()
    )


def _token(response):
    from .distribution import Stop

    raw = response.data
    if isinstance(raw.get("data"), list) and raw["data"]:
        raw = raw["data"][0]
    if (
        not 200 <= response.status < 300
        or not isinstance(raw, dict)
        or not isinstance(raw.get("access_token"), str)
    ):
        raise Stop("NEEDS_AUTH", "oauth_exchange_denied")
    return raw


def token_for(platform, account, env, transport):
    from .distribution import Stop

    direct = env.get(platform.upper() + "_ACCESS_TOKEN")
    if direct:
        return direct
    try:
        path = _location(platform, env)
        if not path.is_file():
            raise ValueError()
        with _locked(path):
            if os.name != "nt" and path.stat().st_mode & 0o077:
                raise Stop("NEEDS_AUTH", "oauth_file_permissions")
            grant = json.loads(path.read_text(encoding="utf-8"))
            if grant["platform"] != platform or grant["account_id"] != account:
                raise Stop("BLOCKED", "oauth_file_account_mismatch")
            remaining = grant["expires_at"] - time.time()
            threshold = 300 if platform == "youtube" else 7 * 86400
            if remaining > threshold:
                return grant["access_token"]
            if platform == "youtube":
                response = _form(
                    transport,
                    "https://oauth2.googleapis.com/token",
                    dict(
                        grant_type="refresh_token",
                        refresh_token=grant["refresh_token"],
                        client_id=env["YOUTUBE_CLIENT_ID"],
                        client_secret=env["YOUTUBE_CLIENT_SECRET"],
                    ),
                )
            else:
                if remaining <= 0:
                    raise Stop("NEEDS_AUTH", "instagram_token_expired")
                query = urlencode(dict(grant_type="ig_refresh_token", access_token=grant["access_token"]))
                response = transport(
                    "GET", "https://graph.instagram.com/refresh_access_token?" + query, {}, None
                )
            fresh = _token(response)
            grant.update(
                access_token=fresh["access_token"], expires_at=int(time.time()) + int(fresh["expires_in"])
            )
            if fresh.get("refresh_token"):
                grant["refresh_token"] = fresh["refresh_token"]
            _write(path, grant)
            return grant["access_token"]
    except (KeyError, TypeError, ValueError, FileNotFoundError, PermissionError):
        raise Stop("NEEDS_AUTH", "oauth_file_unavailable_or_invalid") from None


def begin(platform, env):
    prefix = platform.upper()
    redirect = env[prefix + "_REDIRECT_URI"]
    parsed = urlsplit(redirect)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("Register a query-free HTTPS redirect URI with your provider")
    context = {"state": secrets.token_urlsafe(32), "redirect": redirect, "platform": platform}
    q = {
        "state": context["state"],
        "redirect_uri": redirect,
        "response_type": "code",
        "client_id": env[prefix + "_CLIENT_ID"],
    }
    if platform == "youtube":
        context["verifier"] = secrets.token_urlsafe(48)
        challenge = (
            base64.urlsafe_b64encode(hashlib.sha256(context["verifier"].encode()).digest())
            .decode()
            .rstrip("=")
        )
        q.update(
            access_type="offline",
            prompt="consent",
            scope=" ".join(YT_SCOPES),
            code_challenge=challenge,
            code_challenge_method="S256",
        )
        base = "https://accounts.google.com/o/oauth2/v2/auth"
    else:
        scopes = env.get(
            "INSTAGRAM_APPROVED_SCOPES", "instagram_business_basic,instagram_business_content_publishing"
        ).split(",")
        if not all(v.startswith("instagram_business_") and v.replace("_", "").isalnum() for v in scopes):
            raise ValueError("Enter comma-separated Instagram Login scopes from the app dashboard")
        q.update(scope=",".join(scopes), enable_fb_login="0")
        base = "https://www.instagram.com/oauth/authorize"
    return base + "?" + urlencode(q), context


def exchange(context, response_uri, env, transport):
    from .distribution import Client, Stop

    platform = context["platform"]
    prefix = platform.upper()
    url = urlsplit(response_uri)
    if url._replace(query="", fragment="").geturl() != context["redirect"]:
        raise ValueError("Unexpected redirect URI")
    q = parse_qs(url.query)
    if (
        "error" in q
        or len(q.get("state", [])) != 1
        or len(q.get("code", [])) != 1
        or not hmac.compare_digest(q["state"][0].encode(), context["state"].encode())
    ):
        raise ValueError("Authorization failed or callback state did not match")
    data = dict(
        code=q["code"][0],
        grant_type="authorization_code",
        redirect_uri=context["redirect"],
        client_id=env[prefix + "_CLIENT_ID"],
        client_secret=env[prefix + "_CLIENT_SECRET"],
    )
    if platform == "youtube":
        data["code_verifier"] = context["verifier"]
        token = _token(_form(transport, "https://oauth2.googleapis.com/token", data))
        if not token.get("refresh_token"):
            raise Stop("NEEDS_AUTH", "offline_access_missing")
    else:
        initial = _token(_form(transport, "https://api.instagram.com/oauth/access_token", data))
        query = urlencode(
            dict(
                grant_type="ig_exchange_token",
                access_token=initial["access_token"],
                client_secret=data["client_secret"],
            )
        )
        token = _token(transport("GET", "https://graph.instagram.com/access_token?" + query, {}, None))
    account = env["YOUTUBE_CHANNEL_ID" if platform == "youtube" else "INSTAGRAM_ACCOUNT_ID"]
    checked = dict(env, **{prefix + "_ACCESS_TOKEN": token["access_token"]})
    Client(platform, account, checked, transport).identity()
    result = {
        "platform": platform,
        "account_id": account,
        "expires_at": int(time.time()) + int(token["expires_in"]),
        "access_token": token["access_token"],
    }
    if token.get("refresh_token"):
        result["refresh_token"] = token["refresh_token"]
    return result


def main():
    from .distribution import Stop, http

    parser = argparse.ArgumentParser(description="Authorize one owner-controlled social destination")
    parser.add_argument("platform", choices=["youtube", "instagram"])
    args = parser.parse_args()
    try:
        path = _location(args.platform, os.environ)
        if not path.parent.is_dir():
            raise ValueError("Create the private token directory first")
        link, ctx = begin(args.platform, os.environ)
        print("Open this URL in your browser and authorize the intended account.\n" + link)
        redirect = getpass.getpass("Paste the complete returned redirect URL (hidden): ")
        grant = exchange(ctx, redirect, os.environ, http)
        with _locked(path):
            _write(path, grant)
        print("Destination identity verified. Stored the renewable OAuth grant.")
    except (KeyError, ValueError, OSError, Stop) as error:
        # Network and OAuth exceptions can include credential-bearing URLs.
        parser.exit(
            2,
            "Authorization could not be completed ("
            + type(error).__name__
            + "). Check the account, scopes and OAuth setup.\n",
        )


if __name__ == "__main__":
    main()
