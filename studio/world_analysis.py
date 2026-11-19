"""Index one bounded window of a registered asset. All timestamps are local source milliseconds."""

from __future__ import annotations

import functools
import hashlib
from pathlib import Path

import numpy as np

from .editor_io import digest, frames, pcm, probe
from .world_events import (
    CATEGORIES,
    WorldEvent,
    observed,
    psychology,
    shot_hash,
    text_categories,
)
from .world_sensors import (
    audio_windows,
    coarse_metrics,
    flow_and_face,
    ocr,
    track_local_change,
)


@functools.lru_cache(maxsize=64)
def _identity(path, size, mtime_ns):
    return digest(path), probe(path)


def _value(c, key):
    return c.get(key) if isinstance(c, dict) else getattr(c, key, None)


def _frame_ref(pic):
    return hashlib.sha256(pic.tobytes()).hexdigest()


def _proposals(activity, broad, times, rate):
    # Robust novelty against the local baseline. Retain tiny spatial changes via strongest cells.
    top = np.sort(activity.reshape(len(activity), -1), axis=1)[:, -6:].mean(axis=1)
    score = top / 90 + activity.mean(axis=(1, 2)) / 32
    floor = float(np.median(score))
    mad = float(np.median(np.abs(score - floor)))
    threshold = max(0.26, floor + 2.6 * max(mad, 0.04))
    order = np.argsort(-score, kind="stable")
    proposals = []
    for i in order:
        if score[i] < threshold:
            break
        if i == 0 or broad[i] > 0.67:
            continue
        when = int(times[i])
        if all(abs(when - p["peak_ms"]) >= 2600 for p in proposals):
            proposals.append(
                {
                    "peak_ms": when,
                    "basis": "visual",
                    "salience": round(float(min(score[i], 3)), 4),
                }
            )
        if len(proposals) >= 3:
            break
    return proposals, score


def _speech_proposals(cues, start, end, windows):
    found = []
    for c in cues:
        a, b, text = (_value(c, k) for k in ("start_ms", "end_ms", "text"))
        if (
            type(a) != int
            or type(b) != int
            or not isinstance(text, str)
            or not start <= a < end
            or b <= a
        ):
            continue
        cats = text_categories(text)
        if cats and any(
            w["rms"] > 0.005 and a - 200 <= w["source_ms"] < min(b, end) + 200
            for w in windows
        ):
            found.append(
                {
                    "peak_ms": a,
                    "basis": "speech",
                    "category": cats[0],
                    "quote": text[:160],
                    "cue_end": min(b, end),
                    "salience": 1.1,
                    "categories": cats,
                }
            )
    return found


def _context_proposals(audio, chat, start, end):
    candidates = []
    for i, window in enumerate(audio):
        history = audio[max(0, i - 20) : i]
        if len(history) < 4:
            continue
        base = float(np.median([w["rms"] for w in history]))
        prior = [w["periodic_hz"] for w in history if w["periodic_hz"]]
        jump = (
            abs(np.log2(window["periodic_hz"] / np.median(prior)))
            if window["periodic_hz"] and len(prior) >= 3
            else 0
        )
        novelty = (window["rms"] - base) / max(0.018, base * 0.7)
        if novelty > 1.0 or (jump > 0.6 and window["rms"] > 0.018):
            candidates.append(
                {
                    "peak_ms": window["source_ms"],
                    "basis": "sound_context" if novelty > 1 else "periodicity_change",
                    "salience": round(float(min(3, max(novelty, jump))), 3),
                }
            )
    for item in chat:
        when, velocity = _value(item, "source_ms"), _value(item, "velocity_ratio")
        if (
            type(when) == int
            and start <= when < end
            and type(velocity) in (int, float)
            and 3 <= velocity <= 10000
        ):
            candidates.append(
                {
                    "peak_ms": when,
                    "basis": "chat_context",
                    "salience": round(min(2.5, velocity * 0.18), 3),
                }
            )
    return sorted(candidates, key=lambda p: -p["salience"])


def _timeline(start, end, peak, active, cues, basis):
    stamps = sorted(set(t for t in active if start <= t < end))
    onset = stamps[0] if stamps else peak
    payoff = stamps[-1] if stamps else peak
    reaction = next(
        (
            t
            for t, text in cues
            if peak <= t <= min(end - 1, payoff + 3500)
            and set(text_categories(text)) & {"creator_emotion", "launch_reaction"}
        ),
        None,
    )
    lead = 2400 if basis == "speech" else 3200
    trail = 2100 if basis == "speech" else 2850
    a = max(start, min(peak, onset) - lead)
    b = min(end, max(peak, payoff, reaction or peak) + trail)
    # Keep a boundary-crossing sentence complete where possible. Source window availability is explicit.
    return (
        a,
        b,
        {
            "context_start": a,
            "onset": min(peak, onset),
            "build_up": round((min(peak, onset) + peak) / 2),
            "peak": peak,
            "first_reaction": reaction,
            "resolution": max(peak, payoff),
            "context_end": b,
            "uncertainty_ms": {
                "onset": [max(start, onset - 200), min(end, onset + 200)],
                "resolution": [max(start, payoff - 350), min(end, payoff + 350)],
            },
            "bounded_by_index_window": a == start or b == end,
            "outcome_status": "requires human interpretation",
        },
    )


def _join_returning_panels(events, pictures, times):
    """A HUD appearing and disappearing is one state transition with a visible outcome."""
    ordered = sorted(events, key=lambda e: e.peak_ms)
    kept = []
    for current in ordered:
        previous = kept[-1] if kept else None
        if (
            not previous
            or not previous.region
            or not current.region
            or previous.category not in {"world_detail", "map_graphics_environment"}
            or current.category not in {"world_detail", "map_graphics_environment"}
            or current.peak_ms - previous.peak_ms > 8000
            or current.start_ms > previous.end_ms
        ):
            kept.append(current)
            continue
        prev, cur = previous.region, current.region
        if (
            max(
                abs(prev.x - cur.x),
                abs(prev.y - cur.y),
                abs(prev.w - cur.w),
                abs(prev.h - cur.h),
            )
            > 0.075
        ):
            kept.append(current)
            continue

        def view(stamp):
            pic = pictures[np.argmin(np.abs(times - stamp))]
            h, w = pic.shape
            return pic[
                int(prev.y * h) : max(int(prev.y * h) + 1, int((prev.y + prev.h) * h)),
                int(prev.x * w) : max(int(prev.x * w) + 1, int((prev.x + prev.w) * w)),
            ].astype(np.int16)

        before = view(previous.peak_ms - 375)
        during = view(previous.peak_ms + 375)
        after = view(current.peak_ms + 375)
        if np.abs(before - after).mean() > 6 or np.abs(before - during).mean() < 9:
            kept.append(current)
            continue
        previous.end_ms = max(previous.end_ms, current.end_ms)
        previous.story["resolution"] = current.peak_ms
        previous.story["context_end"] = previous.end_ms
        previous.story["uncertainty_ms"]["resolution"] = [
            max(previous.start_ms, current.peak_ms - 175),
            min(previous.end_ms, current.peak_ms + 175),
        ]
        previous.story["outcome_status"] = (
            "The localized panel returned to its earlier appearance."
        )
        previous.evidence.append(
            observed(
                "visual",
                min(previous.end_ms - 1, current.peak_ms + 375),
                "The panel region returned to its earlier pixels",
                {
                    "before_sha256": _frame_ref(before),
                    "after_sha256": _frame_ref(after),
                    "return_mae": round(float(np.abs(before - after).mean()), 3),
                },
                previous.asset_sha256,
            )
        )
    return kept


def _build_visual(path, asset_hash, start, end, p, small, times, audio, cues):
    rough = p["peak_ms"]
    a, b = max(start, rough - 2650), min(end, rough + 1750)
    native_fps = _identity(path, path.stat().st_size, path.stat().st_mtime_ns)[1].fps
    if 0 < native_fps < 4:
        # Native sparse media has no high-rate burst. Require stable states on both
        # sides of the transition and limit the claim to the measured region.
        ix = int(np.argmin(np.abs(times - rough)))
        metric = {
            "rough_ms": rough,
            "peak_ms": rough,
            "start_ms": start,
            "end_ms": end,
            "fps": native_fps,
            "sample_count": len(small),
            "trigger": p["basis"],
            "decision": "insufficient_native_samples",
        }
        if ix < 2 or ix + 1 >= len(small):
            return None, metric
        pics = small[ix - 2 : ix + 2].astype(np.int16)
        delta = np.abs(pics[2] - pics[1])
        ys, xs = np.where(delta > 22)
        if len(ys) < 12 or len(ys) > delta.size * 0.55:
            return None, metric
        if np.abs(pics[0] - pics[1]).mean() > 5 or np.abs(pics[2] - pics[3]).mean() > 5:
            return None, metric
        from .editor_plan import Region

        h, w = delta.shape
        reg = Region(
            x=float(xs.min() / w),
            y=float(ys.min() / h),
            w=float((xs.max() - xs.min() + 1) / w),
            h=float((ys.max() - ys.min() + 1) / h),
        )
        if reg.w * reg.h > 0.73:
            return None, metric
        peak = int(times[ix])
        window = [int(times[ix - 2]), int(times[ix + 1])]
        lo, hi, story = _timeline(start, end, peak, window, cues, "visual")
        refs = [
            observed(
                "visual",
                int(times[j]),
                label,
                {
                    "gray_sha256": _frame_ref(small[j]),
                    "size": [128, 72],
                    "native_fps": native_fps,
                },
                asset_hash,
            )
            for j, label in [
                (ix - 1, "Stable source before the change"),
                (ix, "Changed pixels in the same region"),
                (ix + 1, "The changed state persists into the next native frame"),
            ]
        ]
        metric["decision"] = "stable_native_frame_change"
        return WorldEvent(
            asset_sha256=asset_hash,
            start_ms=lo,
            end_ms=hi,
            peak_ms=peak,
            category="world_detail",
            status="OBSERVED",
            summary="A screen region changes and remains in its new state across consecutive native frames.",
            fingerprint=shot_hash(small[ix]),
            rank_score=0.56,
            region=reg,
            track=[],
            evidence=refs,
            story=story,
            editorial={
                **psychology("world_detail", reg, refs),
                "detail_emphasis_requested": False,
            },
        ), metric
    rate = min(30.0, max(1.0, native_fps))
    burst = frames(path, rate, size=(192, 108), start_ms=a, duration_ms=b - a)
    if len(burst) < 3:
        return None, None
    stamps = np.round(a + np.arange(len(burst)) * 1000 / rate).astype(int)
    # Dense local change is the strongest small-patch departure from the pre-event view.
    dd = (
        np.abs(np.diff(burst.astype(np.int16), axis=0))
        .reshape(len(burst) - 1, 27, 4, 48, 4)
        .mean(axis=(2, 4))
    )
    scales = np.sort(dd.reshape(len(dd), -1), axis=1)[:, -8:].mean(axis=1)
    near = np.flatnonzero(np.abs(stamps[1:] - rough) <= 380)
    peak_index = (
        1 + int(near[np.argmax(scales[near])])
        if len(near)
        else int(np.argmax(scales)) + 1
    )
    peak = int(stamps[peak_index])
    records, region, trail = track_local_change(burst, stamps, peak)
    flow = flow_and_face(burst, region)
    metric = {
        "rough_ms": rough,
        "peak_ms": peak,
        "start_ms": a,
        "end_ms": b,
        "fps": rate,
        "sample_count": len(burst),
        "peak_patch_mae": round(float(scales[peak_index - 1]), 2),
        "track": trail,
        "motion": flow,
    }
    # Skip a flash or cut with no stable scene reference or coherent localized detail.
    if not region or not trail["coherent"] or trail["duration_ms"] < 220:
        metric["decision"] = "unresolved_burst"
        # Preserve real multi-frame motion for recall when no small object can be tracked.
        # Broad scene flashes/cuts cannot independently establish world mechanics.
        motion_fraction = (dd > 18).mean(axis=(1, 2))
        changing = np.flatnonzero((motion_fraction > 0.035) & (motion_fraction < 0.58))
        if len(changing) >= 5 and float(scales[peak_index - 1]) >= 24:
            before = max(0, peak_index - round(rate * 0.35))
            after = min(len(burst) - 1, peak_index + round(rate * 0.35))
            obs = [
                observed(
                    "visual",
                    int(stamps[i]),
                    label,
                    {"gray_sha256": _frame_ref(burst[i]), "size": [192, 108]},
                    asset_hash,
                )
                for i, label in [
                    (before, "Context before visible activity"),
                    (peak_index, "Peak spatial change"),
                    (after, "Visible activity following the peak"),
                ]
            ]
            active = stamps[1:][changing]
            lo, hi, story = _timeline(
                start, end, peak, [int(t) for t in active], cues, "visual"
            )
            metric["decision"] = "motion_without_object_identification"
            return WorldEvent(
                asset_sha256=asset_hash,
                start_ms=lo,
                end_ms=hi,
                peak_ms=peak,
                category="world_detail",
                status="UNCERTAIN",
                summary="The scene shows movement across several frames. The underlying event remains unidentified.",
                fingerprint=shot_hash(burst[peak_index]),
                rank_score=0.47,
                track=[],
                evidence=obs,
                story=story,
                editorial={
                    **psychology("world_detail", None, obs),
                    "detail_emphasis_requested": False,
                },
            ), metric
        return None, metric
    from .editor_plan import Region

    reversal = False
    if len(records) >= 8 and trail["displacement_norm"] > 0.10:
        positions = np.array([[r["x"], r["y"]] for r in records])
        axis = int(np.argmax(np.ptp(positions, axis=0)))
        path_axis = positions[:, axis]
        high, low = int(np.argmax(path_axis)), int(np.argmin(path_axis))
        extremes = [
            (
                min(path_axis[high] - path_axis[0], path_axis[high] - path_axis[-1]),
                high,
            ),
            (min(path_axis[0] - path_axis[low], path_axis[-1] - path_axis[low]), low),
        ]
        excursion, turn = max(extremes)
        if excursion > 0.065 and 2 <= turn < len(records) - 2:
            reversal = True
            r = records[turn]
            peak = r["source_ms"]
            peak_index = int(np.argmin(np.abs(stamps - peak)))
            region = {
                "x": max(0.0, min(1.0 - r["w"], r["x"] - r["w"] / 2)),
                "w": r["w"],
                "y": max(0.0, min(1.0 - r["h"], r["y"] - r["h"] / 2)),
                "h": r["h"],
            }
            metric["peak_ms"] = peak
    region_model = Region.model_validate(region)
    before = max(0, peak_index - max(1, round(rate * 0.35)))
    after = min(len(burst) - 1, peak_index + max(1, round(rate * 0.35)))
    evidence = [
        observed(
            "visual",
            int(stamps[i]),
            label,
            {"gray_sha256": _frame_ref(burst[i]), "size": [192, 108]},
            asset_hash,
        )
        for i, label in [
            (before, "Before the localized change"),
            (peak_index, "Peak localized pixel change"),
            (after, "Same scene following the change"),
        ]
    ]
    evidence.append(
        observed(
            "motion_track",
            peak,
            "Connected pixel-change region across consecutive dense frames",
            {
                "method": "foreground connected components",
                "region": region,
                **trail,
                **flow,
            },
            asset_hash,
        )
    )
    position = "upper" if region["y"] + region["h"] * 0.5 < 0.5 else "lower"
    position += " left" if region["x"] + region["w"] * 0.5 < 0.5 else " right"
    summary = f"A localized detail changes in the {position} of the source."
    category, status = "world_detail", "OBSERVED"
    ocr_out = None
    motion = trail["displacement_norm"]
    edge = region["y"] < 0.22 or region["x"] < 0.16 or region["x"] + region["w"] > 0.84
    # Only compare positive OCR reads from a changed region's before/after scene.
    if edge and motion < 0.16:
        read_at = int(stamps[after])
        previous = ocr(path, int(stamps[before]))
        current = ocr(path, read_at)
        old = {x["text"].casefold() for x in previous["lines"]}
        added = [x for x in current["lines"] if x["text"].casefold() not in old]
        ocr_out = {
            "before_state": previous["state"],
            "after_state": current["state"],
            "added": added,
        }
        if previous["state"] == current["state"] == "measured" and added:
            sample = " ".join(x["text"] for x in added)[:105]
            evidence.append(
                observed(
                    "ocr",
                    read_at,
                    "Locally recognized screen text appears after the change",
                    {
                        "text": sample,
                        "before_frame": previous["frame_sha256"],
                        "after_frame": current["frame_sha256"],
                        "engine": current["engine"],
                    },
                    asset_hash,
                )
            )
            summary = f"The on-screen panel changes; the local OCR reads “{sample}”."
            if any(
                word in sample.lower()
                for word in ("map", "district", "region", "zone", "नक्शा")
            ):
                category = "map_graphics_environment"
    # Reversal is visible as a direction change. The mechanic causing it remains uncertain.
    if reversal:
        category, status = "physics_surprise", "UNCERTAIN"
        summary = f"A tracked visual detail changes direction near the {position}. The physical cause needs review."
    if flow.get("facecam_change_mae", 0) > 10:
        evidence.append(
            observed(
                "facecam_region",
                peak,
                "Movement inside a face-like corner region",
                {
                    "change_mae": flow["facecam_change_mae"],
                    "box_at_192x108": flow["facecam_box"],
                },
                asset_hash,
            )
        )
    active = [r["source_ms"] for r in records]
    lo, hi, story = _timeline(start, end, peak, active, cues, "visual")
    ref = shot_hash(burst[peak_index])
    track = [
        {k: p[k] for k in ("source_ms", "x", "y")}
        for p in records
        if lo <= p["source_ms"] < hi
    ]
    editorial = psychology(category, region_model, evidence)
    editorial["detail_emphasis_requested"] = bool(
        trail["coherent"]
        and region["w"] * region["h"] <= 0.17
        and trail["duration_ms"] >= 350
        and not flow.get("facecam_change_mae")
    )
    metric.update(ocr=ocr_out, decision="candidate")
    if len(track) > 80:
        track = [track[i] for i in np.linspace(0, len(track) - 1, 80, dtype=int)]
    return WorldEvent(
        asset_sha256=asset_hash,
        start_ms=lo,
        end_ms=hi,
        peak_ms=peak,
        category=category,
        status=status,
        summary=summary,
        fingerprint=ref,
        rank_score=round(min(0.96, 0.48 + p["salience"] * 0.12 + min(motion, 0.2)), 3),
        region=region_model,
        track=track,
        evidence=evidence,
        story=story,
        editorial=editorial,
    ), metric


def index_features(
    path: Path, start_ms: int, end_ms: int, *, cues: list, chat: list
) -> dict:
    """Extract observations and evidence in a bounded 0.5–60 second window; no external inference."""
    path = Path(path).resolve()
    stat = path.stat()
    asset_hash, info = _identity(path, stat.st_size, stat.st_mtime_ns)
    if (
        type(start_ms) != int
        or type(end_ms) != int
        or not 0 <= start_ms < end_ms <= info.duration_ms
        or end_ms - start_ms > 60000
    ):
        raise ValueError("Index a valid source range of at most sixty seconds")
    rate = min(8.0, max(1.0, info.fps))
    small = frames(
        path, rate, size=(128, 72), start_ms=start_ms, duration_ms=end_ms - start_ms
    )
    times = np.round(start_ms + np.arange(len(small)) * 1000 / rate).astype(int)
    features = {
        "schema_version": "world.features.v1",
        "asset_sha256": asset_hash,
        "start_ms": start_ms,
        "end_ms": end_ms,
        "sample_fps": rate,
        "sample_count": len(small),
        "bursts": [],
        "windows": [],
        "chat_context": [],
    }
    if not len(small):
        return {
            "schema_version": "world.index.v1",
            "features": features,
            "candidates": [],
        }
    signal = (
        pcm(path, start_ms=start_ms, duration_ms=end_ms - start_ms, rate=4000)
        if info.audio_codec
        else np.empty(0, np.int16)
    )
    sound = audio_windows(signal, start_ms)
    activity, broad = coarse_metrics(small)
    visual, scores = _proposals(activity, broad, times, rate)
    utterances = [
        (_value(c, "start_ms"), _value(c, "text"))
        for c in cues
        if type(_value(c, "start_ms")) == int
        and isinstance(_value(c, "text"), str)
        and start_ms <= _value(c, "start_ms") < end_ms
    ]
    for second in range(start_ms, end_ms, 1000):
        mask = (times >= second) & (times < second + 1000)
        aud = [w for w in sound if second <= w["source_ms"] < second + 1000]
        pitch = [w["periodic_hz"] for w in aud if w["periodic_hz"] is not None]
        features["windows"].append(
            {
                "source_ms": second,
                "motion_salience": round(float(scores[mask].max(initial=0)), 4),
                "scene_cut_count": int(np.sum(broad[mask] > 0.67)),
                "rms_max": max((w["rms"] for w in aud), default=None),
                "periodic_hz_range": [min(pitch), max(pitch)] if pitch else None,
                "transcript_words": sum(
                    len(txt.split())
                    for t, txt in utterances
                    if second <= t < second + 1000
                ),
            }
        )
    events = []
    proposals = visual.copy()
    for trigger in _context_proposals(sound, chat, start_ms, end_ms):
        if len(proposals) >= 5:
            break
        if all(abs(trigger["peak_ms"] - p["peak_ms"]) >= 1200 for p in proposals):
            proposals.append(trigger)
    for proposal in proposals:
        event, metric = _build_visual(
            path,
            asset_hash,
            start_ms,
            end_ms,
            proposal,
            small,
            times,
            sound,
            utterances,
        )
        if metric:
            metric["trigger"] = proposal["basis"]
            features["bursts"].append(metric)
        if event:
            if proposal["basis"] in {"sound_context", "periodicity_change"}:
                window = min(sound, key=lambda w: abs(w["source_ms"] - event.peak_ms))
                if event.start_ms <= window["source_ms"] < event.end_ms:
                    event.evidence.append(
                        observed(
                            "audio",
                            window["source_ms"],
                            "Measured source sound near a confirmed visual candidate",
                            window,
                            asset_hash,
                        )
                    )
            events.append(event)
    events = _join_returning_panels(events, small, times)
    # Raw chat text is never used. Chat contributes context only after audiovisual evidence exists.
    for bucket in chat:
        stamp = _value(bucket, "source_ms")
        value = _value(bucket, "velocity_ratio")
        if (
            type(stamp) == int
            and start_ms <= stamp < end_ms
            and type(value) in (int, float)
            and 1 <= value <= 10000
        ):
            features["chat_context"].append(
                {"source_ms": stamp, "velocity_ratio": round(value, 2)}
            )
    for speech in _speech_proposals(cues, start_ms, end_ms, sound)[:6]:
        peak = speech["peak_ms"]
        if any(
            e.category == speech["category"] and abs(e.peak_ms - peak) < 1800
            for e in events
        ):
            continue
        ix = min(len(small) - 1, max(0, round((peak - start_ms) * rate / 1000)))
        sample = sound[min(len(sound) - 1, max(0, round((peak - start_ms) / 100)))]
        quoted = observed(
            "transcript",
            peak,
            "A source-aligned transcript contains this attributed phrase",
            {
                "text": speech["quote"],
                "interpretations": speech["categories"],
                "verification": "human_required",
            },
            asset_hash,
        )
        obs = [
            quoted,
            observed(
                "audio",
                sample["source_ms"],
                "Source audio energy measured near the supplied words",
                sample,
                asset_hash,
            ),
        ]
        lo, hi, story = _timeline(
            start_ms, end_ms, peak, [peak, speech["cue_end"] - 1], utterances, "speech"
        )
        category = speech["category"]
        events.append(
            WorldEvent(
                asset_sha256=asset_hash,
                start_ms=lo,
                end_ms=hi,
                peak_ms=peak,
                category=category,
                status="UNCERTAIN",
                summary=f"The supplied transcript reads “{speech['quote']}”.",
                fingerprint=shot_hash(small[ix]),
                rank_score=0.62,
                track=[],
                evidence=obs,
                story=story,
                editorial={
                    **psychology(category, None, obs),
                    "detail_emphasis_requested": False,
                },
            )
        )
    for event in events:
        nearest = min(
            features["chat_context"],
            key=lambda q: abs(q["source_ms"] - event.peak_ms),
            default=None,
        )
        if (
            nearest
            and abs(nearest["source_ms"] - event.peak_ms) <= 2500
            and event.start_ms <= nearest["source_ms"] < event.end_ms
        ):
            event.evidence.append(
                observed(
                    "chat_context",
                    nearest["source_ms"],
                    "Authorized aggregate chat acceleration",
                    nearest,
                    asset_hash,
                )
            )
    events.sort(key=lambda e: (-e.rank_score, e.peak_ms))
    features["ontology"] = {
        cat: next((e.status for e in events if e.category == cat), "NOT_SHOWN")
        for cat in CATEGORIES
    }
    features["scoring"] = "uncalibrated local salience"
    return {
        "schema_version": "world.index.v1",
        "features": features,
        "candidates": [e.model_dump() for e in events],
    }
