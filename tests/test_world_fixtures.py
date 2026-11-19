from pathlib import Path

from studio.editor_io import probe
from studio.world_analysis import index_features


def test_silent_visual_and_context_only_chat():
    path = Path("fixtures/world/reverse.mp4")
    duration = probe(path).duration_ms
    first = index_features(path, 0, duration, cues=[], chat=[])
    assert first["candidates"] and any(
        e["category"] == "physics_surprise" and e["status"] == "UNCERTAIN"
        for e in first["candidates"]
    )
    quiet = index_features(
        path, 0, 2000, cues=[], chat=[{"source_ms": 1000, "velocity_ratio": 99}]
    )
    assert quiet["features"]["chat_context"] and not quiet["candidates"]
