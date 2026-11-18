"""Regenerate the original Night Run recording. Requires Pillow, NumPy and FFmpeg."""

import math
import random
import subprocess
import tempfile
import wave
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

W, H, FPS, SECONDS = 960, 540, 24, 16
HORIZON = 280
ROOT = Path(__file__).resolve().parent
RNG = random.Random(42)


def gradient():
    rows = [
        (0, (12, 12, 44)),
        (92, (43, 30, 89)),
        (173, (130, 55, 116)),
        (237, (241, 117, 120)),
        (278, (255, 177, 121)),
        (340, (53, 36, 76)),
        (540, (26, 19, 52)),
    ]
    img = Image.new("RGB", (W, H))
    d = ImageDraw.Draw(img)
    for (y0, a), (y1, b) in zip(rows, rows[1:]):
        for y in range(y0, y1):
            f = (y - y0) / (y1 - y0)
            d.line((0, y, W, y), fill=tuple(round(i + (j - i) * f) for i, j in zip(a, b)))
    for _ in range(130):
        x, y = RNG.randrange(W), RNG.randrange(125)
        d.point((x, y), fill=(157, 128, 187))
    d.ellipse((637, 70, 739, 172), fill=(255, 189, 159))
    for y in range(135, 174, 8):
        d.rectangle((636, y, 740, y + 2), fill=img.getpixel((635, y)))
    for layer, color in enumerate([(145, 76, 124), (103, 65, 123), (73, 48, 93)]):
        x, base = -4, 243 + layer * 13
        while x < W:
            span = RNG.randint(10, 31)
            height = RNG.randint(15, 75 + layer * 9)
            d.rectangle((x, base - height, x + span, base), fill=color)
            if RNG.random() < 0.27:
                d.line(
                    (x + span * 0.6, base - height - 15, x + span * 0.6, base - height), fill=color, width=2
                )
            for wy in range(base - height + 4, base, 8):
                for wx in range(x + 4, x + span, 6):
                    if RNG.random() < 0.24:
                        d.rectangle((wx, wy, wx + 1, wy + 1), fill=(226, 143, 152))
            x += span + RNG.randint(0, 5)
    return img


SKY = gradient()


def geometry(z, lateral, bend):
    inv = 1 / max(z, 0.5)
    return (480 + bend * (1 - min(1, inv)) + 410 * lateral * inv, HORIZON + 278 * inv)


def frame(t):
    img = SKY.copy()
    d = ImageDraw.Draw(img)
    bend = 105 * math.sin(t * 0.46)

    def at(z, x):
        return geometry(z, x, bend)

    far = 100
    for a, b, color in [(-5, -1.14, (35, 40, 65)), (-1.14, 1.14, (41, 37, 64)), (1.14, 5, (35, 40, 65))]:
        d.polygon([at(0.90, a), at(far, a), at(far, b), at(0.90, b)], fill=color)
    travel = t * (2.5 if t < 5 else 3.8)
    for z in sorted([0.89 + ((k * 2.2 - travel) % 70) for k in range(32)], reverse=True):
        for x in [-0.38, 0.38, -1.12, 1.12]:
            color = (220, 146, 176) if abs(x) < 1 else (143, 102, 157)
            d.polygon(
                [at(z, x - 0.014), at(z + 0.72, x - 0.014), at(z + 0.72, x + 0.014), at(z, x + 0.014)],
                fill=color,
            )
    # Concrete guardrails and independently advancing palm silhouettes.
    for side in (-1, 1):
        for x, color, w in [(1.22, (245, 126, 161), 3), (1.26, (66, 55, 92), 7)]:
            d.line((at(0.7, side * x), at(100, side * x)), fill=color, width=w)
        for z in sorted([1 + ((k * 7 - travel) % 65) for k in range(9)], reverse=True):
            px, py = at(z, side * 1.57)
            ph = 305 / z
            crown = (px + side * ph * 0.14, py - ph)
            d.polygon(
                [
                    (px - 4 / z, py),
                    (px + 4 / z, py),
                    (crown[0] + 2 / z, crown[1]),
                    (crown[0] - 2 / z, crown[1]),
                ],
                fill=(30, 26, 57),
            )
            for j in range(9):
                ang = 0.22 + j * math.pi / 4.3
                tip = (crown[0] + math.cos(ang) * ph * 0.33, crown[1] + math.sin(ang) * ph * 0.18 + ph * 0.06)
                d.polygon(
                    [
                        crown,
                        (
                            crown[0] + math.cos(ang) * ph * 0.21,
                            crown[1] + math.sin(ang) * ph * 0.18 - ph * 0.04,
                        ),
                        tip,
                    ],
                    fill=(32, 29, 62),
                )
    # Highway checkpoint passes overhead once during the timed event.
    z = 22 - 2.5 * t
    if z > 0.60:
        left, ground = at(z, -1.16)
        right, _ = at(z, 1.16)
        top = ground - 480 / z
        d.line(
            (left, ground, left, top, right, top, right, ground),
            fill=(65, 210, 198),
            width=max(1, int(17 / z)),
        )
        if z < 7:
            d.rectangle((left, top - 29 / z, right, top + 11 / z), fill=(72, 201, 188))
            mid = (left + right) / 2
            for x in (mid - 48 / z, mid, mid + 48 / z):
                d.line(
                    (x - 9 / z, top - 17 / z, x, top - 7 / z, x + 9 / z, top - 17 / z),
                    fill=(13, 60, 79),
                    width=max(1, int(4 / z)),
                )
    # The player's car changes lanes approaching the gantry.
    x = 475 + 67 * math.sin(t * 0.68) - 115 * math.exp(-(((t - 8.1) / 0.9) ** 2))
    y = 443 + 1.4 * math.sin(t * 10)
    d.ellipse((x - 109, y - 6, x + 110, y + 49), fill=(29, 24, 44))

    def poly(points, color):
        d.polygon([(x + px, y + py) for px, py in points], fill=color)

    poly(
        [
            (-92, -11),
            (-74, -20),
            (-47, -56),
            (34, -56),
            (67, -31),
            (91, -22),
            (101, 1),
            (97, 26),
            (-94, 27),
            (-102, 6),
        ],
        (44, 23, 54),
    )
    poly([(-85, -15), (-48, -54), (31, -54), (69, -27), (88, -20), (58, -12)], (224, 110, 148))
    poly([(-67, -21), (-43, -48), (27, -48), (51, -26), (48, -19)], (61, 53, 104))
    poly([(-60, -23), (-42, -44), (25, -44), (46, -27), (26, -26)], (91, 86, 142))
    poly([(-99, -9), (-79, -20), (69, -22), (93, -14), (98, -3), (69, 8), (-73, 9)], (168, 64, 109))
    poly([(-97, 1), (-71, 8), (72, 7), (97, -3), (94, 18), (67, 26), (-68, 27), (-94, 17)], (73, 35, 77))
    for side in (-1, 1):
        poly(
            [
                (side * 87, -11),
                (side * 67, -7),
                (side * 34, -6),
                (side * 37, 1),
                (side * 71, 2),
                (side * 89, -3),
            ],
            (255, 117, 146),
        )
        poly([(side * 91, 18), (side * 74, 22), (side * 72, 36), (side * 94, 34)], (25, 24, 39))
    d.rectangle((x - 14, y + 9, x + 13, y + 17), fill=(229, 178, 158))
    return img


def build():
    with tempfile.TemporaryDirectory() as tmp:
        sound = Path(tmp) / "motor.wav"
        clock = np.arange(SECONDS * 44100) / 44100
        pitch = 78 + 11 * np.sin(clock * 0.7) + 28 * np.exp(-(((clock - 8.25) / 0.65) ** 2))
        phase = np.cumsum(2 * np.pi * pitch / 44100)
        wavelet = 0.13 * np.sin(phase) + 0.042 * np.sin(phase * 2) + 0.021 * np.sin(phase * 3)
        wavelet += 0.13 * np.exp(-(((clock - 8.16) / 0.12) ** 2)) * np.sin(2 * np.pi * 620 * clock)
        with wave.open(str(sound), "wb") as dest:
            dest.setparams((1, 2, 44100, 0, "NONE", "uncompressed"))
            dest.writeframes((wavelet * 32767).astype("<i2").tobytes())
        proc = subprocess.Popen(
            [
                "ffmpeg",
                "-v",
                "error",
                "-y",
                "-f",
                "rawvideo",
                "-pix_fmt",
                "rgb24",
                "-s",
                f"{W}x{H}",
                "-r",
                str(FPS),
                "-i",
                "pipe:0",
                "-i",
                str(sound),
                "-c:v",
                "libx264",
                "-preset",
                "veryfast",
                "-crf",
                "20",
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "aac",
                "-movflags",
                "+faststart",
                str(ROOT / "night-run.mp4"),
            ],
            stdin=subprocess.PIPE,
        )
        with proc.stdin:
            for n in range(SECONDS * FPS):
                proc.stdin.write(frame(n / FPS).tobytes())
        if proc.wait():
            raise RuntimeError("FFmpeg did not complete")


if __name__ == "__main__":
    build()
