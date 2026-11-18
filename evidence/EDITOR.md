# Editorial evidence

The pilot renders a local asset into a source-linked draft. The output requires a human editorial review. The procedural Night Run recording and synthesized speech below are project fixtures.

## Night Run

| Measurement | Result |
|---|---|
| Input | 960 × 540, 24 fps, 16.000 seconds, original generated video |
| Input SHA-256 | 6b04d4eb6b64971ae019122ce9b2c202870a04fe1d91f0084db77edeb707988f |
| Input range retained | 1,750–12,750 ms, peak at 8,250 ms |
| Render | 1080 × 1920, H.264/yuv420p, AAC, 24 fps, 11.000 seconds |
| Render SHA-256 | 6f6d11bdb55f75619344d692f0e22221fb7709cfc5b26e8a3e177fa9c9c77ff7 |
| Rendered output review | 132 matched source/output frames, sampled at 12 fps |
| Mean full-view pixel error | 0.373 gray levels out of 255 |
| Action view, p95 pixel error | 3.462 gray levels out of 255 |
| Audio estimate | 0 ms gross envelope offset, −22.33 LUFS, −14.10 dBTP |
| Editorial status | Human review required |

The run in `sample/evidence.json` records the elapsed time, story and spatial decisions, time map, per-role receipts, and measurements. Re-encoding on a different FFmpeg build can change the stream checksum.

## Media tests

Run `python -m pytest -q tests/test_media.py tests/test_media_benchmark.py tests/test_media_reviewer.py tests/test_media_speech.py`. The tests decode and render actual files. They exercise silent motion, static imagery with noise, contradictory source pixels, geometry protection, subtitle placement in the final pixels, a high-frame-rate half-speed shot, caption retiming, audio alignment, capture epoch offsets, and bounded repair. A separate reviewer transport suite feeds actual source/output JPEG sheets and audio spectrograms to a simulated Ollama server and checks that flagged repairs receive a new evaluation.

## Local speech measurements

The two recordings in `speech/` contain original spoken sentences generated with eSpeak NG. The reference words and synthetic onset timing come from its synthesis callback. The local inference path uses mono 16 kHz FFmpeg PCM, chunks of up to 63 seconds including overlap, VAD and faster-whisper 1.2.1 with CPU int8 inference. All model files were staged outside the repository. No media was sent to a cloud model.

| Multilingual model | Language setting | English word errors | Hindi word errors |
|---|---|---:|---:|
| tiny | Automatic | 4/8 | 8/8 |
| small | Automatic | 1/8 | 8/8 |
| small | Known source language | 1/8 | 5/8 |

The final hinted run took 6,595 ms for English and 10,469 ms for Hindi, including the initial model load on the English call. Its exact-matching word onset errors were 0–133 ms for English (7 matches) and 11–17 ms for Hindi (3 matches). A withheld word counts as a deletion. Each condition has one sentence per language. These results warrant manual transcript and timing verification. Creator speech, code switching, accents, and speech over game audio still require licensed reference recordings.

Individual outputs are in `speech/tiny-report.json`, `speech/small-auto-report.json`, and `speech/report.json`. To reproduce, install `faster-whisper==1.2.1`, `espeakng-loader` and the project dependencies in an isolated environment. Set `ASR_MODEL_PATH` to a local multilingual model folder containing model.bin, tokenizer.json, config.json and vocabulary.txt. Set `ASR_TEST_MODEL_ID` to the corresponding identifier and run `python -m fixtures.speech_validation OUTPUT_DIR`. Add `--language-hints` for the known-language condition. The production renderer supports `ASR_LANGUAGE=auto`, `en`, or `hi`.

## Optional independent visual supervisor

Start a trusted, local Ollama service in the render worker's network namespace with cloud features disabled on the server (`OLLAMA_NO_CLOUD=1`) and an installed vision-capable local GGUF model. Set `REVIEW_MODEL` to the exact installed name, `REVIEW_OLLAMA_PORT` to the loopback port, and `VLM_CALLS_PER_HOUR` to a positive cap. Container loopback refers to that container's network namespace. The adapter enforces `/api/status` cloud-disabled confirmation, installed model lookup and vision capability before it transmits a frame. It does not pull models. Unsupported servers fall back to human review.

The reviewer receives independent before/after frame sheets with samples spaced 125 ms around the event, actual source/output sound spectra, and measured audio data. It returns a constrained JSON verdict and timestamped defects. An action/HUD crop defect triggers a full-frame repair and a fresh comparison. If a model is unavailable during a repair, its earlier defect stays open. The measured technical output and human gate apply to every draft. The simulated service verifies adapter behavior. A local GGUF editorial calibration run remains outstanding. Human listening is required for dialogue, music and intelligibility. [Ollama vision inputs](https://docs.ollama.com/capabilities/vision) · [Ollama structured chat](https://docs.ollama.com/api/chat) · [Ollama cloud disable configuration](https://github.com/ollama/ollama/blob/main/envconfig/config.go)

## Scope of the editor

- The temporal editor chooses a continuous context span, aligns supplied or local ASR cues, and exposes candidate beat timestamps. Those beat labels and generic copy are proposals. Fixture-specific descriptions are matched by the recording hash.
- The spatial editor follows the movement centroid with bounded horizontal motion. A synchronized full-source view preserves HUD and facecam in the dual layout. A protected region can force full-frame placement. Object identity, facial expression, OCR recognition and automatic semantic scene classification remain unvalidated.
- A requested half-speed section uses real high-frame-rate footage and preserves audio pitch. Its source/output time map also drives captions and frame comparisons. The code performs loudness measurement and peak limiting. It does not perform source separation or voice cloning.
- Word accuracy and local visual verdicts require calibration on licensed footage. Capture permissions, audience response, human-blind preference, platform publication, and 3–5-feed production capacity cannot be inferred from this fixture. The human preference benchmark has zero completed reviews.
