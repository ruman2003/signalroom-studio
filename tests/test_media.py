"""Executable media contract and fault checks; requires ffmpeg and ffprobe on PATH."""

from pathlib import Path

import pytest

from studio.editor_io import digest, execute, ffmpeg, frames
from studio.editor_plan import Cue, Region
from studio.editor_qc import inspect_render
from studio.media import render_job

SOURCE = Path(__file__).resolve().parents[1] / "fixtures" / "night-run.mp4"


def render(path, out, **args):
    return render_job(path, out, title="Coastal checkpoint", width=360, **args)


def test_original_fixture_and_end_to_end(tmp_path):
    result = render(SOURCE, tmp_path / "draft", capture_offset_ms=64100)
    e = result["evidence"]
    assert result["hard_qc_passed"]
    assert e["editorial_review"] == "HUMAN_REVIEW_REQUIRED"
    assert e["source_probe"]["duration_ms"] == 16000
    assert len(e["spatial"]["focus"]) >= 2 and len({k["x"] for k in e["spatial"]["focus"]}) > 1
    assert 7000 <= e["story"]["peak_ms"] <= 9000
    assert e["story"]["start_ms"] < e["story"]["peak_ms"] < e["story"]["end_ms"]
    assert e["source_to_output_time_map"][0]["epoch_start_ms"] == result["start_ms"] + 64100
    assert e["hard_qc"]["sampled_frame_pairs"] > 60
    assert e["hard_qc"]["pixel_mae"] < 5
    assert e["captions"]["source"] == "unavailable"
    assert digest(tmp_path / "draft" / result["video"]) == e["output_sha256"]
    assert (tmp_path / "draft" / result["poster"]).stat().st_size > 1000


def test_silent_input_does_not_need_audio_or_chat(tmp_path):
    silent = tmp_path / "silent.mp4"
    execute(ffmpeg("-i", str(SOURCE), "-c:v", "copy", "-an", str(silent)))
    r = render(silent, tmp_path / "draft")
    assert r["hard_qc_passed"]
    assert r["evidence"]["signals"]["available"] == ["visual_motion"]
    assert r["evidence"]["source_probe"]["audio_codec"] is None
    assert r["evidence"]["hard_qc"]["probe"]["audio_codec"] == "aac"


def test_static_picture_with_noise_is_parked(tmp_path):
    inp = tmp_path / "menu.mp4"
    execute(
        ffmpeg(
            "-f",
            "lavfi",
            "-i",
            "color=c=navy:s=256x144:r=24:d=3",
            "-f",
            "lavfi",
            "-i",
            "aevalsrc=if(between(t\\,1\\,1.6)\\,0.3*sin(440*2*PI*t)\\,0):d=3",
            "-c:v",
            "libx264",
            "-c:a",
            "aac",
            str(inp),
        )
    )
    with pytest.raises(ValueError, match="NO_EVENT"):
        render(inp, tmp_path / "draft")


def test_owner_trim_outside_automatic_peak_and_caption_remap(tmp_path):
    cues = [
        {"start_ms": 200, "end_ms": 1400, "text": "देखो"},
        {"start_ms": 1500, "end_ms": 2500, "text": "Here we go"},
    ]
    result = render(
        SOURCE,
        tmp_path / "draft",
        start_ms=1000,
        end_ms=3000,
        markers_ms=[1500],
        caption_cues=cues,
        burn_captions=True,
        layout="fit",
    )
    e = result["evidence"]
    assert result["hard_qc_passed"] and e["captions"]["burned"]
    assert e["captions"]["cues"][0] == {"start_ms": 0, "end_ms": 400, "text": "देखो"}
    assert len(e["captions"]["cues"]) == 2
    assert "00:00:00,500 --> 00:00:01,500" in (tmp_path / "draft" / "captions.srt").read_text(
        encoding="utf-8"
    )
    # The actual glyphs are inside the reserved strip and above the bottom platform controls.
    pictures = frames(tmp_path / "draft" / result["video"], 4, size=(180, 320))
    assert pictures[3, 230:282, :].max() > 200
    assert pictures[7, 230:282, :].max() < 100


def test_protected_region_rejects_unsafe_tracking(tmp_path):
    r = render(
        SOURCE,
        tmp_path / "draft",
        start_ms=6200,
        end_ms=8300,
        markers_ms=[7000],
        layout="track",
        protected_regions=[{"x": 0.0, "y": 0.7, "w": 0.3, "h": 0.2}],
    )
    assert r["hard_qc_passed"] and r["evidence"]["spatial"]["layout"] == "fit"
    assert r["evidence"]["spatial"]["conflicts"]


def test_correct_shape_but_wrong_content_is_rejected(tmp_path):
    bad = tmp_path / "wrong.mp4"
    execute(
        ffmpeg(
            "-f",
            "lavfi",
            "-i",
            "color=black:s=360x640:r=24:d=2",
            "-f",
            "lavfi",
            "-i",
            "anullsrc=r=48000:cl=stereo",
            "-t",
            "2",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            str(bad),
        )
    )
    qc = inspect_render(SOURCE, bad, start_ms=6000, end_ms=8000, layout="fit", width=360, height=640)
    assert not qc["passed"]
    assert {"SOURCE_VIEW_MISMATCH", "UNEXPECTED_BLACK_FRAME", "LOST_AUDIO"}.issubset(
        {d["code"] for d in qc["defects"]}
    )


def test_optional_half_speed_uses_real_frame_rate_and_maps_cues(tmp_path):
    fast = tmp_path / "fast.mp4"
    execute(
        ffmpeg(
            "-f",
            "lavfi",
            "-i",
            "testsrc2=s=320x180:r=50:d=4",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            str(fast),
        )
    )
    r = render(
        fast,
        tmp_path / "draft",
        slow_motion=True,
        markers_ms=[1500],
        start_ms=300,
        end_ms=3000,
        caption_cues=[{"start_ms": 1500, "end_ms": 2500, "text": "A timed marker"}],
    )
    e = r["evidence"]
    assert r["hard_qc_passed"], e["hard_qc"]
    assert [s["rate"] for s in e["source_to_output_time_map"]] == [1.0, 0.5, 1.0]
    assert abs(r["duration_ms"] - 3700) <= 80
    assert e["captions"]["cues"][0]["start_ms"] == 1650
    assert e["captions"]["cues"][0]["end_ms"] == 3200
    assert e["hard_qc"]["probe"]["fps"] == 25


def test_invalid_input_and_inert_text(tmp_path):
    (tmp_path / "bad.mp4").write_bytes(b"invalid")
    with pytest.raises(ValueError):
        render(tmp_path / "bad.mp4", tmp_path / "out")
    with pytest.raises(ValueError):
        Cue(start_ms=100, end_ms=100, text="reversed")
    with pytest.raises(ValueError):
        Cue(start_ms=100, end_ms=200, text="{overrides}")
    with pytest.raises(ValueError):
        Region(x=0.8, y=0.2, w=0.4, h=0.5)


def test_bounded_repair_restores_full_frame(tmp_path, monkeypatch):
    from studio import media

    original = media.inspect_render
    calls = []

    def inject(*args, **kwargs):
        report = original(*args, **kwargs)
        calls.append(kwargs["layout"])
        report.update(passed=False, defects=[{"code": "SOURCE_VIEW_MISMATCH", "output_ms": 100}])
        return report

    monkeypatch.setattr(media, "inspect_render", inject)
    result = render(SOURCE, tmp_path / "draft", start_ms=6000, end_ms=8000, markers_ms=[7000])
    assert calls == ["dual_view", "fit"]
    assert not result["hard_qc_passed"]
    assert len(result["evidence"]["revisions"]) == 2
