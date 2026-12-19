"""Make an original, repeatable driving sequence for scan and framing tests.

    python native/bench/road.py "Summit Run.mp4"
    python native/bench/road.py preview.png --at 14.5

Only for development. Needs Pillow, the project's fonts and FFmpeg on PATH.
The six checkpoint chimes are deliberately louder than the engine. No screen
recording, external art, player name or saved review is used.
"""

from __future__ import annotations

import argparse
import math
import random
import subprocess
from functools import lru_cache
from math import cos, sin
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

FONTS = Path(__file__).resolve().parents[2] / "src/clipper/assets/fonts"
W, H, FPS, SECONDS = 1280, 720, 24, 52
S = 2
GATES = tuple(range(6, 47, 8))


@lru_cache
def font(size: int, digits: bool) -> ImageFont.FreeTypeFont:
    family = "IBMPlexMono" if digits else "Inter"
    return ImageFont.truetype(str(FONTS / f"{family}-Bold.ttf"), S * size)


class Canvas:
    def __init__(self, image: Image.Image):
        self.image = image
        self.draw = ImageDraw.Draw(image, "RGBA")

    def polygon(self, color, *points):
        self.draw.polygon([(x * S, y * S) for x, y in points], fill=color)

    def line(self, color, width, *points):
        self.draw.line([(x * S, y * S) for x, y in points], fill=color, width=max(1, round(width * S)))

    def rect(self, color, x, y, w, h):
        self.draw.rectangle((x * S, y * S, (x + w) * S, (y + h) * S), fill=color)

    def oval(self, color, x, y, w, h):
        self.draw.ellipse(((x - w) * S, (y - h) * S, (x + w) * S, (y + h) * S), fill=color)

    def text(self, text, x, y, size, color="#ffffff", anchor="lm", digits=False):
        self.draw.text((x * S, y * S), text, font=font(size, digits), anchor=anchor, fill=color)


def pine(c, x, y, h, color):
    w = h * 0.185
    c.rect(color, x - w * 0.09, y - h * 0.26, w * 0.18, h * 0.26)
    for k in range(3):
        width = w * (0.55 + 0.23 * k)
        top = y - h * (1 - k * 0.22)
        floor = top + h * 0.43
        c.polygon(color, (x, top), (x + width, floor), (x, floor - 0.045 * h), (x - width, floor))


def landscape():
    rng = random.Random(806)
    w = W + 450
    c = Canvas(Image.new("RGB", (w * S, H * S), "#296985"))
    bands = [(0, (44, 113, 154)), (102, (102, 171, 188)), (176, (255, 192, 150)),
             (259, (255, 222, 152)), (323, (252, 139, 92)), (454, (68, 138, 157))]
    for (top, a), (bottom, b) in zip(bands, bands[1:]):
        for y in range(top, bottom):
            f = (y - top) / (bottom - top)
            c.rect(tuple(round(i + (j - i) * f) for i, j in zip(a, b)), 0, y, w, 1)
    for radius, alpha in [(218, 13), (156, 18), (112, 28), (91, 39), (76, 72)]:
        c.oval((255, 223, 155, alpha), 1090, 188, radius, radius)
    c.oval("#fff3c0", 1090, 188, 63, 63)
    for _ in range(56):
        x, y = rng.uniform(0, w), rng.uniform(12, 207)
        length = rng.uniform(44, 194)
        c.polygon((255, 229, 187, rng.randint(35, 145)), (x, y), (x + length, y - 2),
                  (x + length * 0.75, y + 2), (x + length * 0.45, y + rng.uniform(2, 8)))
    for i in range(9):
        x, y = 826 + rng.randrange(146), 113 + rng.randrange(60)
        c.line("#344d65", 1.3, (x - 5, y - 2), (x, y), (x + 4, y - 4))
    for k, (shade, light, snow) in enumerate([
        ("#c38c8b", "#edb295", "#ffdfb9"), ("#796b83", "#ca8580", "#ffdbbb"),
        ("#4e5670", "#976372", "#e7ac94"),
    ]):
        x = -180
        while x < w + 150:
            h = rng.uniform(90, 198) + 35 * cos((x - 445) * 0.008) - k * 31
            y = 321 - h
            span = rng.uniform(134, 265)
            side = 1 if x < 1050 else -1
            c.polygon(shade, (x, y), (x - span, 324), (x + span, 324))
            c.polygon(light, (x, y), (x + side * span, 324), (x + side * span * 0.3, 324),
                      (x + side * 12, y + h * 0.49), (x + side * 25, y + h * 0.37))
            if h > 120:
                c.polygon(snow, (x, y), (x + span * 0.24, y + h * 0.244),
                          (x + 11, y + h * 0.17), (x - 8, y + h * 0.29),
                          (x - 10, y + h * 0.157), (x - span * 0.215, y + h * 0.215))
            x += rng.randrange(92, 207)
    for k, color in enumerate(["#33536b", "#22485d", "#173b50"]):
        for x in range(0, w, 5):
            y = 285 + 13 * k + 24 * sin(x * 0.011 + k) + 13 * cos(x * 0.021 - k)
            c.rect(color, x, y, 5, 350 - y)
            pine(c, x, y + 5, rng.randrange(6, 23), color)
    for y in range(325, 458):
        c.rect((32, 87, 107, round(105 * (y - 325) / 134)), 0, y, w, 1)
        for _ in range(4):
            x = rng.randrange(w)
            c.line((249, 217, 174, rng.randrange(36, 175)), 0.7, (x, y), (x + rng.randrange(5, 43), y))
    return c.image


def road(c, t):
    bend = sin(t * 0.47) * 0.75 + sin(t * 0.93) * 0.24
    offset = 48 * sin(t * 0.85)
    travel = 42 * t + 9 * sin(t * 1.65)

    def project(z):
        y = 312 + 2070 / z
        x = 640 + 277 * bend * (1 - math.exp(-z / 54)) ** 2 + offset * 6 / z
        return x, y, 4580 / z

    def strip(a, b, left, right, color):
        x, y, w = a
        u, v, r = b
        c.polygon(color, (x + w * left, y), (x + w * right, y),
                  (u + r * right, v + 0.6), (u + r * left, v + 0.6))

    for i in range(130, -1, -1):
        d = int(travel // 4) + 1 + i
        z = d * 4 - travel
        # Clip at the near plane instead of dropping a whole strip when
        # its midpoint passes the camera. Keep the road below the rear tires.
        if z + 4 <= 4.9:
            continue
        a, b = project(z + 4), project(max(z, 4.9))
        x, y, w = b
        c.rect("#426353" if d % 2 else "#3a5b52", 0, a[1], W, y - a[1] + 0.5)
        strip(a, b, -1.27, 1.27, "#e19c69" if d % 2 else "#eba773")
        strip(a, b, -1.09, 1.09, "#fff1d6" if d % 2 else "#ce4e42")
        strip(a, b, -1, 1, "#424653" if d % 2 else "#464a55")
        for k in [-1, 1]:
            strip(a, b, k * 0.945, k * 0.969, "#efe9d7")
            for center in (0.33, 0.66):
                strip(a, b, k * (center - 0.06), k * (center + 0.06), (28, 31, 48, 45))
            if d % 10 == 0:
                strip(a, b, k * 0.18, k * 0.213, "#f7b648")
            if d % 2:
                strip(a, b, k * 0.019, k * 0.027, "#f4c479")
            if 4.9 <= z < 220 and d % 3 == 0:
                px = x + k * w * (1.98 + 0.42 * sin(d * 7.3))
                pine(c, px, y, w * (1.7 + 0.65 * cos(d)), "#123844" if d % 5 else "#1e4c4a")
            if d % 2 == 0:
                c.rect("#192e3b", x + k * w * 1.19 - w * 0.018, y - 0.24 * w, 0.036 * w, 0.24 * w)
                c.rect("#ffbd54", x + k * w * 1.19 - w * 0.022, y - 0.25 * w, w * 0.044, w * 0.052)
            u, v, r = a
            for h, dh, color in [(0.113, 0.055, "#364654"), (0.17, 0.019, "#c0d1cf")]:
                c.polygon(color, (x + k * w * 1.18, y - h * w), (u + k * r * 1.18, v - h * r),
                          (u + k * r * 1.18, v - (h + dh) * r), (x + k * w * 1.18, y - (h + dh) * w))
            if d % 9 == 0:
                fx = x + k * 1.24 * w
                c.line("#193642", 0.014 * w, (fx, y), (fx, y - w))
                c.polygon("#fd6d3b", (fx, y - w), (fx + k * 0.115 * w, y - 0.97 * w),
                          (fx + k * 0.115 * w, y - 0.37 * w), (fx, y - 0.42 * w))
                c.line("#ffefce", 0.04 * w, (fx, y - 0.65 * w), (fx + k * 0.115 * w, y - 0.78 * w))
    return 640 + offset + 33 * bend, bend


def coupe(c, x, t, steer):
    """Layered rear view, with the upper body moving across the axles."""
    y = 532 + 1.5 * cos(t * 24)
    c.oval((11, 18, 29, 128), x + 5, y + 65, 176, 26)
    c.oval((11, 18, 29, 196), x, y + 61, 139, 17)

    def shape(color, *pts):
        c.polygon(color, *((x + u + (v - 60) * steer * 0.093, y + v) for u, v in pts))

    for k in (-1, 1):
        c.rect("#141822", x + k * 106 - 21, y + 16, 42, 54)
        for j in range(4):
            c.rect("#252936", x + k * 106 + j * 9 - 16, y + 52, 3, 15)
        shape("#202532", (k * 83, -29), (k * 135, -36), (k * 136, -25), (k * 96, -20))
    shape("#862d29", (-134, 15), (-96, -52), (92, -52), (134, 15), (126, 53), (-126, 53))
    shape("#f38022", (-132, -11), (-80, -67), (80, -67), (132, -11), (128, 35), (-128, 35))
    shape("#ffce58", (-119, -17), (-79, -67), (80, -67), (119, -17))
    shape("#fff4b3", (-82, -65), (-66, -72), (63, -72), (80, -65))
    shape("#141e30", (-101, -20), (-72, -59), (72, -59), (101, -20))
    shape("#374e67", (-94, -23), (-70, -56), (69, -56), (94, -23))
    shape("#597587", (-87, -27), (-69, -55), (10, -55), (-36, -27))
    for v in (-48, -42, -36, -30):
        shape("#212d43", (-80, v), (80, v), (80, v + 2), (-80, v + 2))
    shape("#ffc24b", (-135, -8), (-100, -20), (100, -20), (135, -8), (121, 37), (-121, 37))
    shape("#ed6120", (-135, -8), (135, -8), (130, 30), (-130, 30))
    shape("#242334", (-126, 2), (126, 2), (119, 25), (-119, 25))
    for k in (-1, 1):
        shape("#231f2e", (k * 86, -13), (k * 86, -37), (k * 95, -37), (k * 100, -13))
        for a in (51, 86):
            shape("#ff3746", (k * a, 6), (k * (a + 31), 6),
                  (k * (a + 29), 20), (k * a, 20))
            c.line("#ffaf61", 2.6, (x + k * (a + 3), y + 10), (x + k * (a + 27), y + 10))
        shape("#7a2f2b", (k * 128, 33), (k * 129, 51), (k * 85, 51), (k * 93, 35))
        c.oval("#9ba2a3", x + k * 100, y + 48, 12, 7)
        c.oval("#19202c", x + k * 100, y + 48, 9, 5)
    shape("#172132", (-139, -35), (-131, -43), (131, -43), (139, -35), (131, -30), (-131, -30))
    shape("#ffbd3f", (-139, -38), (-131, -44), (131, -44), (139, -38))
    shape("#171e2c", (-93, 37), (93, 37), (80, 58), (-80, 58))
    for u in range(-69, 74, 23):
        c.rect("#363945", x + u, y + 40, 4, 18)
    c.rect("#ffefd3", x - 29, y + 20, 58, 15)
    c.text("SR  07", x, y + 27, 11, "#242537", "mm", True)


def hud(c, t):
    dark, yellow = (11, 27, 43, 201), "#ffcd61"
    passed = sum(t >= gate for gate in GATES)
    c.polygon(dark, (0, 35), (255, 35), (244, 87), (0, 87))
    c.polygon(yellow, (37, 32), (96, 32), (84, 90), (25, 90))
    c.text("07", 60, 61, 29, "#192639", "mm", True)
    c.text("SUMMIT RUN", 107, 52, 18)
    c.text("RIDGE STAGE", 107, 74, 12, "#a5dbe1")
    c.polygon(dark, (1041, 35), (1280, 35), (1280, 87), (1030, 87))
    c.text("GATES", 1060, 61, 14, yellow)
    c.text(f"{passed:02} / 06", 1240, 61, 26, anchor="rm", digits=True)
    c.line((22, 39, 55, 157), 5, (395, 51), (885, 51))
    c.line(yellow, 5, (395, 51), (395 + 490 * t / SECONDS, 51))
    for gate in GATES:
        x = 395 + 490 * gate / SECONDS
        c.polygon("#fff4d3" if gate <= t else "#305366", (x - 7, 51), (x, 44), (x + 7, 51), (x, 58))
    speed = round(151 + 53 * cos(1.65 * t))
    c.polygon(dark, (1005, 597), (1280, 597), (1280, 682), (987, 682))
    c.text(str(speed), 1144, 634, 53, anchor="rm", digits=True)
    c.text("KM/H", 1160, 645, 17, yellow)
    for i in range(22):
        color = (yellow if i < 17 else "#fc623b") if i * 9 < speed else "#45596c"
        x = 1013 + 10.6 * i
        c.polygon(color, (x, 674), (x + 2, 666), (x + 10, 666), (x + 8, 674))
    c.polygon(dark, (0, 620), (210, 620), (199, 676), (0, 676))
    c.text(f"00:{int(t):02}.{int(t * 100) % 100:02}", 31, 648, 30, anchor="lm", digits=True)
    if passed and t - GATES[passed - 1] < 2.35:
        c.polygon(dark, (384, 99), (910, 99), (894, 164), (368, 164))
        c.line(yellow, 4, (368, 164), (893, 164))
        c.text("CHECKPOINT REACHED" if passed < 6 else "STAGE COMPLETE", 640, 131, 33, anchor="mm")


def frame(bg, t):
    dx = round(225 + 112 * sin(t * 0.47) + 49 * sin(t * 0.93))
    c = Canvas(bg.crop((dx * S, 0, (dx + W) * S, H * S)))
    x, bend = road(c, t)
    coupe(c, x, t, bend)
    hud(c, t)
    return c.image.resize((W, H), Image.Resampling.LANCZOS)


def render(path: Path, at: float | None):
    if path.exists():
        raise FileExistsError(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    bg = landscape()
    if at is not None:
        frame(bg, at).save(path, format="PNG")
        return
    # Rise and fall with road speed; positive control chimes every eight seconds.
    audio = "0.035*sin(2*PI*90*t+60*sin(1.65*t))+0.012*sin(2*PI*180*t+120*sin(1.65*t))"
    for gate in GATES:
        u = f"(t-{gate})"
        audio += f"+if(between(t,{gate},{gate + 0.68}),0.42*sin(2*PI*({690 + gate * 3}*{u}+170*{u}*{u}))*sin(PI*{u}/0.68),0)"
    command = [
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-n",
        "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(FPS), "-i", "pipe:0",
        "-f", "lavfi", "-i", f"aevalsrc='{audio}':s=48000:d={SECONDS}",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "17", "-threads", "4", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", str(path),
    ]
    with subprocess.Popen(command, stdin=subprocess.PIPE) as encoder:
        assert encoder.stdin
        for i in range(FPS * SECONDS):
            encoder.stdin.write(frame(bg, i / FPS).tobytes())
    if encoder.returncode:
        raise SystemExit(f"FFmpeg failed ({encoder.returncode})")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--at", type=float, help="Render a PNG at this time instead of a movie")
    args = parser.parse_args()
    if args.at is not None and not 0 <= args.at < SECONDS:
        parser.error(f"Choose a time between 0 and {SECONDS} seconds.")
    render(args.output, args.at)
