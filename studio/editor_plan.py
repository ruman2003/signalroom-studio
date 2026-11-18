"""Two distinct deterministic editors: temporal evidence and a constrained spatial handoff."""

from typing import Literal

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .editor_io import Probe, frames, pcm


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class Span(Strict):
    start_ms: int = Field(ge=0)
    end_ms: int = Field(gt=0)

    @model_validator(mode="after")
    def ordered(self):
        if self.end_ms <= self.start_ms:
            raise ValueError("Empty or reversed time range")
        return self


class Cue(Span):
    text: str = Field(min_length=1, max_length=180)

    @model_validator(mode="after")
    def safe_text(self):
        if (
            any(ord(c) < 32 for c in self.text)
            or any(c in self.text for c in "{}\\<>")
            or not self.text.strip()
        ):
            raise ValueError("Use plain visible text for captions")
        return self


class Region(Strict):
    x: float = Field(ge=0, le=1)
    y: float = Field(ge=0, le=1)
    w: float = Field(gt=0, le=1)
    h: float = Field(gt=0, le=1)

    @model_validator(mode="after")
    def within_frame(self):
        if self.x + self.w > 1.000001 or self.y + self.h > 1.000001:
            raise ValueError("Protected region exceeds frame")
        return self


class Focus(Strict):
    time_ms: int = Field(ge=0)
    x: float = Field(ge=0, le=1)


class Story(Span):
    peak_ms: int = Field(ge=0)
    rationale: str
    beats: dict[str, int]
    event_type: Literal["source_marker", "visual_change", "sound_change"]
    cut_log: list[dict]


class Layout(Strict):
    layout: Literal["fit", "dual_view", "track"]
    focus: list[Focus]
    protected: list[Region]
    explanation: str
    conflicts: list[str]


def scout(path, info: Probe, markers: list[int], *, start_ms=0, end_ms=None, chat_signals=None, cues=()):
    # Bound long-file memory. For a long VOD use a coarse pass, then inspect the chosen window densely.
    rate = min(4.0, 2400_000 / info.duration_ms)
    pics = frames(path, rate)
    if len(pics) < 2:
        raise ValueError("Insufficient decoded frames")
    motion = np.zeros(len(pics))
    for i in range(1, len(pics)):
        delta = np.abs(pics[i].astype(np.int16) - pics[i - 1])
        motion[i] = np.mean(delta) / 32 + np.mean(delta > 16) * 0.55
    audio = np.zeros(len(pics))
    if info.audio_codec:
        sample_rate = 1000
        sound = pcm(path, rate=sample_rate)
        for i in range(len(audio)):
            block = sound[round(i * sample_rate / rate) : round((i + 1) * sample_rate / rate)]
            if block.size:
                audio[i] = np.sqrt(np.mean(np.square(block / 32768.0)))
    floor = float(np.median(audio))
    changes = np.maximum(0, audio - np.r_[audio[0], audio[:-1]])
    transient = np.minimum(1, changes / max(0.035, floor * 0.65))
    scores = np.maximum(motion, transient)
    # A burst opens a context window. Locate its strongest audiovisual beat inside it.
    # The recorder's receive-time anchor can vary with broadcaster and network delay.
    buckets = np.arange(len(scores)) * 1000 / rate
    chat_used = []
    for burst in chat_signals or []:
        nearby = np.flatnonzero((np.abs(buckets - burst["source_ms"]) <= 3500) & (motion >= 0.035))
        if len(nearby):
            point = nearby[np.argmax(scores[nearby])]
            scores[point] += min(0.45, burst["velocity_ratio"] * 0.045)
            chat_used.append(burst)
    semantic = []
    for cue in cues:
        words = set(cue.text.lower().strip("!?.,").split())
        if words.intersection({"clutch", "checkpoint", "behind", "wait", "bachao", "ruko", "बचाओ", "रुको"}):
            point = min(len(scores) - 1, round(cue.start_ms / 1000 * rate))
            scores[point] = max(scores[point], 0.18 + min(0.4, transient[point]))
            semantic.append(cue.start_ms)
    if markers:
        scores[[min(len(scores) - 1, int(t / 1000 * rate)) for t in markers]] = 2.0
    end_ms = info.duration_ms if end_ms is None else end_ms
    eligible = (np.arange(len(scores)) * 1000 / rate >= start_ms) & (
        np.arange(len(scores)) * 1000 / rate < end_ms
    )
    if not eligible.any():
        raise ValueError("Selected range contains no samples")
    peak = int(np.argmax(np.where(eligible, scores, -1)))
    if not markers and not semantic and (scores[peak] < 0.085 or np.max(motion[eligible]) < 0.025):
        raise ValueError("NO_EVENT: static or low-evidence footage")
    # Burst of noise during a menu only produces a candidate for review when accompanied by context.
    near = motion[max(0, peak - round(3 * rate)) : peak + round(3 * rate) + 1]
    if not markers and not semantic and transient[peak] > motion[peak] and near.max() < 0.035:
        peak = int(np.argmax(np.where(eligible, motion, -1)))
        if motion[peak] < 0.085:
            raise ValueError("NO_EVENT: sound transient over static imagery")
    peak_ms = min(info.duration_ms - 1, round(peak * 1000 / rate))
    step = max(1, len(scores) // 160)
    signals = [
        {
            "source_ms": round(i * 1000 / rate),
            "motion": round(float(motion[i]), 4),
            "sound_transient": round(float(transient[i]), 4),
        }
        for i in sorted(set(range(0, len(scores), step)) | {peak})
    ]
    # Non-overlapping candidates for long uploads. Require observable activity at the candidate.
    candidates = [peak_ms]
    for idx in np.argsort(scores)[::-1]:
        when = round(int(idx) * 1000 / rate)
        if len(candidates) >= 6 or scores[idx] < max(0.12, scores[peak] * 0.45):
            break
        if eligible[idx] and motion[idx] >= 0.035 and all(abs(when - t) >= 22000 for t in candidates):
            candidates.append(when)
    kind = (
        "source_marker"
        if markers
        else ("visual_change" if motion[peak] >= transient[peak] else "sound_change")
    )
    return (
        peak_ms,
        kind,
        {
            "sample_fps": rate,
            "timeline": signals,
            "peak_ms": peak_ms,
            "chat_context": chat_used,
            "semantic_cues_ms": semantic,
            "ranked_peak_ms": candidates,
            "available": ["visual_motion"]
            + (["chat_burst"] if chat_used else [])
            + (["semantic_speech"] if semantic else [])
            + (["sound_transient"] if info.audio_codec else [])
            + (["operator_marker"] if markers else []),
            "unavailable": ([] if chat_signals else ["chat"]) + ["ocr", "face_expression"],
            "threshold_version": "motion-audio-chat.v2",
        },
    )


def temporal_plan(info, peak, kind, cues, start, end):
    a = max(0, peak - 6500) if start is None else start
    b = min(info.duration_ms, peak + 4500) if end is None else end
    if start is None or end is None:
        for cue in cues:
            if start is None and cue.start_ms < a < cue.end_ms:
                a = cue.start_ms
            if end is None and cue.start_ms < b < cue.end_ms:
                b = cue.end_ms
    span = Span(start_ms=a, end_ms=b)
    if b > info.duration_ms or b - a < 500 or b - a > 180000:
        raise ValueError("Choose a source range of 0.5 to 180 seconds within the input")
    if not a <= peak < b:
        raise ValueError("Selected range excludes the detected moment")
    beats = {
        "context_start": a,
        "onset": round(a + (peak - a) * 0.38),
        "build_up": round(a + (peak - a) * 0.72),
        "peak": peak,
        "resolution": round(peak + (b - peak) * 0.45),
        "reaction": round(peak + (b - peak) * 0.83),
        "context_end": b,
    }
    return Story(
        **span.model_dump(),
        peak_ms=peak,
        beats=beats,
        event_type=kind,
        rationale="Continuous chronological context around the strongest observed change. Candidate beat labels require editorial review.",
        cut_log=[
            {
                "operation": "trim",
                "before": [0, info.duration_ms],
                "after": [a, b],
                "reason": "Preserve both approach and aftermath; no internal silence cuts",
            }
        ],
    )


def spatial_plan(path, info, story, requested, protected, declared):
    pics = frames(path, 2, start_ms=story.start_ms, duration_ms=story.end_ms - story.start_ms)
    focus = [Focus(time_ms=0, x=0.5)]
    for i in range(1, len(pics)):
        delta = np.abs(pics[i].astype(np.int16) - pics[i - 1])
        # Only high-contrast movement votes, ignore noisy edges and editor overlays.
        vote = np.maximum(delta[6:-6, 5:-5] - 12, 0).sum(axis=0)
        last = focus[-1]
        target = (
            0.5
            if vote.sum() < 64
            else float((np.dot(vote, np.arange(len(vote))) / vote.sum() + 5.5) / pics.shape[2])
        )
        if i * 500 - last.time_ms >= 1000:
            # Bound slew; smoothstep interpolation also has zero endpoint velocity.
            x = float(np.clip(target, last.x - 0.08, last.x + 0.08))
            focus.append(Focus(time_ms=i * 500, x=round(x, 4)))
    chosen = requested or ("dual_view" if info.width / info.height > 1.12 else "fit")
    conflicts = []
    if chosen == "track":
        # Track mode is full height. Fit vertically wide inputs or explicit HUD outside any crop.
        fraction = min(1, (9 / 16) / (info.width / info.height))
        if (
            info.width / info.height < 9 / 16
            or not declared
            or any(
                r.x < np.clip(k.x - fraction / 2, 0, 1 - fraction) - 1e-8
                or r.x + r.w > np.clip(k.x - fraction / 2, 0, 1 - fraction) + fraction + 1e-8
                for r in protected
                for k in focus
            )
        ):
            chosen = "fit"
            conflicts.append(
                "Protected content outside tracked crop or incomplete operator region declaration"
            )
    if chosen == "dual_view" and info.width / info.height < 1.12:
        chosen = "fit"
        conflicts.append("Narrow source fits more legibly in one complete frame")
    explanation = {
        "fit": "Keep the complete source framed against a softened backdrop.",
        "dual_view": "Use motion-weighted tracking above a synchronized full-width view of the gameplay and HUD.",
        "track": "Track the motion centroid within declared protection constraints.",
    }[chosen]
    return Layout(
        layout=chosen, focus=focus, protected=protected, explanation=explanation, conflicts=conflicts
    )
