"""Acquire progressive files or creator-supplied TS streams from approved HTTPS hosts."""

import contextlib
import hashlib
import http.client
import ipaddress
import json
import math
import os
from pathlib import Path
import socket
import ssl
import subprocess
import tempfile
import time
from urllib.parse import urljoin, urlsplit


class CaptureError(ValueError):
    """A redaction-safe operator status. Never include signed URLs in the message."""


def _host(url: str):
    if (
        not isinstance(url, str)
        or len(url) > 4096
        or any(ord(c) < 33 or ord(c) > 126 for c in url)
        or "\\" in url
    ):
        raise CaptureError("INVALID_SOURCE_URL")
    try:
        p = urlsplit(url)
        host, port = p.hostname, p.port
    except ValueError:
        raise CaptureError("INVALID_SOURCE_URL") from None
    allowed = {v.strip().lower() for v in os.getenv("MEDIA_ALLOWED_HOSTS", "").split(",") if v.strip()}
    if (
        p.scheme != "https"
        or not host
        or p.username is not None
        or p.password is not None
        or port not in (None, 443)
        or p.fragment
    ):
        raise CaptureError("INVALID_SOURCE_URL")
    if host not in allowed:
        raise CaptureError("HOST_NOT_ALLOWED")
    return p, host


def _addresses(host: str) -> list[str]:
    try:
        answers = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
        addresses = [ipaddress.ip_address(record[4][0]) for record in answers]
    except (OSError, ValueError):
        raise CaptureError("SOURCE_DNS_ERROR") from None
    for addr in addresses:
        if (
            not addr.is_global
            or addr.is_multicast
            or (
                addr.version == 6
                and (
                    addr.ipv4_mapped
                    or addr.sixtofour
                    or addr.teredo
                    or addr in ipaddress.ip_network("64:ff9b::/96")
                )
            )
        ):
            raise CaptureError("NONPUBLIC_SOURCE_ADDRESS")
    if not addresses:
        raise CaptureError("SOURCE_DNS_ERROR")
    return list(dict.fromkeys(map(str, addresses)))


def validate_url(url: str) -> None:
    """Validate registration policy without contacting the source. Acquisition rechecks DNS."""
    _host(url)


class _PinnedTLS(http.client.HTTPSConnection):
    def __init__(self, host, address):
        super().__init__(host, timeout=8, context=ssl.create_default_context())
        self.address = address

    def connect(self):
        sock = socket.create_connection((self.address, 443), timeout=self.timeout)
        try:
            self.sock = self._context.wrap_socket(sock, server_hostname=self.host)
        except BaseException:
            sock.close()
            raise


@contextlib.contextmanager
def media_response(url: str):
    for hop in range(4):
        parts, host = _host(url)
        address = _addresses(host)[0]
        conn = _PinnedTLS(host, address)
        try:
            path = parts.path or "/"
            conn.request(
                "GET",
                path + ("?" + parts.query if parts.query else ""),
                headers={"Accept-Encoding": "identity"},
            )
            response = conn.getresponse()
            if response.status in (301, 302, 303, 307, 308):
                location = response.getheader("Location")
                if not location or hop == 3:
                    raise CaptureError("INVALID_SOURCE_REDIRECT")
                url = urljoin(url, location)
                continue
            if response.status != 200:
                raise CaptureError(f"SOURCE_HTTP_{response.status}")
            if response.getheader("Content-Encoding", "identity").lower() != "identity":
                raise CaptureError("ENCODED_SOURCE_REFUSED")
            yield response
            return
        except (OSError, http.client.HTTPException):
            raise CaptureError("SOURCE_CONNECTION_ERROR") from None
        finally:
            conn.close()


def probe_file(path: Path, formats: str = "mov,matroska,webm,mpegts") -> dict:
    try:
        run = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-protocol_whitelist",
                "file",
                "-format_whitelist",
                formats,
                "-show_entries",
                "format=duration,format_name,size:stream=index,codec_type,codec_name,width,height,time_base,start_pts,duration_ts,start_time,duration",
                "-of",
                "json",
                str(path.resolve()),
            ],
            capture_output=True,
            timeout=20,
            check=True,
        )
        result = json.loads(run.stdout)
        duration = float(result["format"]["duration"])
        streams = result["streams"]
        videos = [s for s in streams if s["codec_type"] == "video"]
        if not math.isfinite(duration) or not 0 < duration <= int(os.getenv("MAX_MEDIA_SECONDS", "10800")):
            raise CaptureError("MEDIA_DURATION_LIMIT")
        if (
            len(videos) != 1
            or len(streams) > 8
            or not 0 < videos[0]["width"] * videos[0]["height"] <= 4096 * 2304
        ):
            raise CaptureError("UNSUPPORTED_STREAM_LAYOUT")
        return result
    except (OSError, subprocess.SubprocessError, KeyError, TypeError, ValueError):
        raise CaptureError("INVALID_OR_UNSUPPORTED_MEDIA") from None


def checksum(path: Path) -> str:
    with path.open("rb") as inp:
        return hashlib.file_digest(inp, "sha256").hexdigest()


def download_url(url: str, dest: Path) -> None:
    """Bounded, DNS-pinned direct-media download. Publish the file only after probing."""
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    cap = int(os.getenv("MAX_MEDIA_BYTES", "1073741824"))
    deadline = time.monotonic() + int(os.getenv("MEDIA_FETCH_TIMEOUT_SECONDS", "300"))
    with media_response(url) as stream:
        media_type = stream.getheader("Content-Type", "").split(";")[0].strip().lower()
        if media_type not in {
            "video/mp4",
            "video/quicktime",
            "video/webm",
            "video/x-matroska",
            "video/mp2t",
            "application/octet-stream",
        }:
            raise CaptureError("DIRECT_VIDEO_REQUIRED")
        size = stream.getheader("Content-Length")
        if size is not None and (not size.isdecimal() or not 0 < int(size) <= cap):
            raise CaptureError("MEDIA_SIZE_LIMIT")
        fd, name = tempfile.mkstemp(dir=dest.parent, suffix=".part")
        tmp = Path(name)
        try:
            total = 0
            with os.fdopen(fd, "wb") as out:
                while chunk := stream.read1(65536):
                    total += len(chunk)
                    if total > cap or time.monotonic() > deadline:
                        raise CaptureError("MEDIA_TRANSFER_LIMIT")
                    out.write(chunk)
                out.flush()
                os.fsync(out.fileno())
            if size is not None and int(size) != total:
                raise CaptureError("INCOMPLETE_SOURCE")
            probe_file(tmp)
            tmp.replace(dest)
        finally:
            tmp.unlink(missing_ok=True)
