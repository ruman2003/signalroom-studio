"""Small optional local sensors used only on proposed event bursts."""

import functools
import hashlib
import os
import shutil
import subprocess

import numpy as np

from .editor_io import execute, ffmpeg, local


def coarse_metrics(pictures):
    if len(pictures) < 2:
        return np.zeros((len(pictures), 18, 32)), np.zeros(len(pictures))
    delta = np.abs(np.diff(pictures.astype(np.int16), axis=0))
    cells = delta.reshape(len(delta), 18, 4, 32, 4).mean(axis=(2, 4))
    cells = np.concatenate([np.zeros_like(cells[:1]), cells])
    broad = (cells > 27).mean(axis=(1, 2))
    return cells, broad


def connected(binary):
    unvisited = set(zip(*np.nonzero(binary)))
    components = []
    while unvisited:
        p = unvisited.pop()
        stack = [p]
        ys, xs = [], []
        while stack:
            y, x = stack.pop()
            ys.append(y)
            xs.append(x)
            for dy in (-1, 0, 1):
                for dx in (-1, 0, 1):
                    neighbour = (y + dy, x + dx)
                    if neighbour in unvisited:
                        unvisited.remove(neighbour)
                        stack.append(neighbour)
        if len(xs) >= 2:
            components.append((min(xs), min(ys), max(xs) + 1, max(ys) + 1, len(xs)))
    return components


def track_local_change(pics, times, peak):
    """Find a connected foreground track relative to the measured pre-event background."""
    prior = [i for i, t in enumerate(times) if t <= min(peak - 130, times[0] + 350)]
    if not prior:
        return [], None, {}
    base = np.median(pics[prior[-8:]], axis=0).astype(np.int16)
    records = []
    previous = None
    for image, stamp in zip(pics, times):
        if stamp <= times[prior[-1]]:
            continue
        delta = np.abs(image.astype(np.int16) - base)
        mask = delta.reshape(27, 4, 48, 4).mean(axis=(1, 3)) > 27
        blobs = connected(mask)
        candidates = []
        for x0, y0, x1, y1, weight in blobs:
            w, h = (x1 - x0) / 48, (y1 - y0) / 27
            if w * h > 0.34 or weight < 3 or weight / ((x1 - x0) * (y1 - y0)) < 0.17:
                continue
            x, y = (x1 + x0) / 96, (y1 + y0) / 54
            distance = (
                0.0 if previous is None else np.hypot(x - previous[0], y - previous[1])
            )
            if distance > 0.30:
                continue
            candidates.append((weight / (1 + 10 * distance), x, y, w, h))
        if not candidates:
            continue
        _, x, y, w, h = max(candidates)
        previous = x, y
        records.append(
            {
                "source_ms": int(stamp),
                "x": round(x, 4),
                "y": round(y, 4),
                "w": round(w, 4),
                "h": round(h, 4),
            }
        )
    if not records:
        return [], None, {}
    nearest = min(records, key=lambda p: abs(p["source_ms"] - peak))
    region = {
        "x": round(max(0, nearest["x"] - nearest["w"] / 2), 4),
        "y": round(max(0, nearest["y"] - nearest["h"] / 2), 4),
        "w": nearest["w"],
        "h": nearest["h"],
    }
    region["w"] = min(region["w"], 1 - region["x"])
    region["h"] = min(region["h"], 1 - region["y"])
    xy = np.array([[r["x"], r["y"]] for r in records])
    gaps = np.diff([r["source_ms"] for r in records])
    width_spread = np.std([r["w"] for r in records])
    displacement = float(np.linalg.norm(np.ptp(xy, axis=0)))
    coherent = (
        len(records) >= 5
        and (len(gaps) == 0 or float(np.percentile(gaps, 90)) < 150)
        and width_spread < 0.12
    )
    return (
        records,
        region,
        {
            "duration_ms": records[-1]["source_ms"] - records[0]["source_ms"],
            "displacement_norm": round(displacement, 4),
            "coherent": bool(coherent),
            "frame_count": len(records),
        },
    )


@functools.lru_cache(maxsize=1)
def _opencv():
    try:
        import cv2

        return cv2
    except ImportError:
        return None


def flow_and_face(pics, region):
    result = {"flow": "unavailable", "facecam": "unavailable"}
    if os.getenv("WORLD_OPENCV", "1") != "1":
        return result
    cv = _opencv()
    if cv is None or not hasattr(cv, "calcOpticalFlowFarneback") or len(pics) < 3:
        return result
    # Optical-flow magnitudes describe observed pixel displacement, not vehicles or game physics.
    middle = len(pics) // 2
    a, b = pics[middle - 1], pics[middle]
    field = cv.calcOpticalFlowFarneback(a, b, None, 0.5, 2, 9, 2, 5, 1.1, 0)
    mags = np.linalg.norm(field, axis=2)
    result.update(flow="measured", flow_px_p90=round(float(np.percentile(mags, 90)), 3))
    if region:
        x, y, w, h = [region[k] for k in ("x", "y", "w", "h")]
        hgt, wd = mags.shape
        crop = mags[
            int(y * hgt) : max(int(y * hgt) + 1, int((y + h) * hgt)),
            int(x * wd) : max(int(x * wd) + 1, int((x + w) * wd)),
        ]
        if crop.size:
            result["region_flow_px_p90"] = round(float(np.percentile(crop, 90)), 3)
    if not hasattr(cv, "CascadeClassifier") or not hasattr(cv, "data"):
        return result
    classifier = cv.CascadeClassifier(
        cv.data.haarcascades + "haarcascade_frontalface_default.xml"
    )
    result["facecam"] = "no_corner_face_candidate"
    if classifier.empty():
        result["facecam"] = "unavailable"
        return result
    for x, y, w, h in classifier.detectMultiScale(
        a, scaleFactor=1.12, minNeighbors=4, minSize=(14, 14)
    ):
        if x + w < a.shape[1] * 0.32 or x > a.shape[1] * 0.68:
            change = float(
                np.abs(
                    a[y : y + h, x : x + w].astype(np.int16) - b[y : y + h, x : x + w]
                ).mean()
            )
            result.update(
                facecam="corner_face_like_region",
                facecam_change_mae=round(change, 2),
                facecam_box=[int(x), int(y), int(w), int(h)],
            )
            break
    return result


def _source_png(path, when):
    return execute(
        ffmpeg(
            "-ss",
            f"{when / 1000:.4f}",
            *local(path),
            "-map",
            "0:V:0",
            "-vf",
            "scale='min(1280,iw)':-2",
            "-frames:v",
            "1",
            "-c:v",
            "png",
            "-f",
            "image2pipe",
            "pipe:1",
        )
    )


@functools.lru_cache(maxsize=1)
def _rapid():
    from rapidocr_onnxruntime import RapidOCR

    return RapidOCR(intra_op_num_threads=2, inter_op_num_threads=1)


def ocr(path, when):
    mode = os.getenv("WORLD_OCR", "off")
    if mode not in {"rapidocr", "tesseract"}:
        return {"state": "disabled", "lines": []}
    try:
        image = _source_png(path, when)
        if mode == "tesseract":
            exe = shutil.which("tesseract")
            if not exe:
                return {"state": "unavailable", "lines": []}
            run = subprocess.run(
                [exe, "stdin", "stdout", "--psm", "11", "tsv"],
                input=image,
                capture_output=True,
                timeout=10,
            )
            if run.returncode:
                return {"state": "unavailable", "lines": []}
            rows = [
                line.split("\t")
                for line in run.stdout.decode("utf-8", errors="replace").splitlines()[
                    1:
                ]
            ]
            words = [
                {"text": r[11][:100], "confidence": round(float(r[10]) / 100, 3)}
                for r in rows
                if len(r) == 12 and r[11].strip() and float(r[10]) >= 72
            ]
        else:
            result, _ = _rapid()(image)
            words = [
                {"text": r[1][:100], "confidence": round(float(r[2]), 3)}
                for r in (result or [])
                if len(r) == 3 and r[2] >= 0.72 and r[1].strip()
            ]
        return {
            "state": "measured",
            "engine": mode,
            "frame_sha256": hashlib.sha256(image).hexdigest(),
            "lines": words[:18],
        }
    except (OSError, ImportError, ValueError, RuntimeError, subprocess.TimeoutExpired):
        return {"state": "unavailable", "lines": []}


def audio_windows(signal, start_ms, rate=4000):
    output = []
    for i in range(0, len(signal) - rate // 10 + 1, rate // 10):
        section = signal[i : i + rate // 10].astype(float) / 32768
        rms = float(np.sqrt(np.mean(section**2)))
        pitch = None
        if rms > 0.006:
            centered = section - section.mean()
            corr = np.correlate(centered, centered, "full")[len(section) - 1 :]
            low, high = rate // 430, rate // 75 + 1
            lag = low + int(np.argmax(corr[low:high]))
            if corr[0] and corr[lag] / corr[0] > 0.56:
                pitch = round(rate / lag, 1)
        output.append(
            {
                "source_ms": int(start_ms + i * 1000 / rate),
                "rms": round(rms, 4),
                "periodic_hz": pitch,
            }
        )
    return output
