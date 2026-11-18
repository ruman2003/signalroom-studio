"""Compile a motivated, pitch-preserving slow section into a source/output time map."""

from .editor_io import execute, ffmpeg, local


def make_map(story, info, *, slow_motion=False):
    points = [(story.start_ms, story.end_ms, 1.0)]
    decision = "Chronological timing preserves the source"
    if slow_motion:
        if info.fps < 48:
            decision = "Insufficient temporal detail for half-speed playback"
        elif story.event_type not in {"visual_change", "source_marker"}:
            decision = "No visual beat or operator action marker at the peak"
        else:
            start = max(story.start_ms + 300, story.peak_ms - 450)
            end = min(story.end_ms - 300, story.peak_ms + 550)
            if end - start >= 400:
                points = [(story.start_ms, start, 1.0), (start, end, 0.5), (end, story.end_ms, 1.0)]
                decision = "Half speed on the selected visual beat; preserve full approach and aftermath"
    cursor = 0
    timeline = []
    for a, b, rate in points:
        length = round((b - a) / rate)
        timeline.append(
            {
                "source_start_ms": a,
                "source_end_ms": b,
                "output_start_ms": cursor,
                "output_end_ms": cursor + length,
                "rate": rate,
                "policy": "source-time.v2",
            }
        )
        cursor += length
    return timeline, decision


def to_output(source_ms, timeline):
    for span in timeline:
        if span["source_start_ms"] <= source_ms <= span["source_end_ms"]:
            return span["output_start_ms"] + round((source_ms - span["source_start_ms"]) / span["rate"])
    raise ValueError("Source time outside edit map")


def warp(clip, timeline, fps):
    """Warp an already framed and captioned intermediate; overlay pixels share the same time base."""
    if len(timeline) == 1:
        return
    origin = timeline[0]["source_start_ms"]
    graph = []
    for i, span in enumerate(timeline):
        a, b = [(span[k] - origin) / 1000 for k in ("source_start_ms", "source_end_ms")]
        speed = span["rate"]
        graph.extend(
            [
                f"[0:v:0]trim=start={a:.5f}:end={b:.5f},setpts=(PTS-STARTPTS)/{speed:.3f}[v{i}]",
                f"[0:a:0]atrim=start={a:.5f}:end={b:.5f},asetpts=PTS-STARTPTS,atempo={speed:.3f},apad,atrim=duration={(b - a) / speed:.5f}[a{i}]",
            ]
        )
    streams = "".join(f"[v{i}][a{i}]" for i in range(len(timeline)))
    graph.append(f"{streams}concat=n={len(timeline)}:v=1:a=1[v][a]")
    path = clip.with_name("warped.next.mp4")
    # 24/30fps delivery from high-frame-rate footage avoids synthetic interpolation.
    execute(
        ffmpeg(
            *local(clip),
            "-filter_complex",
            ";".join(graph),
            "-map",
            "[v]",
            "-map",
            "[a]",
            "-r",
            f"{min(fps / 2, 30):.5f}",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "20",
            "-threads",
            "2",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "128k",
            "-movflags",
            "+faststart",
            str(path),
        )
    )
    path.replace(clip)
