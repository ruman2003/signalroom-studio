"""Local synthetic speech smoke test. Dependencies: faster-whisper and espeakng-loader.

Usage: ASR_MODEL_PATH=<installed multilingual model> python -m fixtures.speech_validation OUTPUT_DIR
The ASR inference path is identical to the worker. All speech samples are generated locally.
"""

import argparse
import ctypes as ct
import hashlib
import importlib.metadata
import json
import os
import subprocess
import time
import unicodedata
import wave
from pathlib import Path

from studio.speech import captions


class Event(ct.Structure):
    _fields_ = [
        ("type", ct.c_int),
        ("id", ct.c_uint),
        ("text_position", ct.c_int),
        ("length", ct.c_int),
        ("audio_position", ct.c_int),
        ("sample", ct.c_int),
        ("user_data", ct.c_void_p),
        ("event_id", ct.c_void_p),
    ]


def synthesize(voice, words, path):
    import espeakng_loader as espeak

    lib = espeak.load_library()
    rate = lib.espeak_Initialize(2, 0, os.fsencode(Path(espeak.get_data_path()).parent), 0)
    if rate <= 0:
        raise RuntimeError("eSpeak initialization failed")
    blocks = []
    timings = []
    callback_type = ct.CFUNCTYPE(ct.c_int, ct.POINTER(ct.c_short), ct.c_int, ct.POINTER(Event))

    @callback_type
    def receive(samples, count, events):
        if samples and count:
            blocks.append(ct.string_at(samples, 2 * count))
        while events and events.contents.type:
            ev = events.contents
            if ev.type == 1:
                timings.append(
                    {
                        "text": words[ev.text_position - 1 : ev.text_position - 1 + ev.length],
                        "start_ms": ev.audio_position,
                    }
                )
            events = ct.cast(ct.addressof(ev) + ct.sizeof(Event), ct.POINTER(Event))
        return 0

    lib.espeak_SetSynthCallback(receive)
    if lib.espeak_SetVoiceByName(voice.encode()) != 0:
        raise RuntimeError("Speech generator voice unavailable")
    lib.espeak_SetParameter(1, 148, 0)
    data = words.encode()
    if lib.espeak_Synth(data, len(data) + 1, 0, 1, 0, 0x1001, None, None) != 0:
        raise RuntimeError("Speech synthesis failed")
    lib.espeak_Synchronize()
    lib.espeak_Terminate()
    with wave.open(str(path), "wb") as dst:
        dst.setparams((1, 2, rate, 0, "NONE", "uncompressed"))
        dst.writeframes(b"".join(blocks))
    return timings


def word_tokens(text):
    return "".join(c.lower() if not unicodedata.category(c).startswith("P") else " " for c in text).split()


def alignment(gold, actual):
    # Levenshtein alignment with word index backtrace for exact matched onsets.
    dp = [[(0, []) for _ in range(len(actual) + 1)] for _ in range(len(gold) + 1)]
    for i in range(1, len(gold) + 1):
        dp[i][0] = (i, [])
    for j in range(1, len(actual) + 1):
        dp[0][j] = (j, [])
    for i, x in enumerate(gold, 1):
        for j, y in enumerate(actual, 1):
            cost, pairs = dp[i - 1][j - 1]
            dp[i][j] = min(
                [
                    (cost + (x != y), pairs + ([(i - 1, j - 1)] if x == y else [])),
                    (dp[i - 1][j][0] + 1, dp[i - 1][j][1]),
                    (dp[i][j - 1][0] + 1, dp[i][j - 1][1]),
                ],
                key=lambda row: (row[0], -len(row[1])),
            )
    return dp[-1][-1]


def run(out, *, hint=False):
    out.mkdir(parents=True, exist_ok=True)
    gold = {"en-us": "Watch the car turn left before the bridge.", "hi": "गाड़ी पुल से पहले बाईं तरफ मुड़ती है।"}
    model = Path(os.environ["ASR_MODEL_PATH"])
    with (model / "model.bin").open("rb") as stream:
        model_hash = hashlib.file_digest(stream, "sha256").hexdigest()
    report = {
        "source": "original eSpeak NG synthetic speech",
        "model_sha256": model_hash,
        "model_identifier": os.getenv("ASR_TEST_MODEL_ID", "Systran/faster-whisper-tiny"),
        "language_setting": "known fixture language" if hint else os.getenv("ASR_LANGUAGE", "auto"),
        "device": "cpu",
        "compute_type": "int8",
        "faster_whisper_version": importlib.metadata.version("faster-whisper"),
        "samples": [],
    }
    for voice, text in gold.items():
        if hint:
            os.environ["ASR_LANGUAGE"] = "en" if voice == "en-us" else "hi"
        path = out / f"{voice}.wav"
        starts = synthesize(voice, text, path)
        clip = out / f"{voice}.mp4"
        subprocess.run(
            [
                "ffmpeg",
                "-nostdin",
                "-v",
                "error",
                "-y",
                "-f",
                "lavfi",
                "-i",
                "color=c=navy:s=320x180:r=24",
                "-i",
                str(path),
                "-shortest",
                "-c:v",
                "libx264",
                "-c:a",
                "aac",
                str(clip),
            ],
            check=True,
        )
        start = time.monotonic()
        cues = captions(clip)
        elapsed = round((time.monotonic() - start) * 1000)
        token_times = [(w, c["start_ms"]) for c in cues for w in word_tokens(c["text"])]
        expected = word_tokens(text)
        distance, _ = alignment(expected, [w for w, _ in token_times])
        gen_times = [(w, seg["start_ms"]) for seg in starts for w in word_tokens(seg["text"])]
        _, pairs = alignment([w for w, _ in gen_times], [w for w, _ in token_times])
        errors = [abs(gen_times[i][1] - token_times[j][1]) for i, j in pairs]
        report["samples"].append(
            {
                "language": voice,
                "reference": text,
                "generator_onsets": starts,
                "asr_cues": cues,
                "normalized_reference_words": len(expected),
                "edits": distance,
                "wer": round(distance / len(expected), 3),
                "asr_elapsed_ms": elapsed,
                "matched_word_onset_errors_ms": errors,
            }
        )
    (out / "report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("--language-hints", action="store_true")
    options = parser.parse_args()
    report = run(options.out, hint=options.language_hints)
    for r in report["samples"]:
        print(r["language"], r["wer"], r["asr_elapsed_ms"], r["matched_word_onset_errors_ms"])
