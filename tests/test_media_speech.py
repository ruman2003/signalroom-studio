"""Bounded local ASR memory and word ownership at chunk boundaries."""

from types import SimpleNamespace

import numpy as np

from studio import speech


def test_asr_chunk_boundary_and_local_arrays(monkeypatch):
    seen = []
    monkeypatch.setattr(speech, "probe", lambda _p: SimpleNamespace(duration_ms=62000, audio_codec="aac"))

    def decode(_p, **params):
        seen.append((params["start_ms"], params["duration_ms"], params["rate"]))
        return np.full(1600, 3000, np.int16)

    monkeypatch.setattr(speech, "pcm", decode)
    state = []

    class Model:
        def transcribe(self, arr, **kwargs):
            assert arr.dtype == np.float32 and kwargs["vad_filter"]
            state.append(1)
            if len(state) == 1:
                times = [(59.8, 60.1, "bridge"), (60.4, 60.7, "ahead")]
            else:
                times = [(1.3, 1.6, "bridge"), (1.9, 2.2, "ahead")]
            words = [SimpleNamespace(word=w, probability=0.9, start=a, end=b) for a, b, w in times]
            return [SimpleNamespace(no_speech_prob=0.1, avg_logprob=-0.1, words=words)], None

    monkeypatch.setattr(speech, "model", lambda: Model())
    assert [c["text"] for c in speech.captions("asset")] == ["bridge", "ahead"]
    assert seen == [(0, 61500, 16000), (58500, 3500, 16000)]


def test_silent_pcm_avoids_model_call(monkeypatch):
    monkeypatch.setattr(speech, "probe", lambda _p: SimpleNamespace(duration_ms=5000, audio_codec="aac"))
    monkeypatch.setattr(speech, "pcm", lambda *_a, **_kw: np.zeros(16000, np.int16))
    monkeypatch.setattr(speech, "model", lambda: (_ for _ in ()).throw(AssertionError()))
    assert speech.captions("silent") == []
