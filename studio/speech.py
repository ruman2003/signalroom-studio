"""Optional local ASR with bounded, allowlisted local PCM decoding."""

import os
from functools import lru_cache
from pathlib import Path

import numpy as np

from .editor_io import pcm, probe


@lru_cache(maxsize=1)
def model():
    from faster_whisper import WhisperModel

    path = Path(os.environ["ASR_MODEL_PATH"]).resolve(strict=True)
    return WhisperModel(str(path), device="cpu", compute_type="int8", local_files_only=True)


def captions(path):
    path = Path(path)
    info = probe(path)
    if not info.audio_codec:
        return []
    language = os.getenv("ASR_LANGUAGE", "auto")
    if language not in ("auto", "en", "hi"):
        raise ValueError("ASR_LANGUAGE must be auto, en or hi")
    output = []
    # Each centre interval owns words by midpoint. Flanking context avoids truncating
    # words at chunk edges while bounding PCM and VAD memory on long VODs.
    for origin in range(0, info.duration_ms, 60000):
        end = min(info.duration_ms, origin + 60000)
        start = max(0, origin - 1500)
        stop = min(info.duration_ms, end + 1500)
        audio = pcm(path, start_ms=start, duration_ms=stop - start, rate=16000).astype(np.float32) / 32768
        if len(audio) < 320 or float(np.abs(audio).max()) < 0.002:
            continue
        segments, _ = model().transcribe(
            audio,
            language=None if language == "auto" else language,
            vad_filter=True,
            word_timestamps=True,
            beam_size=3,
        )
        for segment in segments:
            if segment.no_speech_prob > 0.5 or segment.avg_logprob < -1.0:
                continue
            for word in segment.words or []:
                text = word.word.strip()
                left = start + round(word.start * 1000)
                right = min(info.duration_ms, start + round(word.end * 1000))
                if word.probability < 0.6 or not text or not origin <= (left + right) / 2 < end:
                    continue
                left = max(0, left, output[-1]["end_ms"] if output else 0)
                if right > left:
                    output.append({"start_ms": left, "end_ms": right, "text": text})
    return output
