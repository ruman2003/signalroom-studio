"""Evidence handoff for world-detail indexing. Observation and interpretation are distinct fields."""

import hashlib
import json
import re
from typing import Literal

import numpy as np
from pydantic import Field, model_validator

from .editor_plan import Region, Span, Strict

Category = Literal[
    "world_detail",
    "novel_mechanic",
    "physics_surprise",
    "NPC_behavior",
    "police_or_tracker_mechanic",
    "in_game_recognition",
    "map_graphics_environment",
    "glitch_or_bug",
    "secret_or_unusual_interaction",
    "first_time_discovery",
    "launch_reaction",
    "stunt_or_clutch",
    "creator_emotion",
]
CATEGORIES = Category.__args__

# Verbal labels are attributed claims. A word such as "tracker" cannot prove the game implemented one.
TERMS = {
    "police_or_tracker_mechanic": (
        "tracker",
        "wanted level",
        "police",
        "tracking device",
        "पुलिस",
    ),
    "in_game_recognition": (
        "recognized me",
        "recognised me",
        "recognizes me",
        "remembers me",
        "पहचाना",
    ),
    "physics_surprise": (
        "wheel",
        "tyre",
        "tire",
        "physics",
        "bounced",
        "पहिया",
        "टायर",
    ),
    "NPC_behavior": ("npc", "pedestrian", "vendor", "shopkeeper", "दुकानदार"),
    "glitch_or_bug": ("glitch", "bug", "clipped through", "ग्लिच"),
    "secret_or_unusual_interaction": ("secret", "hidden", "interact", "छुपा"),
    "first_time_discovery": ("first time", "never seen", "just discovered", "पहली बार"),
    "launch_reaction": ("unlocked", "countdown", "launch", "finally playing", "अनलॉक"),
    "novel_mechanic": ("new mechanic", "can actually", "lets you", "नया तरीका"),
    "stunt_or_clutch": ("clutch", "landing", "stunt", "drift", "स्टंट"),
    "map_graphics_environment": (
        "map",
        "lighting",
        "reflection",
        "weather",
        "district",
        "नक्शा",
    ),
    "creator_emotion": (
        "i'm shaking",
        "i am shaking",
        "i'm stunned",
        "i'm scared",
        "i'm excited",
        "no way",
        "वाह",
        "डर गया",
    ),
    "world_detail": ("look at", "watch that", "watch the", "wait", "देखो", "रुको"),
}


def text_categories(text):
    words = re.sub(r"[^\w\s\u0900-\u097F']", " ", text.casefold())
    words = " ".join(words.split())
    return [
        key
        for key, phrases in TERMS.items()
        if any(
            re.search(r"(?<!\w)" + re.escape(phrase) + r"(?!\w)", words)
            for phrase in phrases
        )
    ]


def content_hash(obj):
    return hashlib.sha256(
        json.dumps(
            obj,
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
            allow_nan=False,
        ).encode()
    ).hexdigest()


class TrackPoint(Strict):
    source_ms: int = Field(ge=0)
    x: float = Field(ge=0, le=1)
    y: float = Field(ge=0, le=1)


class Observation(Strict):
    kind: Literal[
        "visual",
        "audio",
        "transcript",
        "ocr",
        "motion_track",
        "chat_context",
        "facecam_region",
    ]
    source_ms: int = Field(ge=0)
    ref: str = Field(pattern=r"^[a-f0-9]{64}$")
    observation: str = Field(min_length=1, max_length=400)
    values: dict = Field(default_factory=dict)


class WorldEvent(Span):
    schema_version: Literal["world.event.v1"] = "world.event.v1"
    asset_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    peak_ms: int = Field(ge=0)
    category: Category
    status: Literal["OBSERVED", "UNCERTAIN", "NOT_SHOWN"]
    summary: str = Field(min_length=1, max_length=400)
    fingerprint: str = Field(pattern=r"^[a-f0-9]{16}$")
    rank_score: float = Field(ge=0, le=1)
    region: Region | None = None
    track: list[TrackPoint] = Field(max_length=80)
    evidence: list[Observation] = Field(min_length=1, max_length=20)
    story: dict
    editorial: dict

    @model_validator(mode="after")
    def evidence_envelope(self):
        if not self.start_ms <= self.peak_ms < self.end_ms:
            raise ValueError("Indexed peak outside its source range")
        if any(not self.start_ms <= e.source_ms < self.end_ms for e in self.evidence):
            raise ValueError("Observation time outside event range")
        if any(not self.start_ms <= p.source_ms < self.end_ms for p in self.track):
            raise ValueError("Track time outside event range")
        if any(a.source_ms >= b.source_ms for a, b in zip(self.track, self.track[1:])):
            raise ValueError("Track times must increase")
        return self


def observed(kind, when, statement, values, source_hash):
    payload = {
        "asset_sha256": source_hash,
        "source_ms": when,
        "kind": kind,
        "values": values,
        "observation": statement,
    }
    return Observation(
        kind=kind,
        source_ms=when,
        ref=content_hash(payload),
        observation=statement,
        values=values,
    )


def shot_hash(pic):
    # 64-bit dHash of a measured peak view for Hamming-distance similarity lookup.
    ys = (np.arange(8) + 0.5) * pic.shape[0] / 8
    xs = (np.arange(9) + 0.5) * pic.shape[1] / 9
    sample = pic[ys.astype(int)[:, None], xs.astype(int)[None, :]]
    return np.packbits(sample[:, 1:] > sample[:, :-1]).tobytes().hex()


def psychology(category, region, source_evidence):
    kinds = {e.kind for e in source_evidence}
    bounded = region is not None and region.w * region.h < 0.23
    dialogue = "transcript" in kinds
    visible = "visual" in kinds
    return {
        "surprise": "candidate" if visible or dialogue else "unknown",
        "curiosity": "Compare the same location before and after the change."
        if bounded
        else "Preserve the lead-in to the cue.",
        "rarity": "requires monitored-corpus comparison",
        "expectation_violation": "possible" if visible else "unconfirmed",
        "viewer_comprehension": "Keep the original scene and its sequence visible.",
        "visual_proof": "localized change"
        if bounded
        else "scene change"
        if visible
        else "not shown",
        "gamer_excitement": "speaker-attributed words"
        if category in {"creator_emotion", "launch_reaction"} and dialogue
        else "unknown",
        "comic_pause": "unconfirmed",
        "suspense": "retain surrounding pause and continuous timing",
        "complete_outcome": "requires editor confirmation",
    }
