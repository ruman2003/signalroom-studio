"""Local evidence-to-render pipeline; all FFmpeg filters are compiled from bounded typed data."""

import json
import math
import time
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from .editor_io import digest, execute, ffmpeg, local, probe
from .editor_evidence import attach_receipts, copy_for
from .editor_plan import Cue, Region, scout, spatial_plan, temporal_plan
from .editor_qc import geometry, inspect_render
from .editor_time import make_map, to_output, warp
from . import world_edit
from .schedule_version import release_hash


def _timestamp(ms):
    seconds, milli = divmod(ms, 1000)
    minutes, sec = divmod(seconds, 60)
    hours, minute = divmod(minutes, 60)
    return f"{hours:02}:{minute:02}:{sec:02},{milli:03}"


def _captions(cues, story, out, timeline):
    mapped = [
        {
            "start_ms": to_output(max(c.start_ms, story.start_ms), timeline),
            "end_ms": to_output(min(c.end_ms, story.end_ms), timeline),
            "text": c.text,
        }
        for c in cues
        if c.end_ms > story.start_ms and c.start_ms < story.end_ms
    ]
    text = "\n\n".join(
        f"{i}\n{_timestamp(c['start_ms'])} --> {_timestamp(c['end_ms'])}\n{c['text']}"
        for i, c in enumerate(mapped, 1)
    )
    (out / "captions.srt").write_text(text + ("\n" if text else ""), encoding="utf-8")
    return mapped


def _tracking(keys):
    # Smoothstep interpolation with finite endpoint velocity. Bound expression length for long edits.
    keys = keys[:: max(1, math.ceil(len(keys) / 24))]
    terms = [str(keys[0].x)]
    for first, second in zip(keys, keys[1:]):
        duration = (second.time_ms - first.time_ms) / 1000
        position = f"clip((t-{first.time_ms / 1000:.3f})/{duration:.3f},0,1)"
        terms.append(
            f"({second.x - first.x:.5f})*({position})*({position})*(3-2*({position}))"
        )
    return "+".join(terms)


def _graph(info, plan, w, h, band, fps, overlays=()):
    available = h - band
    full_w, full_h, left, top = geometry(info, w, h, plan.layout, band)
    track = f"clip(iw*({_tracking(plan.focus)})-ow/2,0,iw-ow)"

    def crop_fit(target_h):
        return (
            f"crop=w='max(2,trunc(min(iw,ih*{w}/{target_h})/2)*2)':h=ih:"
            f"x='{track}':y=0,scale={w}:{target_h}:flags=bicubic,setsar=1"
        )

    filters = []
    if plan.layout == "dual_view":
        main_h = available - full_h - 4
        filters = [
            "[0:V:0]split=2[a][b]",
            f"[a]{crop_fit(main_h)},pad={w}:{main_h + 4}:0:0:color=0x121322[action]",
            f"[b]scale={w}:{full_h}:flags=bicubic,setsar=1[overview]",
            "[action][overview]vstack=inputs=2",
        ]
    elif plan.layout == "track":
        filters = [f"[0:V:0]{crop_fit(available)}"]
    else:
        filters = [
            "[0:V:0]split=2[a][b]",
            f"[a]scale=128:228:force_original_aspect_ratio=increase,crop=128:228,boxblur=8:2,eq=brightness=-0.13,scale={w}:{available},setsar=1[back]",
            f"[b]scale={full_w}:{full_h}:flags=bicubic,setsar=1[full]",
            f"[back][full]overlay={left}:{top}",
        ]
        if overlays:
            filters[0] = f"[0:V:0]split={len(overlays) + 2}[a][b]" + "".join(
                f"[inset_src{i}]" for i in range(len(overlays))
            )
            for layer, overlay in enumerate(overlays):
                filters[-1] += f"[scene{layer}]"
                filters.extend(world_edit.inset_graph(overlay, layer))
    if band:
        filters[-1] += f",pad={w}:{h}:0:0:color=0x121322"
        # A safe, reserved strip below all source pixels. SRT text is prevalidated;
        # filename and style are constants independent of source strings.
        margin = round(288 * band / h * 0.54)
        filters[-1] += (
            f",subtitles=captions.srt:force_style='FontSize=13,Outline=1,MarginL=22,MarginR=40,MarginV={margin},Alignment=2'"
        )
    filters[-1] += f",fps={fps:.5f},setsar=1,format=yuv420p[v]"
    return ";".join(filters)


def _encode(source, out, info, story, layout, w, h, band, overlays=()):
    duration = (story.end_ms - story.start_ms) / 1000
    options = ["-ss", f"{story.start_ms / 1000:.6f}", *local(source)]
    if not info.audio_codec:
        options.extend(["-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo"])
    # Match source motion up to 60 fps; clamp zero/invalid declarations.
    framerate = max(1, min(info.fps or 30, 60))
    cmd = ffmpeg(
        *options,
        "-t",
        f"{duration:.6f}",
        "-filter_complex",
        _graph(info, layout, w, h, band, framerate, overlays),
        "-map",
        "[v]",
        "-map",
        "0:a:0" if info.audio_codec else "1:a:0",
        "-af",
        "aresample=48000,alimiter=limit=0.84:level=false:latency=true,apad",
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-crf",
        "21",
        "-threads",
        "2",
        "-c:a",
        "aac",
        "-ac",
        "2",
        "-b:a",
        "128k",
        "-map_metadata",
        "-1",
        "-map_chapters",
        "-1",
        "-movflags",
        "+faststart",
        str(out / "render.next.mp4"),
    )
    execute(cmd, cwd=out, timeout=1200)


def render_job(
    source: Path,
    out: Path,
    *,
    title: str,
    job_id=None,
    source_id=None,
    capture_epoch=None,
    start_ms=None,
    end_ms=None,
    layout=None,
    protected_regions=None,
    caption_cues=None,
    caption_sidecar: Path | None = None,
    burn_captions=False,
    markers_ms=None,
    width=1080,
    slow_motion=False,
    caption_origin="operator_cues",
    capture_offset_ms=0,
    chat_signals=None,
    world_event=None,
    facecam_region=None,
):
    """Render one local intake into an isolated job directory. A passing technical result is a draft.

    Caption sidecars use a JSON list of source-relative millisecond cues.
    Protected regions use normalized source coordinates. Marker times are operator evidence.
    """
    started = time.monotonic()
    source, out = Path(source).resolve(), Path(out).resolve()
    if width not in (360, 720, 1080) or layout not in (
        None,
        "dual_view",
        "track",
        "fit",
    ):
        raise ValueError("Unsupported output preset")
    if (
        type(capture_offset_ms) != int
        or capture_offset_ms < 0
        or caption_origin not in ("operator_cues", "local_asr")
    ):
        raise ValueError("Invalid media provenance")
    if not isinstance(title, str) or not 1 <= len(title.strip()) <= 180:
        raise ValueError("A 1–180 character source title is required")
    if source.parent == out:
        raise ValueError("Use a dedicated output directory")
    out.mkdir(exist_ok=True, parents=True)
    elapsed = {}

    def clock():
        return time.monotonic_ns() // 1000000

    tick = clock()
    info = probe(source)
    elapsed["A03"] = clock() - tick
    source_hash = digest(source)
    if caption_sidecar:
        if caption_cues or Path(caption_sidecar).stat().st_size > 1_000_000:
            raise ValueError("Supply a single bounded caption source")
        caption_cues = json.loads(Path(caption_sidecar).read_text(encoding="utf-8-sig"))
    cue_items = [] if caption_cues is None else caption_cues
    if not isinstance(cue_items, list) or len(cue_items) > 8000:
        raise ValueError("Invalid caption list")
    cues = sorted((Cue.model_validate(c) for c in cue_items), key=lambda c: c.start_ms)
    if any(c.end_ms > info.duration_ms for c in cues) or any(
        a.end_ms > b.start_ms for a, b in zip(cues, cues[1:])
    ):
        raise ValueError("Caption timings overlap or exceed the recording")
    regions = [Region.model_validate(r) for r in (protected_regions or [])]
    facecam = (
        Region.model_validate(facecam_region) if facecam_region is not None else None
    )
    marker = markers_ms or []
    if (
        not isinstance(marker, list)
        or len(marker) > 1000
        or any(type(v) != int or not 0 <= v < info.duration_ms for v in marker)
    ):
        raise ValueError("Invalid source marker")
    if any(
        v is not None and (type(v) != int or not 0 <= v <= info.duration_ms)
        for v in (start_ms, end_ms)
    ):
        raise ValueError("Invalid source trim")
    marker = [
        m
        for m in marker
        if (start_ms is None or m >= start_ms) and (end_ms is None or m < end_ms)
    ]
    tick = clock()
    event = (
        world_edit.accept_event(
            world_event, source_hash, info.duration_ms, start_ms, end_ms
        )
        if world_event is not None
        else None
    )
    if event and marker and min(abs(m - event.peak_ms) for m in marker) > 500:
        event = None  # An explicit operator mark takes precedence over an unrelated indexed proposal.
    if event:
        peak = event.peak_ms
        signals = {
            "peak_ms": peak,
            "ranked_peak_ms": [peak],
            "available": sorted({e.kind for e in event.evidence}),
            "threshold_version": "world.index.v1",
            "timeline": [e.model_dump() for e in event.evidence],
        }
    else:
        peak, kind, signals = scout(
            source,
            info,
            marker,
            start_ms=start_ms or 0,
            end_ms=end_ms,
            chat_signals=chat_signals,
            cues=cues,
        )
    elapsed["A02"] = clock() - tick
    if marker and not event:
        # Markers retain their exact source time even when scout sampling is coarse.
        peak = min(marker, key=lambda t: abs(t - peak))
    tick = clock()
    story = (
        world_edit.plan_story(event, info, cues, start_ms, end_ms)
        if event
        else temporal_plan(info, peak, kind, cues, start_ms, end_ms)
    )
    elapsed["A04"] = clock() - tick
    tick = clock()
    intended = (
        "fit"
        if facecam
        else layout
        or (
            "fit"
            if event
            and (event.editorial.get("detail_emphasis_requested") or not event.region)
            else None
        )
    )
    spatial = spatial_plan(
        source, info, story, intended, regions, protected_regions is not None
    )
    elapsed["A05"] = clock() - tick
    linear, _ = make_map(story, info)
    timeline, effect = make_map(story, info, slow_motion=slow_motion)
    mapped = _captions(cues, story, out, linear)
    height = width * 16 // 9
    legible = all(
        len(c["text"]) <= 64 and max(map(len, c["text"].split()), default=0) <= 26
        for c in mapped
    )
    band = int(height * 0.28 / 2) * 2 if burn_captions and mapped and legible else 0
    if spatial.layout == "dual_view":
        overview = geometry(info, width, height, spatial.layout, band)[1]
        if (height - band - overview - 4) * info.width < width * info.height:
            spatial = spatial_plan(source, info, story, "fit", regions, True)
            spatial.conflicts.append(
                "Keep source geometry intact with the reserved caption strip"
            )
    detail = (
        world_edit.plan_inset(event, story, info, width, height, band)
        if event and spatial.layout == "fit"
        else None
    )
    camera = (
        world_edit.plan_facecam(facecam, story, info, width, height, band)
        if facecam
        else None
    )
    if facecam and camera is None:
        spatial.conflicts.append(
            "No clear inset area at this aspect ratio; the full source retains the camera."
        )
    if camera and detail:
        # Keep the creator above and the event detail beneath the unoccluded source.
        _, full_h, _, full_y = geometry(info, width, height, "fit", band)
        target_y = full_y + full_h + height // 55
        if target_y + detail["height"] <= height - band - height // 20:
            detail["y"] = target_y
        else:
            detail = None
            spatial.conflicts.append(
                "The camera and gameplay remain visible; an extra detail inset would overlap."
            )
    revisions = []
    elapsed["A06"] = 0
    from .editor_review import evaluate

    supervisor = {"status": "HUMAN_REVIEW_REQUIRED"}
    editorial_blocked = False
    outstanding = []
    for attempt in range(3):
        overlays = [o for o in (detail, camera) if o]
        _encode(source, out, info, story, spatial, width, height, band, overlays)
        candidate = out / "render.next.mp4"
        warp(candidate, timeline, info.fps)
        tick = clock()
        report = inspect_render(
            source,
            candidate,
            start_ms=story.start_ms,
            end_ms=story.end_ms,
            layout=spatial.layout,
            width=width,
            height=height,
            caption_band=band,
            timeline=timeline,
        )
        if report["passed"]:
            for overlay in overlays:
                check = world_edit.check_inset(
                    source, candidate, overlay, story, timeline, info
                )
                name = "facecam_check" if overlay is camera else "detail_check"
                report[name] = check
                if not check["passed"]:
                    if overlay is camera:
                        check["defect"]["code"] = "FACECAM_VIEW_MISMATCH"
                    report["passed"] = False
                    report["defects"].append(check["defect"])
        if report["passed"]:
            supervisor = evaluate(source, candidate, story, info, timeline, report)
        verdict = supervisor.get("verdict", {})
        if verdict.get("decision") == "repair":
            outstanding = verdict["defects"]
        elif report["passed"] and verdict.get("decision") == "no_visible_defect":
            outstanding = []
        editorial_blocked = bool(outstanding)
        elapsed["A06"] += clock() - tick
        revisions.append(
            {
                "attempt": attempt + 1,
                "layout": spatial.layout,
                "hard_qc": report,
                "supervisor": supervisor,
                "overlays": [o.get("kind", "tracked_detail") for o in overlays],
            }
        )
        repairable = bool(report["defects"]) and all(
            d["code"]
            in {
                "SOURCE_VIEW_MISMATCH",
                "UNEXPECTED_BLACK_FRAME",
                "ACTION_VIEW_MISMATCH",
                "DETAIL_VIEW_MISMATCH",
                "FACECAM_VIEW_MISMATCH",
            }
            for d in report["defects"]
        )
        if editorial_blocked:
            repairable = all(
                d["code"] in {"hud_lost", "action_cropped"} for d in outstanding
            )
        if (
            (report["passed"] and not editorial_blocked)
            or not repairable
            or (spatial.layout == "fit" and not overlays)
            or attempt == 2
        ):
            candidate.replace(out / "clip.mp4")
            break
        bad = {d["code"] for d in report["defects"]}
        if (
            bad
            and bad.issubset({"DETAIL_VIEW_MISMATCH", "FACECAM_VIEW_MISMATCH"})
            and not editorial_blocked
        ):
            if "DETAIL_VIEW_MISMATCH" in bad:
                detail = None
            if "FACECAM_VIEW_MISMATCH" in bad:
                camera = None
            spatial.conflicts.append(
                "Removed the specific inset that failed source-to-output pixel comparison."
            )
            continue
        spatial = spatial_plan(source, info, story, "fit", regions, True)
        spatial.conflicts.append("QC repair restores the full source view")
        detail = None
        camera = None
    mapped = _captions(cues, story, out, timeline)
    relative_peak = min(
        (timeline[-1]["output_end_ms"] - 100) / 1000,
        max(0, to_output(peak, timeline) / 1000),
    )
    execute(
        ffmpeg(
            "-ss",
            f"{relative_peak:.3f}",
            *local(out / "clip.mp4"),
            "-map",
            "0:V:0",
            "-frames:v",
            "1",
            "-q:v",
            "2",
            str(out / "cover.jpg"),
        )
    )
    if not (out / "cover.jpg").is_file() or not (out / "cover.jpg").stat().st_size:
        raise ValueError("Could not extract the peak cover")
    trace_id = str(job_id or uuid4())
    tick = clock()
    copy = (
        world_edit.copy_for_event(title.strip(), event)
        if event
        else copy_for(title.strip(), source_hash, story)
    )
    elapsed["A07"] = clock() - tick
    for entry in timeline:
        entry.update(
            epoch_start_ms=capture_offset_ms + entry["source_start_ms"],
            epoch_end_ms=capture_offset_ms + entry["source_end_ms"],
        )
    evidence = {
        "schema_version": "media.evidence.v1",
        "release_sha256": release_hash(),
        "job_id": trace_id,
        "source_id": str(source_id or source_hash),
        "capture_epoch": str(capture_epoch or "file:0"),
        "input_sha256": source_hash,
        "output_sha256": digest(out / "clip.mp4"),
        "source_probe": asdict(info),
        "signals": signals,
        "story": story.model_dump(),
        "spatial": spatial.model_dump(),
        "source_to_output_time_map": timeline,
        "effect_decision": effect,
        "capture_offset_ms": capture_offset_ms,
        "captions": {
            "source": caption_origin if cues else "unavailable",
            "file": "captions.srt",
            "burned": bool(band),
            "cues": mapped,
            "burn_status": "BURNED"
            if band
            else "REFLOW_REQUIRED"
            if mapped and burn_captions and not legible
            else "SIDECAR",
            "review_status": "CHECK_AGAINST_SPEECH"
            if caption_origin == "local_asr"
            else "OWNER_SUPPLIED"
            if cues
            else "NO_CAPTION_EVIDENCE",
        },
        "revisions": revisions,
        "hard_qc": report,
        "supervisor": supervisor,
        "unresolved_editorial_defects": outstanding,
        "editorial_review": "HUMAN_REVIEW_REQUIRED",
        "cover": {"file": "cover.jpg", "source_ms": story.peak_ms},
        "copy": copy,
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "elapsed_ms": round((time.monotonic() - started) * 1000),
    }
    if event:
        evidence["world_event"] = event.model_dump()
        evidence["detail_inset"] = detail
    if facecam:
        evidence["facecam_inset"] = camera
    if facecam or event:
        evidence["spatial"]["overlays"] = [o for o in (detail, camera) if o]
    attach_receipts(evidence, elapsed)
    result = {
        "video": "clip.mp4",
        "poster": "cover.jpg",
        "duration_ms": report["probe"]["duration_ms"],
        "start_ms": story.start_ms,
        "end_ms": story.end_ms,
        "hard_qc_passed": report["passed"],
        "title": title.strip(),
        "editorial_blocked": editorial_blocked,
        "evidence": evidence,
    }
    destination = out / "evidence.next.json"
    destination.write_text(
        json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False),
        encoding="utf-8",
    )
    destination.replace(out / "evidence.json")
    return result
