"""Trusted media subprocess boundary. Only local self-contained media containers are accepted."""

import hashlib
import json
import math
import re
import subprocess
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

import numpy as np


def digest(path: Path) -> str:
    with path.open("rb") as reader:
        return hashlib.file_digest(reader, "sha256").hexdigest()


def execute(command: list[str], *, cwd: Path | None = None, timeout: int = 600) -> bytes:
    try:
        result = subprocess.run(
            command,
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
        )
    except FileNotFoundError as exc:
        raise RuntimeError(f"Missing media executable {command[0]}") from exc
    except subprocess.TimeoutExpired as exc:
        raise ValueError("Media processing exceeded its time budget") from exc
    if result.returncode:
        # File paths, media metadata and FFmpeg diagnostics can contain untrusted text.
        raise ValueError(f"{command[0]} rejected the input or media operation (exit {result.returncode})")
    return result.stdout


def local(path: Path) -> list[str]:
    return [
        "-protocol_whitelist",
        "file,pipe",
        "-format_whitelist",
        "mov,matroska,webm,mpegts,avi,flv,ogg",
        "-threads",
        "2",
        "-i",
        str(path.resolve()),
    ]


def ffmpeg(*options) -> list[str]:
    return [
        "ffmpeg",
        "-nostdin",
        "-hide_banner",
        "-v",
        "error",
        "-filter_threads",
        "2",
        "-filter_complex_threads",
        "2",
        "-y",
        *map(str, options),
    ]


@dataclass(frozen=True)
class Probe:
    width: int
    height: int
    duration_ms: int
    fps: float
    video_codec: str
    audio_codec: str | None
    pixel_format: str
    audio_ms: int | None
    video_ms: int | None


def probe(path: Path) -> Probe:
    if not path.is_file():
        raise ValueError("Missing input media")
    info = json.loads(
        execute(
            ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", *local(path)],
            timeout=45,
        )
    )
    video = next(
        (
            s
            for s in info.get("streams", [])
            if s["codec_type"] == "video" and not s.get("disposition", {}).get("attached_pic")
        ),
        None,
    )
    if video is None:
        raise ValueError("A decodable video track is required")
    audio = next((s for s in info["streams"] if s["codec_type"] == "audio"), None)

    def milliseconds(value):
        if value is None or value == "N/A":
            return None
        seconds = float(value)
        return round(1000 * seconds) if math.isfinite(seconds) else None

    duration = milliseconds(info.get("format", {}).get("duration"))
    if duration is None or not 600 <= duration <= 7_200_000:
        raise ValueError("Media duration must be between 0.6 seconds and 2 hours")
    width, height = video["width"], video["height"]
    if not 16 <= min(width, height) or max(width, height) > 7680 or width * height > 34_000_000:
        raise ValueError("Unsupported frame dimensions")
    if any(abs(int(s.get("rotation", 0))) % 360 for s in video.get("side_data_list", [])):
        raise ValueError("Normalize the source display rotation before intake")
    sar = video.get("sample_aspect_ratio")
    if sar not in ("1:1", "0:1", "N/A", None):
        raise ValueError("Normalize non-square source pixels before intake")
    raw_rate = video.get("avg_frame_rate") or "0/1"
    fps = float(Fraction(raw_rate)) if raw_rate != "0/0" else 0
    return Probe(
        width,
        height,
        duration,
        fps,
        video["codec_name"],
        audio and audio["codec_name"],
        video.get("pix_fmt", ""),
        milliseconds(audio.get("duration")) if audio else None,
        milliseconds(video.get("duration")),
    )


def frames(
    path: Path, fps: float, *, size=(96, 54), start_ms=0, duration_ms=None, crop_filter: str | None = None
) -> np.ndarray:
    w, h = size
    vf = [f"fps={fps:.8f}"]
    if crop_filter:
        vf.append(crop_filter)
    vf.extend([f"scale={w}:{h}:flags=area", "format=gray"])
    trim = ["-t", f"{duration_ms / 1000:.6f}"] if duration_ms is not None else []
    data = execute(
        ffmpeg(
            "-ss",
            f"{start_ms / 1000:.6f}",
            *local(path),
            *trim,
            "-map",
            "0:V:0",
            "-vf",
            ",".join(vf),
            "-an",
            "-f",
            "rawvideo",
            "-threads",
            "1",
            "pipe:1",
        )
    )
    return np.frombuffer(data, np.uint8).reshape(-1, h, w)


def pcm(path: Path, *, start_ms=0, duration_ms=None, rate=4000) -> np.ndarray:
    trim = ["-t", f"{duration_ms / 1000:.6f}"] if duration_ms is not None else []
    data = execute(
        ffmpeg(
            "-ss",
            f"{start_ms / 1000:.6f}",
            *local(path),
            *trim,
            "-map",
            "0:a:0",
            "-vn",
            "-ac",
            "1",
            "-ar",
            str(rate),
            "-f",
            "s16le",
            "pipe:1",
        )
    )
    return np.frombuffer(data, dtype="<i2")


def loudness(path: Path) -> dict:
    """Decode the actual audio at its native rate and measure intersample peaks."""
    cmd = [
        "ffmpeg",
        "-nostdin",
        "-hide_banner",
        "-loglevel",
        "info",
        *local(path),
        "-map",
        "0:a:0",
        "-vn",
        "-af",
        "loudnorm=I=-16:TP=-1.5:LRA=11:print_format=json",
        "-f",
        "null",
        "-",
    ]
    completed = subprocess.run(
        cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=180
    )
    report = completed.stderr.decode("utf-8", errors="replace")
    blocks = re.findall(r'\{\s*"input_i".*?\}', report, flags=re.DOTALL)
    if completed.returncode or not blocks:
        raise ValueError("Could not measure encoded loudness")
    values = json.loads(blocks[-1])

    def finite(key):
        value = float(values[key])
        return value if math.isfinite(value) else None

    return {"integrated_lufs": finite("input_i"), "true_peak_dbtp": finite("input_tp")}
