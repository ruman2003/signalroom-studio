"""Hard checks independently decode the source and submitted output.

These checks can reject an encode. Editorial acceptance belongs to a separate reviewer.
"""

from dataclasses import asdict
import numpy as np

from .editor_io import frames, loudness, pcm, probe


def geometry(info, width, height, layout, band):
    available = height - band
    if layout == "dual_view":
        overview = max(2, int(width * info.height / info.width / 2) * 2)
        return (width, overview, 0, available - overview)
    scale = min(width / info.width, available / info.height)
    w, h = max(2, int(info.width * scale / 2) * 2), max(2, int(info.height * scale / 2) * 2)
    return (w, h, (width - w) // 2, (available - h) // 2)


def inspect_render(source, output, *, start_ms, end_ms, layout, width, height, caption_band=0, timeline=None):
    """Read the actual MP4 and aligned source frames. Return timestamped, reproducible defects."""
    info, actual = probe(source), probe(output)
    span = timeline[-1]["output_end_ms"] if timeline else end_ms - start_ms
    defects = []

    def defect(code, time=0):
        defects.append({"code": code, "output_ms": max(0, int(time))})

    if (actual.width, actual.height) != (width, height) or actual.width * 16 != actual.height * 9:
        defect("WRONG_FRAME_SIZE")
    if (actual.video_codec, actual.audio_codec, actual.pixel_format) != ("h264", "aac", "yuv420p"):
        defect("UNSUPPORTED_ENCODING")
    if abs(actual.duration_ms - span) > max(120, 1000 / max(1, actual.fps) + 60):
        defect("TIMELINE_MISMATCH")
    if (
        actual.audio_ms is not None
        and actual.video_ms is not None
        and abs(actual.audio_ms - actual.video_ms) > 170
    ):
        defect("AV_LENGTH_MISMATCH")
    rate = min(12, max(2, actual.fps))

    def reference():
        if not timeline or len(timeline) == 1:
            return frames(source, rate, start_ms=start_ms, duration_ms=end_ms - start_ms)
        # Sample the original at the rate required by each source/output mapping.
        return np.concatenate(
            [
                frames(
                    source,
                    rate / s["rate"],
                    start_ms=s["source_start_ms"],
                    duration_ms=s["source_end_ms"] - s["source_start_ms"],
                )
                for s in timeline
            ]
        )

    count = 0
    average_error = None
    percentile_error = None
    if not defects and layout in {"fit", "dual_view"}:
        w, h, x, y = geometry(info, width, height, layout, caption_band)
        proposed = frames(output, rate, crop_filter=f"crop={w}:{h}:{x}:{y}")
        original = reference()
        count = min(len(proposed), len(original))
        if count < 2:
            defect("FRAME_DECODE_FAILED")
        else:
            # Compare visual evidence per frame. Permit one sample of codec/frame-rate rounding.
            n = max(1, count - 1)
            a = original[:count].astype(np.int16)
            b = proposed[:count].astype(np.int16)
            same = np.abs(a[:n] - b[:n]).mean(axis=(1, 2))
            prev = np.abs(a[np.maximum(0, np.arange(n) - 1)] - b[:n]).mean(axis=(1, 2))
            next_ = np.abs(a[np.minimum(count - 1, np.arange(n) + 1)] - b[:n]).mean(axis=(1, 2))
            error = np.minimum(same, np.minimum(prev, next_))
            average_error = round(float(error.mean()), 3)
            percentile_error = round(float(np.percentile(error, 95)), 3)
            bad = np.where(error > 17)[0]
            if len(bad) > max(1, n * 0.03):
                defect("SOURCE_VIEW_MISMATCH", bad[0] * 1000 / rate)
            black = np.where((b[:n].mean(axis=(1, 2)) < 4) & (a[:n].mean(axis=(1, 2)) > 12))[0]
            if len(black):
                defect("UNEXPECTED_BLACK_FRAME", black[0] * 1000 / rate)
    elif not defects:
        original = reference()
        count = len(original)
        if count < 2:
            defect("FRAME_DECODE_FAILED")
    main_error = None
    if count >= 2 and layout in {"dual_view", "track"}:
        main_h = height - caption_band
        if layout == "dual_view":
            main_h -= geometry(info, width, height, layout, caption_band)[1] + 4
        patch_w = max(2, min(48, round(48 * (width / main_h) / (info.width / info.height))))
        action = frames(output, rate, size=(patch_w, 27), crop_filter=f"crop={width}:{main_h}:0:0")
        small = original[:count].reshape(count, 27, 2, 48, 2).mean(axis=(2, 4)).astype(np.int16)
        limit = min(len(action), count)
        if limit < 2:
            defect("FRAME_DECODE_FAILED")
        else:
            # Compare the action pane against every physically possible source crop.
            # Use dense samples at the fastest visible change and a bounded uniform sweep.
            change = np.abs(small[1:limit] - small[: limit - 1]).mean(axis=(1, 2))
            strongest = int(np.argmax(change)) + 1
            indices = sorted(
                set(range(0, limit, max(1, limit // 120)))
                | set(range(max(0, strongest - 9), min(limit, strongest + 10)))
            )
            errors = []
            for i in indices:
                candidates = np.lib.stride_tricks.sliding_window_view(
                    small[max(0, i - 1) : min(limit, i + 2)], patch_w, axis=2
                )
                distance = np.abs(candidates - action[i, :, None, :]).mean(axis=(1, 3))
                errors.append(float(distance.min()))
            main_error = round(float(np.percentile(errors, 95)), 3)
            bad = [i for i, err in zip(indices, errors) if err > 19]
            if len(bad) > max(1, len(indices) * 0.03):
                defect("ACTION_VIEW_MISMATCH", bad[0] * 1000 / rate)
    audio_offset = None
    output_peak = None
    audio_meter = None
    if actual.audio_codec:
        audio_meter = loudness(output)
        if audio_meter["true_peak_dbtp"] is not None and audio_meter["true_peak_dbtp"] > -0.5:
            defect("ENCODED_PEAK_EXCEEDS_GUARD")
        signal = pcm(output, rate=8000).astype(np.float32) / 32768
        output_peak = round(float(np.abs(signal).max(initial=0)), 4)
        if info.audio_codec:
            ref = (
                pcm(source, start_ms=start_ms, duration_ms=end_ms - start_ms, rate=8000).astype(np.float32)
                / 32768
            )
            if timeline and len(timeline) > 1:
                # Pitch-preserving time stretch changes the waveform. Align reference
                # envelope indices by source time before estimating gross A/V drift.
                pieces = []
                for segment in timeline:
                    a = (segment["source_start_ms"] - start_ms) * 8
                    b = (segment["source_end_ms"] - start_ms) * 8
                    indices = np.arange(a, min(b, len(ref)), segment["rate"]).astype(int)
                    pieces.append(ref[indices])
                ref = np.concatenate(pieces)
            n = min(len(signal), len(ref)) // 160
            if n > 20:

                def envelope(s):
                    return np.sqrt(np.square(s[: n * 160].reshape(n, 160)).mean(axis=1))

                a, b = envelope(ref), envelope(signal)
                if a.max() > 0.012 and b.max() < 0.002:
                    defect("LOST_AUDIO")
                if a.std() > 0.003 and b.std() > 0.003:
                    # Search +/- 300ms for gross shifts, ignoring ambiguous near-stationary audio.
                    pad = min(15, (n - 5) // 2)
                    scores = [
                        np.corrcoef(a[pad : n - pad], b[pad + d : n - pad + d])[0, 1]
                        for d in range(-pad, pad + 1)
                    ]
                    finite = np.nan_to_num(scores, nan=-1)
                    best = int(np.argmax(finite))
                    if finite[best] > 0.75:
                        audio_offset = (best - pad) * 20
                        if abs(audio_offset) > 100 and finite[best] - finite[pad] > 0.12:
                            defect("AUDIO_OFFSET", abs(audio_offset))
    return {
        "schema_version": "hard_qc.v1",
        "passed": not defects,
        "defects": defects,
        "editorial_status": "HUMAN_REVIEW_REQUIRED",
        "sampled_frame_pairs": count,
        "sample_fps": rate,
        "pixel_mae": average_error,
        "pixel_mae_p95": percentile_error,
        "audio_offset_ms": audio_offset,
        "action_view_mae_p95": main_error,
        "downsampled_audio_peak": output_peak,
        "loudness": audio_meter,
        "probe": asdict(actual),
    }
