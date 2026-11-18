"""Read-only Twitch live metadata. Discovery never adds a recorder or a rights grant."""

import argparse
import http.client
import json
import os
from urllib.parse import urlencode

from .capture_net import CaptureError


def _get(host, path, headers):
    connection = http.client.HTTPSConnection(host, timeout=10)
    try:
        connection.request("GET", path, headers=headers)
        response = connection.getresponse()
        if response.status in (401, 403):
            raise CaptureError("NEEDS_AUTH")
        if response.status != 200:
            raise CaptureError(f"TWITCH_HTTP_{response.status}")
        body = response.read(1048577)
        if len(body) > 1048576:
            raise CaptureError("TWITCH_RESPONSE_LIMIT")
        return json.loads(body)
    except (OSError, http.client.HTTPException, json.JSONDecodeError):
        raise CaptureError("TWITCH_UNAVAILABLE") from None
    finally:
        connection.close()


def discover_streams(authorized_user_ids=(), *, game_id=None):
    """One page of official Helix results. A game query may return unlicensed creators."""
    allowed = set(authorized_user_ids)
    if len(allowed) > 100 or not all(isinstance(x, str) and x.isascii() and x.isdigit() for x in allowed):
        raise CaptureError("INVALID_BROADCASTER_IDS")
    if game_id is None and not allowed:
        return []
    if game_id is not None and not (isinstance(game_id, str) and game_id.isascii() and game_id.isdigit()):
        raise CaptureError("INVALID_GAME_ID")
    token = os.getenv("TWITCH_APP_TOKEN")
    client = os.getenv("TWITCH_CLIENT_ID")
    if not token or not client:
        raise CaptureError("NEEDS_AUTH")
    identity = _get("id.twitch.tv", "/oauth2/validate", {"Authorization": "OAuth " + token})
    if identity.get("client_id") != client:
        raise CaptureError("TWITCH_ACCOUNT_MISMATCH")
    filters = [("game_id", game_id)] if game_id else [("user_id", x) for x in sorted(allowed)]
    data = _get(
        "api.twitch.tv",
        "/helix/streams?" + urlencode([("first", "100"), *filters]),
        {"Authorization": "Bearer " + token, "Client-Id": client},
    )
    return [
        {
            **{
                k: item.get(k)
                for k in (
                    "id",
                    "user_id",
                    "user_login",
                    "game_id",
                    "game_name",
                    "title",
                    "viewer_count",
                    "started_at",
                )
            },
            "registered_creator": item.get("user_id") in allowed,
            "provider": "twitch",
        }
        for item in data["data"]
    ]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--game-id")
    parser.add_argument("--creator", action="append", default=[])
    args = parser.parse_args()
    try:
        print(json.dumps(discover_streams(args.creator, game_id=args.game_id), ensure_ascii=False, indent=2))
    except CaptureError as err:
        parser.exit(2, str(err) + "\n")
