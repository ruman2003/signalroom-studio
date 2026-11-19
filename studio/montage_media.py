"""Compile a chronological, credited edit from independently verified local excerpts."""

import json
import os
import shutil
from datetime import UTC, datetime
from fractions import Fraction
from pathlib import Path

import numpy as np

from .editor_io import digest, execute, ffmpeg, local, probe

ROLES = {
    "countdown": "Countdown",
    "first_gameplay": "First gameplay",
    "discovery": "Discovery",
    "reaction": "Creator reaction",
    "footage": "Footage",
    "soundtrack": "Soundtrack",
}


def utc_text(ms):
    return datetime.fromtimestamp(ms / 1000, UTC).strftime("%d %b %Y  %H:%M:%S UTC")


def bounds(path, start_ms, end_ms):
    meta = json.loads(
        execute(
            [
                "ffprobe",
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-show_entries",
                "format=start_time:stream=start_pts,time_base",
                "-of",
                "json",
                *local(path),
            ]
        )
    )
    v = meta["streams"][0]
    if "start_pts" not in v:
        raise ValueError("Missing video PTS origin")
    origin, tb = int(v["start_pts"]), Fraction(v["time_base"])
    # Read packet display timestamps in a bounded interval, including reordered B-frames.
    file_start = Fraction(meta["format"]["start_time"])
    first = file_start + Fraction(start_ms, 1000)
    last = file_start + Fraction(end_ms, 1000)
    seek_time = max(float(file_start), float(first) - 2)
    rows = json.loads(
        execute(
            [
                "ffprobe",
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-read_intervals",
                f"{seek_time}%{float(last) + 2}",
                "-show_entries",
                "packet=pts",
                "-of",
                "json",
                *local(path),
            ]
        )
    )["packets"]
    found = sorted(
        int(p["pts"]) for p in rows if "pts" in p and first <= int(p["pts"]) * tb < last
    )
    if not found:
        raise ValueError("No timestamped video was decoded in the selected range.")
    return {
        "container_start_seconds": str(file_start),
        "video_stream_start_pts": origin,
        "first_frame_pts": found[0],
        "last_frame_pts": found[-1],
        "time_base": str(tb),
        "frame_packets": len(found),
    }


def _text(path, label):
    path.write_text(label, encoding="utf-8")


def _decoded_view(path, seconds, transform):
    raw = execute(
        ffmpeg(
            "-ss",
            str(seconds),
            *local(path),
            "-map",
            "0:v:0",
            "-vf",
            transform + "scale=96:54",
            "-frames:v",
            "1",
            "-pix_fmt",
            "rgb24",
            "-f",
            "rawvideo",
            "pipe:1",
        )
    )
    if len(raw) != 96 * 54 * 3:
        raise ValueError("Missing frame during montage source comparison.")
    return np.frombuffer(raw, dtype=np.uint8).astype(np.int16)


def render(sequence, music, out):
    out.mkdir(parents=True, exist_ok=True)
    font = next(
        (
            p
            for p in (
                Path(os.getenv("MONTAGE_FONT", "")),
                Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
                Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts" / "segoeui.ttf",
            )
            if p.is_file()
        ),
        None,
    )
    if font is None:
        raise ValueError(
            "Configure MONTAGE_FONT with a local font suitable for the source credits."
        )
    # A local fixed filter path avoids FFmpeg interpreting spaces or the Windows drive colon.
    shutil.copyfile(font, out / "credit-font.ttf")
    try:
        return _render(sequence, music, out)
    finally:
        (out / "credit-font.ttf").unlink(missing_ok=True)


def _render(sequence, music, out):
    timeline = []
    cursor = 0
    for i, event in enumerate(sequence):
        path = Path(event["path"])
        if digest(path) != event["digest"]:
            raise ValueError("Input media checksum changed.")
        inf = probe(path)
        p = event["proof"]
        a, b = p["start_ms"], p["end_ms"]
        if b > inf.duration_ms:
            raise ValueError("Excerpt extends beyond its source.")
        pts = bounds(path, a, b)
        duration = (b - a) / 1000
        origin = p["asset_utc_ms"] + a
        _text(out / "credit.txt", p["credit"])
        _text(
            out / "role.txt",
            ("SYNTHETIC FIXTURE  /  " if event["fixture"] else "")
            + ROLES[p["role"]].upper(),
        )
        _text(out / "time.txt", utc_text(origin))
        _text(out / "music.txt", "Music: " + music["proof"]["credit"] if music else "")

        def line(file, size, y, color):
            return f"drawtext=fontfile=credit-font.ttf:textfile={file}.txt:expansion=none:fontsize={size}:fontcolor={color}:x=75:y={y}:fix_bounds=1"

        # Full source frame in a dedicated image band. All typography uses separate space.
        graph = (
            "[0:v:0]setpts=PTS-STARTPTS,split=2[v1][v2];"
            "[v1]scale=90:160:force_original_aspect_ratio=increase,crop=90:160,boxblur=8:2,"
            "eq=brightness=-0.21:saturation=0.72,scale=1080:1920,setsar=1[bg];"
            "[v2]scale=1080:1250:force_original_aspect_ratio=decrease:force_divisible_by=2,setsar=1[fg];"
            "[bg][fg]overlay=(W-w)/2:(H-h)/2,"
            + ",".join(
                [
                    line("role", 38, 180, "0xFFD1B4"),
                    line("credit", 42, 250, "white"),
                    line("time", 35, 1630, "white"),
                    line("music", 29, 1720, "0xDDDDDD"),
                    "fps=30",
                    "format=yuv420p",
                ]
            )
            + "[v]"
        )
        opts = ["-ss", str(a / 1000), *local(path)]
        if not (p["use_original_audio"] and inf.audio_codec):
            opts += ["-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo"]
        au = "0:a:0" if p["use_original_audio"] and inf.audio_codec else "1:a:0"
        execute(
            ffmpeg(
                *opts,
                "-filter_complex",
                graph,
                "-map",
                "[v]",
                "-map",
                au,
                "-t",
                str(duration),
                "-af",
                "aresample=48000,apad,alimiter=limit=.86:level=false:latency=true",
                "-c:v",
                "libx264",
                "-preset",
                "veryfast",
                "-threads",
                "2",
                "-crf",
                "21",
                "-c:a",
                "aac",
                "-ac",
                "2",
                "-ar",
                "48000",
                "-b:a",
                "128k",
                "-map_metadata",
                "-1",
                f"part-{i}.mp4",
            ),
            cwd=out,
        )
        part_ms = round(probe(out / f"part-{i}.mp4").video_ms or (b - a))
        timeline.append(
            {
                "event_id": event["id"],
                "source_id": event["source_id"],
                "job_id": event["job_id"],
                "capture_epoch": event["epoch"],
                "input_sha256": event["digest"],
                "grant_version": event["grant_version"],
                "asset_start_ms": a,
                "asset_end_ms": b,
                "epoch_start_ms": event["offset_ms"] + a,
                "epoch_end_ms": event["offset_ms"] + b,
                "pts": pts,
                "utc_start_ms": origin,
                "utc_end_ms": origin + b - a,
                "uncertainty_ms": p["uncertainty_ms"],
                "clock_evidence": p["clock_evidence"],
                "role": p["role"],
                "fixture": event["fixture"],
                "credit": p["credit"],
                "observed": p["observed"],
                "rights_reference": p["rights_reference"],
                "audio": ("source" if au == "0:a:0" else "silence"),
                "output_start_ms": cursor,
                "output_end_ms": cursor + part_ms,
            }
        )
        cursor += part_ms
    _text(
        out / "sequence.txt",
        "".join(
            f"file 'part-{i}.mp4'\nduration {(e['output_end_ms'] - e['output_start_ms']) / 1000:.6f}\n"
            for i, e in enumerate(timeline)
        ),
    )
    # Filename list is generated from integer indices, never source names.
    args = [
        "-f",
        "concat",
        "-safe",
        "1",
        "-protocol_whitelist",
        "file",
        "-i",
        "sequence.txt",
    ]
    track = None
    if music:
        path = Path(music["path"])
        p = music["proof"]
        if (
            digest(path) != music["digest"]
            or not probe(path).audio_codec
            or p["end_ms"] - p["start_ms"] < cursor
        ):
            raise ValueError(
                "A licensed soundtrack with audio spanning the full edit is required."
            )
        args += [
            "-ss",
            str(p["start_ms"] / 1000),
            *local(path),
            "-filter_complex",
            "[1:a:0]volume=0.14[m];[0:a:0][m]amix=inputs=2:duration=first:normalize=0,alimiter=limit=.9:level=false:latency=true[a]",
            "-map",
            "0:v:0",
            "-map",
            "[a]",
            "-c:a",
            "aac",
            "-b:a",
            "160k",
        ]
        track = {
            "event_id": music["id"],
            "input_sha256": music["digest"],
            "source_id": music["source_id"],
            "grant_version": music["grant_version"],
            "start_ms": p["start_ms"],
            "used_ms": cursor,
            "credit": p["credit"],
            "license": p["rights_reference"],
        }
    else:
        args += ["-map", "0:v:0", "-map", "0:a:0", "-c:a", "aac", "-b:a", "128k"]
    output = out / "montage.mp4"
    execute(
        ffmpeg(
            *args,
            "-c:v",
            "copy",
            "-t",
            str(cursor / 1000),
            "-movflags",
            "+faststart",
            output,
        ),
        cwd=out,
    )
    info = probe(output)
    if (info.width, info.height, info.video_codec, info.audio_codec) != (
        1080,
        1920,
        "h264",
        "aac",
    ) or abs(info.duration_ms - cursor) > 160:
        raise ValueError("Montage failed duration, codec or geometry checks.")
    execute(ffmpeg("-xerror", *local(output), "-f", "null", "-"))
    matches = []
    for e, t in zip(sequence, timeline):
        src = Path(e["path"])
        inf = probe(src)
        factor = min(1080 / inf.width, 1250 / inf.height)
        w = min(1080, max(2, 2 * round(inf.width * factor / 2)))
        h = min(1250, max(2, 2 * round(inf.height * factor / 2)))
        crop = f"crop={w}:{h}:{(1080 - w) // 2}:{(1920 - h) // 2},"
        at = (t["output_end_ms"] - t["output_start_ms"]) / 2000
        actual = _decoded_view(output, t["output_start_ms"] / 1000 + at, crop)
        # The output runs at 30 fps. Compare adjacent source frames to account for CFR rounding.
        candidate_times = [
            t["asset_start_ms"] / 1000 + at + x / max(inf.fps, 1) for x in (-1, 0, 1)
        ]
        distance = min(
            float(np.abs(actual - _decoded_view(src, when, "")).mean())
            for when in candidate_times
            if t["asset_start_ms"] / 1000 <= when < t["asset_end_ms"] / 1000
        )
        if distance > 17:
            raise ValueError("The final montage view differs from its source excerpt.")
        matches.append(
            {
                "event_id": e["id"],
                "output_ms": round(t["output_start_ms"] + at * 1000),
                "mean_absolute_rgb_error": round(distance, 3),
            }
        )
    for f in out.glob("part-*.mp4"):
        f.unlink()
    return {
        "schema_version": "montage.v1",
        "timeline": timeline,
        "music": track,
        "sha256": digest(output),
        "qc": {
            "full_decode": True,
            "width": info.width,
            "height": info.height,
            "duration_ms": info.duration_ms,
            "codecs": [info.video_codec, info.audio_codec],
            "source_frame_matches": matches,
        },
        "editorial_review": "OWNER_REQUIRED",
    }
