"""Short-lived access to one digest-checked approved render for an Instagram container."""

import hashlib
import hmac
import os
import time
from urllib.parse import urlencode


def signature(intent_id, digest, expiry, secret):
    return hmac.new(
        secret.encode(), f"ig-delivery/v1/{intent_id}/{digest}/{expiry}".encode(), hashlib.sha256
    ).hexdigest()


def media_url(intent, env):
    base = env.get("INSTAGRAM_MEDIA_ORIGIN", "").rstrip("/")
    url = base + "/" + intent["media_sha256"] + ".mp4"
    secret = env.get("MEDIA_DELIVERY_SECRET", "")
    if base.endswith("/delivery"):
        if len(secret) < 32:
            from .distribution import Stop

            raise Stop("BLOCKED", "delivery_signing_key_missing")
        expiry = int(time.time()) + 3600
        sig = signature(intent["intent_id"], intent["media_sha256"], expiry, secret)
        return url + "?" + urlencode({"intent": intent["intent_id"], "expiry": expiry, "sig": sig})
    return intent.get("media_url") or url


def authorized(intent_id, digest, expiry, sig):
    secret = os.getenv("MEDIA_DELIVERY_SECRET", "")
    now = int(time.time())
    return (
        len(secret) >= 32
        and len(sig) == 64
        and sig.isascii()
        and now < expiry <= now + 3600
        and hmac.compare_digest(signature(intent_id, digest, expiry, secret), sig)
    )
