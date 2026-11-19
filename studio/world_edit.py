"""Compile indexed source facts into a human-review draft and a bounded detail inset."""

from __future__ import annotations
import math

import numpy as np

from .editor_io import frames
from .editor_plan import Story
from .editor_qc import geometry
from .editor_time import to_output
from .world_events import WorldEvent


def accept_event(data, source_hash, duration, start, end):
    event = WorldEvent.model_validate(data)
    if (
        event.asset_sha256 != source_hash
        or event.end_ms > duration
        or event.status == "NOT_SHOWN"
    ):
        raise ValueError(
            "Indexed event does not match this source or lacks event evidence"
        )
    if (start is not None and start > event.peak_ms) or (
        end is not None and end <= event.peak_ms
    ):
        raise ValueError("Chosen edit excludes the indexed event")
    return event


def plan_story(event, info, cues, start, end):
    a = event.start_ms if start is None else start
    b = event.end_ms if end is None else end
    for c in cues:
        if start is None and c.start_ms < a < c.end_ms:
            a = c.start_ms
        if end is None and c.start_ms < b < c.end_ms:
            b = c.end_ms
    if not 500 <= b - a <= 180000 or b > info.duration_ms:
        raise ValueError("Invalid indexed edit boundaries")
    beats = {
        k: int(event.story[k])
        for k in ("onset", "build_up", "peak", "resolution")
        if type(event.story.get(k)) is int and a <= event.story[k] <= b
    }
    beats.update(context_start=a, context_end=b)
    if (
        type(event.story.get("first_reaction")) is int
        and a <= event.story["first_reaction"] <= b
    ):
        beats["reaction"] = event.story["first_reaction"]
    visual = any(e.kind == "visual" for e in event.evidence)
    rationale = (
        "Use the measured onset and the following source frames to show the change in context."
        if visual
        else "Keep the supplied words and the surrounding sound in chronological order."
    )
    return Story(
        start_ms=a,
        end_ms=b,
        peak_ms=event.peak_ms,
        event_type="visual_change" if visual else "sound_change",
        rationale=rationale,
        beats=beats,
        cut_log=[
            {
                "operation": "trim",
                "before": [0, info.duration_ms],
                "after": [a, b],
                "reason": rationale,
                "evidence_refs": [e.ref for e in event.evidence],
            }
        ],
    )


def copy_for_event(title, event):
    evidence = event.evidence
    read = next((e.values.get("text") for e in evidence if e.kind == "ocr"), None)
    quote = next(
        (e.values.get("text") for e in evidence if e.kind == "transcript"), None
    )
    if read:
        hooks = [
            f"The panel changes to “{read}”",
            "Watch the display before and after the update",
            "What changed in this corner of the screen?",
        ]
    elif quote:
        hooks = [
            f"Listen for “{quote}”",
            "Hear the full line in context",
            "What does the footage show while the speaker reacts?",
        ]
    elif event.region:
        side = "left" if event.region.x + event.region.w * 0.5 < 0.5 else "right"
        hooks = [
            f"Watch the {side} side just before the change",
            "The same scene, a moment apart",
            "Can you spot the detail as it moves?"
            if event.category == "physics_surprise"
            else "What changes in the frame?",
        ]
    else:
        hooks = [
            "The moment in context",
            "Watch the source before and after the change",
        ]
    return {
        "title": title,
        "hooks": hooks,
        "caption": event.summary,
        "hashtags": [],
        "status": "DRAFT",
        "claim_evidence": [e.ref for e in evidence],
        "category_hypothesis": event.category,
        "claim_status": event.status,
        "review_notes": [
            "Verify the supplied title, screen text and dialogue against the source."
        ],
    }


def plan_inset(event, story, info, width, height, band):
    if (
        not event.editorial.get("detail_emphasis_requested")
        or not event.region
        or len(event.track) < 5
    ):
        return None
    # The complete full-frame layer always remains unobscured beneath the inset.
    _, _, _, full_top = geometry(info, width, height, "fit", band)
    iw = (width * 3 // 4) // 2 * 2
    ih = int(iw * 9 / 16) // 2 * 2
    y = max(height // 14, full_top - ih - height // 55)
    if y + ih + 4 > full_top:
        return None
    points = [p for p in event.track if story.start_ms <= p.source_ms < story.end_ms]
    if len(points) < 5:
        return None
    source_w = min(
        info.width,
        int(
            max(
                0.32,
                event.region.w * 1.65,
                event.region.h * info.height / info.width * 1.65 * iw / ih,
            )
            * info.width
        )
        // 2
        * 2,
    )
    source_h = int(source_w * ih / iw) // 2 * 2
    if source_h > info.height or source_w < 8:
        return None
    # Keypoints are measured local pixels. Clamp speed and avoid zooming outside the source.
    take = np.unique(np.linspace(0, len(points) - 1, min(12, len(points)), dtype=int))
    keys = [
        {
            "time_ms": points[i].source_ms - story.start_ms,
            "x": points[i].x,
            "y": points[i].y,
        }
        for i in take
    ]
    # A sampleable interval is required for downstream source/output comparison.
    if keys[-1]["time_ms"] - keys[0]["time_ms"] < 350:
        return None
    return {
        "start_ms": keys[0]["time_ms"],
        "end_ms": keys[-1]["time_ms"],
        "source_w": source_w,
        "source_h": source_h,
        "width": iw,
        "height": ih,
        "x": (width - iw) // 2,
        "y": y,
        "keys": keys,
        "reason": "A coherent local pixel track supports a temporary close-up with the full original scene visible.",
        "evidence_refs": [e.ref for e in event.evidence if e.kind == "motion_track"],
    }


def path_axis(keys, axis):
    terms = [str(keys[0][axis])]
    for a, b in zip(keys, keys[1:]):
        progress = f"clip((t-{a['time_ms'] / 1000:.5f})/{(b['time_ms'] - a['time_ms']) / 1000:.5f},0,1)"
        terms.append(f"({b[axis] - a[axis]:.5f})*({progress})")
    return "+".join(terms)


def plan_facecam(region, story, info, width, height, band):
    _, full_h, _, top = geometry(info, width, height, "fit", band)
    room = height - band - (top + full_h)
    source_w = 2 * int(region.w * info.width / 2)
    source_h = 2 * int(region.h * info.height / 2)
    if min(source_w, source_h) < 16:
        raise ValueError(
            "Choose a source facecam region of at least 16 pixels per side"
        )
    max_h = max(0, room - height // 15)
    scaling = min(width * 0.68 / source_w, max_h / source_h)
    w, h = 2 * int(source_w * scaling / 2), 2 * int(source_h * scaling / 2)
    if min(w, h) < 32:
        return None
    span = story.end_ms - story.start_ms
    x, y = region.x + region.w / 2, region.y + region.h / 2
    # Place the synchronized inset on the gameplay backdrop above the intact gameplay view.
    return {
        "start_ms": 0,
        "end_ms": span,
        "source_w": source_w,
        "source_h": source_h,
        "width": w,
        "height": h,
        "x": (width - w) // 2,
        "y": max(2, top - h - height // 48),
        "keys": [{"time_ms": 0, "x": x, "y": y}, {"time_ms": span, "x": x, "y": y}],
        "kind": "facecam",
        "reason": "The operator identified this source region as the creator camera.",
        "evidence_refs": ["operator_declared_facecam_coordinates"],
        "region": region.model_dump(),
    }


def inset_graph(detail, layer):
    x = f"clip(iw*({path_axis(detail['keys'], 'x')})-ow/2,0,iw-ow)"
    y = f"clip(ih*({path_axis(detail['keys'], 'y')})-oh/2,0,ih-oh)"
    cropped = (
        f"[inset_src{layer}]crop={detail['source_w']}:{detail['source_h']}:x='{x}':y='{y}',"
        f"scale={detail['width']}:{detail['height']},setsar=1,drawbox=x=0:y=0:w=iw:h=ih:color=white@0.85:t=2[inset{layer}]"
    )
    pasted = f"[scene{layer}][inset{layer}]overlay={detail['x']}:{detail['y']}:enable='between(t,{detail['start_ms'] / 1000:.5f},{detail['end_ms'] / 1000:.5f})'"
    return [cropped, pasted]


def check_inset(source, output, detail, story, timeline, info):
    # Read aligned original/edited pixels from the encoded artifact at five interior points.
    when = np.linspace(detail["start_ms"] + 70, detail["end_ms"] - 70, 5)
    keys = detail["keys"]
    measures = []
    for t in when:
        t = round(t)
        times = [k["time_ms"] for k in keys]
        cx, cy = (
            float(np.interp(t, times, [k[axis] for k in keys])) for axis in ("x", "y")
        )
        cw, ch = detail["source_w"], detail["source_h"]
        x = 2 * int(np.clip(cx * info.width - cw / 2, 0, info.width - cw) // 2)
        y = 2 * int(np.clip(cy * info.height - ch / 2, 0, info.height - ch) // 2)
        source_time = story.start_ms + t
        output_time = to_output(source_time, timeline)
        source_pic = frames(
            source,
            max(12, min(60, info.fps)),
            size=(48, 27),
            start_ms=source_time,
            duration_ms=100,
            crop_filter=f"crop={cw}:{ch}:{x}:{y}",
        )
        out_pic = frames(
            output,
            max(12, min(60, info.fps)),
            size=(48, 27),
            start_ms=output_time,
            duration_ms=100,
            crop_filter=f"crop={detail['width']}:{detail['height']}:{detail['x']}:{detail['y']}",
        )
        if not len(source_pic) or not len(out_pic):
            return {
                "passed": False,
                "samples": measures,
                "defect": {"code": "DETAIL_VIEW_MISMATCH", "output_ms": output_time},
            }
        mae = float(
            np.abs(source_pic[:2, 2:-2, 2:-2].astype(np.int16) - out_pic[0, 2:-2, 2:-2])
            .mean(axis=(1, 2))
            .min()
        )
        measures.append(
            {"source_ms": source_time, "output_ms": output_time, "mae": round(mae, 3)}
        )
    worst = max(measures, key=lambda m: m["mae"])
    return {
        "passed": worst["mae"] <= 19,
        "samples": measures,
        "defect": {"code": "DETAIL_VIEW_MISMATCH", "output_ms": worst["output_ms"]}
        if worst["mae"] > 19
        else None,
    }
