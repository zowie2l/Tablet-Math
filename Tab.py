"""Elementary maths quiz for a Raspberry Pi touchscreen  -  "Galaxy" edition.

The USB IR overlay is expected to behave as a standard touchscreen/mouse:
touches on the writing pad draw strokes. Handwriting is read by a built-in
digit reader (pure Python, no Tesseract needed), so it is quick and copes
with messy numbers. You can also just type digits on a keyboard: they appear
in the same answer pad. Press S (or tap Start) to begin.

On Raspberry Pi OS, install everything with:
sudo apt install python3-tk espeak-ng alsa-utils python3-gpiozero python3-lgpio

Physical push button modules (3 pins: VCC, GND, OUT/S). Pins 1-26 stay free
for the LCD, so the modules get 3.3V from two spare GPIO pins:
  START module:  OUT -> pin 29 (GPIO5)   GND -> pin 30   VCC -> pin 32 (GPIO12)
  HINT  module:  OUT -> pin 31 (GPIO6)   GND -> pin 34   VCC -> pin 33 (GPIO13)
The app checks at start-up whether each module reads HIGH or LOW when pressed,
so do not hold the buttons while it starts. Test them with: python3 button_test.py
Change the *_PIN settings below if you wire them differently.
Keyboard: S = start, H = hint, Q = quit, 0-9 = type an answer,
Enter = check, Backspace = undo (on an empty pad it goes back to the start).
The quiz clock pauses while an answer is being read and checked, and starts
again when the next question (or the retry) appears.

Design notes
- Night-sky world with twinkling stars and floating number bubbles.
- "Zip", a friendly mascot whose eyes follow your finger and who reacts to
  right and wrong answers.
- Every operation has its own colour (+ mint, - orange, x grape, / sky).
- A rocket flies along the top bar towards a planet as you answer correctly.
- Confetti on right answers, a gentle shake on wrong ones.
- Big pill buttons that press down, made for fingers.
- No emoji are used, because Tk on Linux can crash on colour emoji fonts.
  If a rounded font such as Fredoka, Quicksand or Comic Neue is installed it
  is picked up automatically; otherwise DejaVu Sans is used.
"""

from __future__ import annotations

import datetime
import hashlib
import json
import math
import os
import queue
import random
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
import tkinter.font as tkfont
from typing import Callable


try:  # reads the IR frame's raw touches, for the two-finger swipe (Linux / Pi)
    import evdev
except ImportError:
    evdev = None

try:
    from gpiozero import Button as GPIOButton
    from gpiozero import DigitalInputDevice, DigitalOutputDevice
except ImportError:  # not on a Raspberry Pi, or gpiozero not installed
    GPIOButton = None
    DigitalInputDevice = None
    DigitalOutputDevice = None

# BCM GPIO numbers for the two physical buttons (each wired to GND).
START_PIN = 5          # module OUT, physical pin 29
HINT_PIN = 6           # module OUT, physical pin 31
START_POWER_PIN = 12   # module VCC, physical pin 32 (kept at 3.3V)
HINT_POWER_PIN = 13    # module VCC, physical pin 33 (kept at 3.3V)
# "auto" detects the module type; use "low" or "high" to force what a press reads.
BUTTON_PRESSED_LEVEL = "auto"
# Optional third CLEAR button. There are still free pins after the LCD:
#   CLEAR module:  OUT -> pin 37 (GPIO26)   GND -> pin 39   VCC -> pin 35 (GPIO19)
# Then set CLEAR_PIN = 26 and CLEAR_POWER_PIN = 19. None = no clear button.
CLEAR_PIN = None
CLEAR_POWER_PIN = None

# Two-finger swipe down on the answer screen clears the writing.
#   Raspberry Pi: reads the IR frame directly (needs: sudo apt install python3-evdev).
#   Windows laptop: reads the IR frame directly too (nothing to install).
#   A two-finger swipe on a laptop touchpad (or the mouse wheel) also clears.
SWIPE_CLEAR = True
SWIPE_DISTANCE = 0.10   # how far both fingers must move, as a share of the frame

# Scribble to erase: scratch back and forth over the writing to clear the pad.
# Works with one finger (IR frame, Pi, laptop mouse). A scribble needs at least
# SCRIBBLE_TURNS quick back-and-forth turns in one stroke; no digit has that many.
SCRIBBLE_ERASE = True
SCRIBBLE_TURNS = 5

# Writing on the glass with a marker: after a CORRECT answer the child's writing
# stays on the pad (faded) for the next question, just like the ink on the glass.
# Scribbling over it (e.g. with the marker's brush end) erases it in the game too.
# It is never read as part of the new answer. False = clear it automatically.
KEEP_CORRECT_INK = True

# Marker / thin pen on the IR frame: a thin tip keeps slipping in and out of the
# frame's light beams, so one line arrives as many tiny touches. A new touch that
# starts within STITCH_MS of the last lift, close to where it ended, is joined
# onto the same line. STITCH_MS = 0 turns this off.
STITCH_MS = 200
STITCH_DISTANCE = 0.15   # how close, as a share of the answer pad's height

# Light mode keeps the same design but with calmer animation, so it runs
# smoothly on a Raspberry Pi. "auto" = on for a Raspberry Pi, off elsewhere.
LITE_MODE = "auto"


def _running_on_pi() -> bool:
    try:
        with open("/proc/device-tree/model", encoding="utf-8", errors="ignore") as f:
            return "raspberry pi" in f.read().lower()
    except OSError:
        return False


LITE = _running_on_pi() if LITE_MODE == "auto" else bool(LITE_MODE)

# Voice. Speech is made into a small sound file first and played with aplay:
# it starts faster and plays more smoothly than espeak-ng opening the speaker
# itself, and phrases that repeat are made only once.
VOICE_SPEED = 145   # words per minute
VOICE_NAME = ""     # "" = default. Try "en-us", "en+f3" (female), or "mb-us1" (MBROLA)
VOICE_CACHE = os.path.join(tempfile.gettempdir(), "mathquiz_voice")
WINDOWS_VOICE = "windows-voice"   # marker: use the voice built into Windows
WINSOUND = "winsound"             # marker: play sound with Python's winsound
TICK_MS = 50 if LITE else 40          # main animation frame time (20 / 25 per second)
CONFETTI_MS = 50 if LITE else 33
CONFETTI_SHARE = 0.35 if LITE else 1.0


# Handwriting help. When a messy digit could be the right answer or something
# else, and the right answer is a very close second choice, it is accepted.
# It is OFF now: the "?" box shows what is being read live while the child
# writes, and Check uses exactly that number, so what you see is what counts.
LENIENT_READING = False
LENIENT_MARGIN = 1.10   # 1.0 = never help; bigger = more forgiving

QUESTION_COUNT = 10
STAR_COUNT = 10
MAX_NUMBER = 100  # no number in a question or answer goes above this
BASE_WIDTH, BASE_HEIGHT = 800, 480

# Record board: after the 10th question the player types a name, and the
# result is kept in a small file in the user's own folder (not in the code
# folder, so updates from GitHub never wipe it).
NAME_MAX = 12            # letters in a name
NAME_READ_DELAY_MS = 900 # pen up this long = the letter is finished
RECORDS_SHOWN = 10       # rows on the record board
RECORDS_KEPT = 200       # results kept in the file
KEYBOARD_ROWS = ("ABCDEFGHI", "JKLMNOPQR", "STUVWXYZ")


def records_path() -> str:
    """Windows: %APPDATA%\\TabletMath\\records.json
    Pi / Linux: ~/.local/share/tablet-math/records.json"""
    if sys.platform == "win32":
        base = os.environ.get("APPDATA") or os.path.expanduser("~")
        return os.path.join(base, "TabletMath", "records.json")
    base = os.environ.get("XDG_DATA_HOME") or os.path.join(
        os.path.expanduser("~"), ".local", "share")
    return os.path.join(base, "tablet-math", "records.json")


def load_records() -> tuple[list[dict], str]:
    """Returns (records, last name typed)."""
    try:
        with open(records_path(), encoding="utf-8") as file:
            data = json.load(file)
    except (OSError, ValueError):
        return [], ""
    if not isinstance(data, dict):
        return [], ""
    records = [r for r in data.get("records", [])
               if isinstance(r, dict) and isinstance(r.get("name"), str)
               and isinstance(r.get("seconds"), (int, float))]
    last = data.get("last_name", "")
    return sort_records(records), last if isinstance(last, str) else ""


def sort_records(records: list[dict]) -> list[dict]:
    """Fastest first; fewer mistakes wins a tie, then whoever did it first."""
    return sorted(records, key=lambda r: (r.get("seconds", 0), r.get("mistakes", 0),
                                          r.get("when", "")))


def save_records(records: list[dict], last_name: str) -> bool:
    path = records_path()
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        temp = path + ".tmp"
        with open(temp, "w", encoding="utf-8") as file:
            json.dump({"records": records[:RECORDS_KEPT], "last_name": last_name},
                      file, indent=1)
        os.replace(temp, path)
        return True
    except OSError as error:
        print(f"Could not save the record board: {error}", file=sys.stderr)
        return False

COLORS = {
    "background": "#0B1026",
    "panel": "#151B3B",
    "panel_light": "#252E63",
    "text": "#FFFFFF",
    "muted": "#A9B4E0",
    "yellow": "#FFD23F",
    "green": "#2EE6A8",
    "red": "#FF5D73",
    "blue": "#4CC9F0",
    "purple": "#9B5DE5",
    "pink": "#F15BB5",
    "orange": "#FF9F1C",
    "ink": "#2B2A7A",
    "paper": "#F6F8FF",
    "paper_line": "#C9D0F0",
}
SKY_TOP = "#080C20"
SKY_BOTTOM = "#2D1B69"
CONFETTI = (
    COLORS["yellow"], COLORS["green"], COLORS["red"],
    COLORS["blue"], COLORS["purple"], COLORS["pink"], COLORS["orange"],
)
OP_COLORS = {
    "+": COLORS["green"],
    "−": COLORS["orange"],
    "×": COLORS["purple"],
    "÷": COLORS["blue"],
}
FONT_CHOICES = (
    "Fredoka", "Fredoka One", "Baloo 2", "Quicksand", "Nunito",
    "Comic Neue", "DejaVu Sans", "Liberation Sans",
)

# Difficulty by question number: 1-3 easy, 4-6 medium, 7-8 hard, 9-10 very hard.
# add/sub/mul: (low, high) range for both numbers.  mul_b: range of the second
# factor.  div: (divisor range, answer range).
LEVELS = (
    (3, "Easy", COLORS["green"],
     {"add": (5, 30), "sub": (5, 30), "mul": ((2, 8), (2, 8)), "div": ((2, 8), (2, 8))}),
    (6, "Medium", COLORS["blue"],
     {"add": (20, 80), "sub": (20, 99), "mul": ((4, 12), (4, 12)), "div": ((3, 12), (3, 12))}),
    (8, "Hard", COLORS["orange"],
     {"add": (40, 99), "sub": (50, 100), "mul": ((6, 15), (6, 12)), "div": ((6, 12), (6, 12))}),
    (10, "Very hard", COLORS["red"],
     {"add": (30, 99), "sub": (60, 100), "mul": ((7, 14), (7, 12)), "div": ((7, 12), (7, 12))}),
)

OPERATIONS = {
    "Addition": "+",
    "Subtraction": "−",
    "Multiplication": "×",
    "Division": "÷",
}

CORRECT_MESSAGES = (
    "Correct! Brilliant work!",
    "Yes! You nailed it!",
    "Awesome! That's right!",
    "Boom! Spot on!",
)


# --------------------------------------------------------------------------
# Small drawing helpers
# --------------------------------------------------------------------------
def mix(color_a: str, color_b: str, amount: float) -> str:
    """Blend two #RRGGBB colours. amount=0 gives color_a, 1 gives color_b."""
    a = [int(color_a[i:i + 2], 16) for i in (1, 3, 5)]
    b = [int(color_b[i:i + 2], 16) for i in (1, 3, 5)]
    return "#" + "".join(
        f"{int(x + (y - x) * amount):02x}" for x, y in zip(a, b)
    )


def round_rect(
    canvas: tk.Canvas,
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    radius: float,
    **options: object,
) -> int:
    radius = max(0.0, min(radius, (x2 - x1) / 2, (y2 - y1) / 2))
    points = [
        x1 + radius, y1, x2 - radius, y1, x2, y1, x2, y1 + radius,
        x2, y2 - radius, x2, y2, x2 - radius, y2, x1 + radius, y2,
        x1, y2, x1, y2 - radius, x1, y1 + radius, x1, y1,
    ]
    return canvas.create_polygon(points, smooth=True, **options)


# Loading a font is slow (very slow on a Pi), so every font and every text
# width is made once and then reused.
_FONTS: dict[tuple[str, int, str], tkfont.Font] = {}
_WIDTHS: dict[tuple[str, int, str], int] = {}


def get_font(family: str, px: int, weight: str = "bold") -> tkfont.Font:
    key = (family, int(px), weight)
    font = _FONTS.get(key)
    if font is None:
        font = _FONTS[key] = tkfont.Font(family=family, size=-int(px), weight=weight)
    return font


def text_width(family: str, px: int, text: str) -> int:
    key = (family, int(px), text)
    width = _WIDTHS.get(key)
    if width is None:
        width = _WIDTHS[key] = get_font(family, px).measure(text)
    return width


def star_points(cx: float, cy: float, outer: float, inner: float) -> list[float]:
    points: list[float] = []
    for index in range(10):
        angle = math.pi / 5 * index - math.pi / 2
        radius = outer if index % 2 == 0 else inner
        points += [cx + math.cos(angle) * radius, cy + math.sin(angle) * radius]
    return points


# --------------------------------------------------------------------------
# Sky: gradient + twinkling stars
# --------------------------------------------------------------------------
class Sky:
    def __init__(self, canvas: tk.Canvas, star_count: int = 55) -> None:
        self.canvas = canvas
        self.star_count = 28 if LITE else star_count
        self.stars: list[list[float]] = []  # item, x, y, speed
        self.size = (0, 0)

    def resize(self, width: int, height: int) -> None:
        if width < 20 or height < 20 or (width, height) == self.size:
            return
        self.size = (width, height)
        canvas = self.canvas
        canvas.delete("sky")
        bands = 26
        for index in range(bands):
            canvas.create_rectangle(
                0,
                height * index / bands,
                width,
                height * (index + 1) / bands + 1,
                fill=mix(SKY_TOP, SKY_BOTTOM, index / (bands - 1)),
                outline="",
                tags="sky",
            )
        # A big ringed planet and a small moon for depth.
        px, py, pr = width * 0.9, height * 1.02, height * 0.34
        canvas.create_oval(px - pr, py - pr, px + pr, py + pr,
                           fill="#5B3FB5", outline="", tags="sky")
        canvas.create_oval(px - pr * 0.78, py - pr * 0.95, px + pr * 0.1, py - pr * 0.1,
                           fill="#6F52CC", outline="", tags="sky")
        canvas.create_arc(px - pr * 1.6, py - pr * 0.45, px + pr * 1.6, py + pr * 0.45,
                          start=8, extent=164, style="arc",
                          outline=COLORS["yellow"], width=4, tags="sky")
        mx, my, mr = width * 0.1, height * 0.16, height * 0.05
        canvas.create_oval(mx - mr, my - mr, mx + mr, my + mr,
                           fill="#E8ECFF", outline="", tags="sky")
        canvas.create_oval(mx - mr * 0.1, my - mr * 0.7, mx + mr * 0.5, my - mr * 0.1,
                           fill="#C9D0F0", outline="", tags="sky")
        canvas.tag_lower("sky")
        canvas.delete("star")
        self.stars = []
        for _ in range(self.star_count):
            x = random.uniform(0, width)
            y = random.uniform(0, height)
            radius = random.choice((1, 1, 1.5, 2))
            item = canvas.create_oval(
                x - radius, y - radius, x + radius, y + radius,
                fill=random.choice(("#FFFFFF", "#BFD0FF", "#FFE9A8")),
                outline="", tags="star",
            )
            self.stars.append([item, x, y, random.uniform(0.05, 0.3), radius])
        canvas.tag_raise("star", "sky")

    def step(self) -> None:
        width, height = self.size
        if not self.stars or LITE:
            # Moving stars all over the screen forces Tk to repaint the whole
            # window every frame, which is what makes a Pi lag.
            return
        for star in random.sample(self.stars, min(6, len(self.stars))):
            shade = random.choice(("#FFFFFF", "#6D79B8", "#BFD0FF", "#3B4585"))
            self.canvas.itemconfigure(int(star[0]), fill=shade)
        for star in self.stars:
            star[2] -= star[3]
            if star[2] < -4:
                star[1] = random.uniform(0, width)
                star[2] = height + 4
            radius = star[4]
            self.canvas.coords(
                int(star[0]), star[1] - radius, star[2] - radius,
                star[1] + radius, star[2] + radius,
            )


# --------------------------------------------------------------------------
# Confetti
# --------------------------------------------------------------------------
class Confetti:
    def __init__(self, canvas: tk.Canvas, root: tk.Misc) -> None:
        self.canvas = canvas
        self.root = root
        self.parts: list[list[float]] = []  # item, x, y, vx, vy, size, life
        self.job: str | None = None

    def burst(self, x: float, y: float, count: int = 36, power: float = 9.0) -> None:
        for _ in range(max(6, int(count * CONFETTI_SHARE))):
            angle = random.uniform(math.pi * 1.05, math.pi * 1.95)
            speed = random.uniform(power * 0.35, power)
            self._spawn(x, y, math.cos(angle) * speed, math.sin(angle) * speed,
                        random.randint(35, 55))
        self._start()

    def rain(self, width: float, count: int = 70) -> None:
        for _ in range(max(10, int(count * CONFETTI_SHARE))):
            self._spawn(random.uniform(0, width), random.uniform(-260, -10),
                        random.uniform(-0.8, 0.8), random.uniform(1.5, 4.0), 140)
        self._start()

    def _spawn(self, x: float, y: float, vx: float, vy: float, life: int) -> None:
        size = random.uniform(4, 8)
        color = random.choice(CONFETTI)
        if random.random() < 0.5:
            item = self.canvas.create_rectangle(
                x, y, x + size, y + size * 0.6, fill=color, outline="", tags="confetti")
        else:
            item = self.canvas.create_oval(
                x, y, x + size, y + size, fill=color, outline="", tags="confetti")
        self.parts.append([item, x, y, vx, vy, size, life])

    def _start(self) -> None:
        if self.job is None:
            self.job = self.root.after(CONFETTI_MS, self._tick)

    def _tick(self) -> None:
        self.job = None
        alive: list[list[float]] = []
        for part in self.parts:
            item, x, y, vx, vy, size, life = part
            k = CONFETTI_MS / 33
            vy += 0.35 * k
            vx *= 0.985
            x += vx * k
            y += vy * k
            life -= k
            if life <= 0:
                self.canvas.delete(int(item))
                continue
            self.canvas.coords(int(item), x, y, x + size, y + size * 0.6)
            alive.append([item, x, y, vx, vy, size, life])
        self.parts = alive
        if self.parts:
            self.job = self.root.after(CONFETTI_MS, self._tick)

    def clear(self) -> None:
        if self.job is not None:
            self.root.after_cancel(self.job)
            self.job = None
        self.canvas.delete("confetti")
        self.parts = []


# --------------------------------------------------------------------------
# Zip, the mascot
# --------------------------------------------------------------------------
class Mascot:
    """A round yellow helper drawn directly on any canvas."""

    BODY = "#FFD23F"
    BODY_DARK = "#E3A91A"
    DARK = "#1B1B3A"

    def __init__(self, canvas: tk.Canvas, cx: float, cy: float, radius: float,
                 tag: str) -> None:
        self.canvas = canvas
        self.cx, self.cy, self.r = cx, cy, radius
        self.tag = tag
        self.mood = "happy"
        self.blinking = False
        self.look = (0.0, 0.0)
        self.pupils: list[int] = []
        self.draw()

    def place(self, cx: float, cy: float, radius: float | None = None) -> None:
        changed = radius is not None and abs(radius - self.r) > 0.5
        if changed:
            self.r = float(radius)
            self.cx, self.cy = cx, cy
            self.draw()
        else:
            self.canvas.move(self.tag, cx - self.cx, cy - self.cy)
            self.cx, self.cy = cx, cy

    def set_mood(self, mood: str) -> None:
        if mood != self.mood:
            self.mood = mood
            self.draw()

    def blink(self, closed: bool) -> None:
        if closed != self.blinking and self.mood in {"happy", "think", "oops"}:
            self.blinking = closed
            self.draw()
        elif not closed:
            self.blinking = False

    def look_towards(self, dx: float, dy: float) -> None:
        distance = math.hypot(dx, dy) or 1.0
        reach = min(1.0, distance / 220)
        self.look = (dx / distance * reach, dy / distance * reach)
        self._place_pupils()

    def _place_pupils(self) -> None:
        if len(self.pupils) != 2:
            return
        r = self.r
        pr = r * 0.13
        for index, side in enumerate((-1, 1)):
            ex = self.cx + side * r * 0.36
            ey = self.cy - r * 0.08
            px = ex + self.look[0] * r * 0.1
            py = ey + self.look[1] * r * 0.1
            self.canvas.coords(self.pupils[index], px - pr, py - pr, px + pr, py + pr)

    def draw(self) -> None:
        c, r, cx, cy, tag = self.canvas, self.r, self.cx, self.cy, self.tag
        c.delete(tag)
        self.pupils = []
        t = (tag,)
        # antennae
        for side, color in ((-1, COLORS["red"]), (1, COLORS["green"])):
            c.create_line(cx + side * r * 0.3, cy - r * 0.86,
                          cx + side * r * 0.55, cy - r * 1.32,
                          fill=self.BODY_DARK, width=max(2, r * 0.06), tags=t)
            c.create_oval(cx + side * r * 0.55 - r * 0.13, cy - r * 1.32 - r * 0.13,
                          cx + side * r * 0.55 + r * 0.13, cy - r * 1.32 + r * 0.13,
                          fill=color, outline="", tags=t)
        # feet
        for side in (-1, 1):
            c.create_oval(cx + side * r * 0.42 - r * 0.24, cy + r * 0.84,
                          cx + side * r * 0.42 + r * 0.24, cy + r * 1.1,
                          fill=COLORS["orange"], outline="", tags=t)
        # body and shine
        c.create_oval(cx - r, cy - r, cx + r, cy + r,
                      fill=self.BODY, outline=self.BODY_DARK, width=max(2, r * 0.05),
                      tags=t)
        c.create_oval(cx - r * 0.7, cy - r * 0.78, cx - r * 0.25, cy - r * 0.45,
                      fill="#FFE98A", outline="", tags=t)
        # cheeks
        for side in (-1, 1):
            c.create_oval(cx + side * r * 0.62 - r * 0.17, cy + r * 0.2,
                          cx + side * r * 0.62 + r * 0.17, cy + r * 0.42,
                          fill="#FF8FAB", outline="", tags=t)
        self._draw_eyes(t)
        self._draw_mouth(t)
        if self.mood == "oops":
            c.create_oval(cx + r * 0.72, cy - r * 0.62, cx + r * 0.92, cy - r * 0.2,
                          fill=COLORS["blue"], outline="", tags=t)

    def _draw_eyes(self, t: tuple[str, ...]) -> None:
        c, r, cx, cy = self.canvas, self.r, self.cx, self.cy
        happy_eyes = self.mood == "cheer" or self.blinking
        for side in (-1, 1):
            ex, ey = cx + side * r * 0.36, cy - r * 0.08
            er = r * 0.24
            if happy_eyes:
                c.create_arc(ex - er, ey - er * 0.6, ex + er, ey + er * 1.2,
                             start=20, extent=140, style="arc",
                             outline=self.DARK, width=max(2, r * 0.07), tags=t)
            else:
                c.create_oval(ex - er, ey - er, ex + er, ey + er,
                              fill="#FFFFFF", outline=self.DARK,
                              width=max(1, r * 0.03), tags=t)
                pr = r * 0.13
                self.pupils.append(
                    c.create_oval(ex - pr, ey - pr, ex + pr, ey + pr,
                                  fill=self.DARK, outline="", tags=t))
        if self.mood == "think":
            self.look = (0.5, -0.6)
        elif self.mood == "oops":
            self.look = (0.0, 0.5)
        elif self.mood == "cheer":
            self.look = (0.0, 0.0)
        self._place_pupils()

    def _draw_mouth(self, t: tuple[str, ...]) -> None:
        c, r, cx, cy = self.canvas, self.r, self.cx, self.cy
        width = max(2, r * 0.07)
        if self.mood == "cheer":
            c.create_arc(cx - r * 0.34, cy + r * 0.08, cx + r * 0.34, cy + r * 0.62,
                         start=180, extent=180, style="chord",
                         fill=self.DARK, outline=self.DARK, tags=t)
            c.create_oval(cx - r * 0.14, cy + r * 0.38, cx + r * 0.14, cy + r * 0.6,
                          fill="#FF6F91", outline="", tags=t)
            c.create_rectangle(cx - r * 0.34, cy + r * 0.08, cx + r * 0.34, cy + r * 0.2,
                               fill=self.DARK, outline="", tags=t)
        elif self.mood == "oops":
            c.create_arc(cx - r * 0.2, cy + r * 0.42, cx + r * 0.2, cy + r * 0.72,
                         start=30, extent=120, style="arc",
                         outline=self.DARK, width=width, tags=t)
        elif self.mood == "think":
            c.create_oval(cx - r * 0.08, cy + r * 0.34, cx + r * 0.1, cy + r * 0.54,
                          fill=self.DARK, outline="", tags=t)
        else:
            c.create_arc(cx - r * 0.3, cy + r * 0.12, cx + r * 0.3, cy + r * 0.58,
                         start=210, extent=120, style="arc",
                         outline=self.DARK, width=width, tags=t)


# --------------------------------------------------------------------------
# Pill button that presses down like a real key
# --------------------------------------------------------------------------
class PillButton(tk.Canvas):
    def __init__(self, parent: tk.Widget, text: str, command: Callable[[], None],
                 color: str, family: str, surface: str,
                 text_color: str = COLORS["background"]) -> None:
        super().__init__(parent, bg=surface, highlightthickness=0, bd=0,
                         takefocus=False, cursor="hand2")
        self.label = text
        self.command = command
        self.color = color
        self.text_color = text_color
        self.family = family
        self.px = 20
        self.pad = 22
        self.height_px = 52
        self.pressed = False
        self.depth = 3
        self.min_width = 0
        self.bind("<ButtonPress-1>", self._press)
        self.bind("<ButtonRelease-1>", self._release)
        self.redraw()

    def resize(self, font_px: int, height_px: int, min_width: int = 0) -> None:
        self.px, self.height_px = font_px, height_px
        self.pad = int(height_px * 0.5)
        self.min_width = min_width
        self.redraw()

    def natural_width(self, font_px: int, height_px: int) -> int:
        return text_width(self.family, font_px, self.label) + int(height_px * 0.5) * 2

    def redraw(self) -> None:
        font = get_font(self.family, self.px)
        width = max(self.min_width,
                    text_width(self.family, self.px, self.label) + self.pad * 2)
        depth = max(3, int(self.height_px * 0.08))
        self.depth = depth
        height = self.height_px
        self.configure(width=width, height=height + depth)
        self.delete("all")
        offset = depth if self.pressed else 0
        round_rect(self, 1, depth, width - 1, height + depth - 1, height / 2,
                   fill=mix(self.color, "#000000", 0.38), outline="")
        round_rect(self, 1, offset, width - 1, height - 1 + offset,
                   height / 2, fill=self.color, outline="", tags="face")
        round_rect(self, 8, offset + 3, width - 8, offset + height * 0.42,
                   height / 4, fill=mix(self.color, "#FFFFFF", 0.28), outline="", tags="face")
        self.create_text(width / 2, height / 2 + offset, text=self.label,
                         font=font, fill=self.text_color, tags="face")

    def _press(self, _event: tk.Event) -> None:
        if not self.pressed:
            self.pressed = True
            self.move("face", 0, self.depth)  # just slide the top down

    def _release(self, event: tk.Event) -> None:
        was_pressed = self.pressed
        if was_pressed:
            self.pressed = False
            self.move("face", 0, -self.depth)
        if was_pressed and 0 <= event.x <= self.winfo_width() and 0 <= event.y <= self.winfo_height():
            self.command()


# --------------------------------------------------------------------------
# Handwriting reader
# --------------------------------------------------------------------------
# Digits are read straight from the finger strokes with a "$P point-cloud"
# matcher: every digit the child draws is compared with a set of example
# digits drawn in several styles (open and closed 4, 1 with or without a flag,
# two-stroke 5, crossed 7 ...). It does not care about stroke order, direction
# or size, so it copes well with messy writing. It is pure Python, so it needs
# no Tesseract, and it reads a number in a fraction of a second.

def _arc(cx: float, cy: float, rx: float, ry: float, start: float, end: float,
         steps: int = 14) -> list[tuple[float, float]]:
    """Points along an ellipse. Angles in degrees; 0 = right, 90 = bottom."""
    return [
        (cx + rx * math.cos(math.radians(start + (end - start) * i / steps)),
         cy + ry * math.sin(math.radians(start + (end - start) * i / steps)))
        for i in range(steps + 1)
    ]


def _digit_examples() -> list[tuple[int, list[list[tuple[float, float]]]]]:
    """Example digits in a 60 x 100 box (y grows downwards)."""
    ex: list[tuple[int, list[list[tuple[float, float]]]]] = []
    # 0
    ex.append((0, [_arc(30, 50, 28, 49, -90, 270, 20)]))
    ex.append((0, [_arc(30, 50, 20, 49, -100, 250, 20)]))
    ex.append((0, [_arc(30, 50, 30, 42, -70, 290, 20)]))
    # 1
    ex.append((1, [[(30, 0), (30, 100)]]))
    ex.append((1, [[(14, 22), (32, 0), (32, 100)]]))
    ex.append((1, [[(14, 22), (32, 0), (32, 100)], [(12, 100), (52, 100)]]))
    ex.append((1, [[(16, 18), (32, 0)], [(32, 0), (32, 100)]]))
    # 2
    ex.append((2, [_arc(30, 28, 26, 26, 200, 380) + [(4, 100), (58, 100)]]))
    ex.append((2, [_arc(30, 30, 27, 30, 190, 360) + [(50, 58), (4, 100), (58, 98)]]))
    ex.append((2, [_arc(30, 26, 24, 24, 210, 390) + [(10, 88), (4, 100), (20, 92),
                                                       (40, 96), (58, 100)]]))
    # 3
    ex.append((3, [_arc(28, 26, 24, 24, 200, 450) + _arc(28, 74, 28, 26, 270, 520)]))
    ex.append((3, [[(4, 0), (56, 0), (24, 40)] + _arc(28, 70, 28, 30, 250, 520)]))
    ex.append((3, [_arc(28, 25, 26, 25, 190, 440) + _arc(28, 74, 30, 26, 280, 510)]))
    # 4
    ex.append((4, [[(40, 0), (2, 68), (60, 68)], [(44, 30), (44, 100)]]))
    ex.append((4, [[(40, 0), (2, 68), (60, 68)], [(44, 0), (44, 100)]]))
    ex.append((4, [[(8, 0), (4, 60), (60, 60)], [(46, 0), (46, 100)]]))
    ex.append((4, [[(44, 100), (44, 0), (2, 68), (60, 68)]]))
    ex.append((4, [[(10, 0), (6, 56), (50, 56)], [(48, 10), (48, 100)]]))
    # 5
    belly = _arc(28, 70, 28, 30, 235, 500)
    ex.append((5, [[(10, 0), (10, 46)] + belly, [(10, 0), (56, 0)]]))
    ex.append((5, [[(56, 0), (10, 0), (10, 46)] + belly]))
    ex.append((5, [[(12, 2), (8, 44)] + _arc(28, 68, 26, 30, 230, 480),
                   [(14, 0), (54, 4)]]))
    # 6
    ex.append((6, [[(52, 4), (30, 8), (14, 24), (6, 50), (8, 76), (20, 96), (36, 100),
                    (52, 90), (58, 72), (50, 56), (32, 50), (14, 58), (7, 72)]]))
    ex.append((6, [[(46, 0), (24, 20), (8, 50), (6, 76)] + _arc(32, 76, 26, 24, 180, 540)]))
    ex.append((6, [[(56, 10), (38, 0), (16, 12), (6, 40), (6, 70)]
                   + _arc(30, 76, 24, 24, 180, 520)]))
    # 7
    ex.append((7, [[(4, 2), (56, 2), (22, 100)]]))
    ex.append((7, [[(4, 2), (56, 2), (22, 100)], [(16, 52), (50, 52)]]))
    ex.append((7, [[(4, 12), (4, 2), (56, 2), (40, 40), (30, 100)]]))
    ex.append((7, [[(4, 2), (56, 2)], [(56, 2), (30, 60), (24, 100)]]))
    # 8
    ex.append((8, [[(50, 14), (30, 2), (10, 12), (12, 32), (30, 48), (50, 62), (54, 84),
                    (32, 100), (8, 88), (8, 68), (30, 48), (48, 32), (50, 14)]]))
    ex.append((8, [_arc(30, 24, 22, 23, -90, 270, 16), _arc(30, 74, 27, 26, -90, 270, 16)]))
    ex.append((8, [[(10, 14), (30, 2), (50, 14), (48, 32), (30, 48), (10, 62), (6, 84),
                    (28, 100), (52, 88), (52, 68), (30, 48), (12, 32), (10, 14)]]))
    # 9
    ex.append((9, [_arc(30, 26, 26, 24, 0, 360, 16), [(56, 26), (54, 100)]]))
    ex.append((9, [[(54, 12), (34, 2), (10, 10), (4, 28), (16, 46), (36, 48), (54, 34),
                    (56, 20), (54, 60), (50, 100)]]))
    ex.append((9, [[(54, 12), (34, 2), (10, 10), (4, 28), (16, 46), (36, 48), (54, 34),
                    (56, 20), (54, 70), (40, 96), (20, 100)]]))
    ex.append((9, [_arc(28, 26, 24, 24, -20, 340, 16) + [(50, 60), (40, 100)]]))
    return ex


Stroke = list[tuple[float, float]]
Cloud = list[tuple[float, float]]


def _letter_examples() -> list[tuple[str, list[list[tuple[float, float]]]]]:
    """Example capital letters, y from 0 (top) to 100 (bottom). Each letter is
    drawn in its own width; x is given as 0-100 and squeezed to that width."""
    ex: list[tuple[str, list[list[tuple[float, float]]]]] = []

    def add(letter: str, width: float, *strokes: list[tuple[float, float]]) -> None:
        ex.append((letter, [[(x * width / 100, y) for x, y in s] for s in strokes]))

    def oval(cx: float, cy: float, rx: float, ry: float, start: float, end: float,
             steps: int = 16) -> list[tuple[float, float]]:
        return _arc(cx, cy, rx, ry, start, end, steps)

    add("A", 75, [(0, 100), (50, 0), (100, 100)], [(20, 62), (80, 62)])
    add("A", 75, [(0, 100), (45, 0), (55, 0), (100, 100)], [(25, 55), (75, 55)])
    add("B", 55, [(5, 0), (5, 100)],
        [(5, 0), (60, 0), (90, 12), (90, 38), (60, 50), (5, 50)],
        [(5, 50), (65, 50), (98, 64), (98, 88), (65, 100), (5, 100)])
    add("B", 55, [(5, 100), (5, 0), (60, 0), (90, 12), (90, 38), (60, 50), (5, 50),
                  (65, 50), (98, 64), (98, 88), (65, 100), (5, 100)])
    add("C", 65, oval(55, 50, 50, 50, -40, -320))
    add("C", 65, oval(55, 50, 50, 48, -55, -305))
    add("D", 62, [(5, 0), (5, 100)],
        [(5, 0), (45, 0), (85, 18), (98, 50), (85, 82), (45, 100), (5, 100)])
    add("D", 62, [(5, 100), (5, 0), (45, 0), (85, 18), (98, 50), (85, 82), (45, 100), (5, 100)])
    add("E", 52, [(95, 0), (5, 0), (5, 100), (95, 100)], [(5, 50), (80, 50)])
    add("E", 52, [(5, 0), (5, 100)], [(5, 0), (95, 0)], [(5, 50), (80, 50)], [(5, 100), (95, 100)])
    add("F", 50, [(95, 0), (5, 0), (5, 100)], [(5, 48), (80, 48)])
    add("F", 50, [(5, 0), (5, 100)], [(5, 0), (95, 0)], [(5, 48), (80, 48)])
    add("G", 68, oval(52, 50, 48, 50, -40, -360)[:-1]
        + [(100, 50), (100, 62), (100, 58), (58, 58)])
    add("G", 68, [(95, 15), (70, 1), (40, 1), (12, 18), (2, 50), (12, 84), (40, 100),
                  (72, 98), (98, 80), (98, 55), (55, 55)])
    add("H", 62, [(5, 0), (5, 100)], [(95, 0), (95, 100)], [(5, 50), (95, 50)])
    add("I", 8, [(50, 0), (50, 100)])
    add("I", 40, [(0, 0), (100, 0)], [(50, 0), (50, 100)], [(0, 100), (100, 100)])
    add("J", 50, [(90, 0), (90, 72), (80, 92), (55, 100), (25, 96), (5, 80)])
    add("J", 60, [(25, 0), (100, 0)], [(72, 0), (72, 75), (60, 94), (35, 100), (12, 92), (2, 76)])
    add("K", 58, [(5, 0), (5, 100)], [(95, 0), (5, 58)], [(32, 40), (98, 100)])
    add("K", 58, [(5, 0), (5, 100)], [(95, 0), (8, 52), (98, 100)])
    add("L", 48, [(5, 0), (5, 100), (98, 100)])
    add("M", 85, [(2, 100), (8, 0), (50, 62), (92, 0), (98, 100)])
    add("M", 85, [(2, 100), (2, 0), (50, 70), (98, 0), (98, 100)])
    add("N", 65, [(5, 100), (5, 0), (95, 100), (95, 0)])
    add("O", 72, oval(50, 50, 50, 50, -90, 270, 20))
    add("O", 60, oval(50, 50, 50, 50, -100, 260, 20))
    add("P", 52, [(5, 0), (5, 100)], [(5, 0), (60, 0), (95, 14), (95, 38), (60, 52), (5, 52)])
    add("P", 52, [(5, 100), (5, 0), (60, 0), (95, 14), (95, 38), (60, 52), (5, 52)])
    add("Q", 75, oval(50, 47, 50, 47, -90, 270, 20), [(58, 72), (100, 100)])
    add("Q", 75, oval(50, 47, 50, 47, -90, 270, 20), [(62, 80), (98, 104)])
    add("R", 56, [(5, 0), (5, 100)],
        [(5, 0), (60, 0), (95, 14), (95, 38), (60, 52), (5, 52)], [(45, 52), (98, 100)])
    add("R", 56, [(5, 100), (5, 0), (60, 0), (95, 14), (95, 38), (60, 52), (5, 52), (98, 100)])
    add("S", 56, [(95, 14), (70, 1), (30, 1), (5, 16), (8, 36), (50, 50), (92, 64),
                  (98, 86), (72, 100), (30, 100), (2, 86)])
    add("S", 56, [(92, 10), (60, 0), (20, 4), (6, 22), (22, 40), (60, 52), (94, 68),
                  (90, 90), (55, 100), (5, 92)])
    add("T", 66, [(0, 0), (100, 0)], [(50, 0), (50, 100)])
    add("U", 62, [(5, 0), (5, 68), (18, 92), (50, 100), (82, 92), (95, 68), (95, 0)])
    add("U", 62, [(5, 0), (5, 68), (18, 92), (50, 100), (82, 92), (95, 68), (95, 0), (95, 100)])
    add("V", 70, [(0, 0), (50, 100), (100, 0)])
    add("W", 95, [(0, 0), (22, 100), (50, 30), (78, 100), (100, 0)])
    add("W", 95, [(0, 0), (25, 100), (50, 0), (75, 100), (100, 0)])
    add("X", 66, [(5, 0), (95, 100)], [(95, 0), (5, 100)])
    add("Y", 66, [(0, 0), (50, 50), (100, 0)], [(50, 50), (50, 100)])
    add("Y", 66, [(0, 0), (50, 48)], [(100, 0), (50, 48), (50, 100)])
    add("Z", 62, [(5, 0), (95, 0), (5, 100), (95, 100)])
    return ex


class DigitReader:
    POINTS = 24 if LITE else 32   # fewer points = faster on a Pi

    def __init__(self) -> None:
        self.templates: list[tuple[int, Cloud]] = []
        for digit, strokes in _digit_examples():
            # Each example also gets a forward and a backward leaning copy.
            for lean in (0.0, 0.22, -0.18):
                bent = [[(x + lean * (50 - y), y) for x, y in s] for s in strokes]
                self.templates.append((digit, self._normalise(bent)))

    # ---------------------------------------------------------- point clouds
    @classmethod
    def _normalise(cls, strokes: list[Stroke]) -> Cloud:
        n = cls.POINTS
        segments = []
        total = 0.0
        for stroke in strokes:
            for (x1, y1), (x2, y2) in zip(stroke, stroke[1:]):
                length = math.hypot(x2 - x1, y2 - y1)
                segments.append((x1, y1, x2, y2, length))
                total += length
        if total <= 0:
            pts = [p for s in strokes for p in s] or [(0.0, 0.0)]
            return [pts[0]] * n
        step = total / (n - 1)
        points: list[tuple[float, float]] = [(segments[0][0], segments[0][1])]
        carried = 0.0
        for x1, y1, x2, y2, length in segments:
            if length == 0:
                continue
            pos = step - carried
            while pos <= length + 1e-9 and len(points) < n:
                t = pos / length
                points.append((x1 + (x2 - x1) * t, y1 + (y2 - y1) * t))
                pos += step
            carried = length - (pos - step)
        last = segments[-1]
        while len(points) < n:
            points.append((last[2], last[3]))
        xs = [p[0] for p in points]
        ys = [p[1] for p in points]
        size = max(max(xs) - min(xs), max(ys) - min(ys)) or 1.0
        cx, cy = sum(xs) / n, sum(ys) / n
        return [((x - cx) / size, (y - cy) / size) for x, y in points]

    @staticmethod
    def _cloud_distance(a: Cloud, b: Cloud, start: int, limit: float) -> float:
        n = len(a)
        free = list(range(n))
        total = 0.0
        i = start
        for k in range(n):
            ax, ay = a[i]
            best = 1e9
            best_j = 0
            for idx, j in enumerate(free):
                bx, by = b[j]
                d = (ax - bx) * (ax - bx) + (ay - by) * (ay - by)
                if d < best:
                    best, best_j = d, idx
            free[best_j] = free[-1]
            free.pop()
            total += (1 - k / n) * math.sqrt(best)
            if total >= limit:
                return total
            i = (i + 1) % n
        return total

    def _match(self, cloud: Cloud, template: Cloud, limit: float) -> float:
        n = len(cloud)
        step = max(1, int(n ** 0.5))
        best = limit
        for start in range(0, n, step):
            best = min(best, self._cloud_distance(cloud, template, start, best))
            best = min(best, self._cloud_distance(template, cloud, start, best))
        return best

    def rank_digit(self, strokes: list[Stroke]) -> list[tuple[float, int]]:
        """[(distance, digit), ...] best first, one entry per digit 0-9."""
        cloud = self._normalise(strokes)
        best = {d: 1e9 for d in range(10)}
        for digit, template in self.templates:
            best[digit] = min(best[digit], self._match(cloud, template, best[digit]))
        # Quick shape facts that the cloud matcher can blur.
        xs = [x for s in strokes for x, _ in s]
        ys = [y for s in strokes for _, y in s]
        w, h = max(xs) - min(xs), max(ys) - min(ys)
        if h > 0 and w / h < 0.22:
            best[1] *= 0.7          # a tall thin mark is almost always a 1
        elif h > 0 and w / h > 0.5:
            best[1] *= 1.6          # a wide mark is almost never a 1
        return sorted((dist, digit) for digit, dist in best.items())

    # -------------------------------------------------------------- grouping
    @staticmethod
    def _box(strokes: list[Stroke]) -> tuple[float, float, float, float]:
        xs = [x for s in strokes for x, _ in s]
        ys = [y for s in strokes for _, y in s]
        return min(xs), min(ys), max(xs), max(ys)

    @classmethod
    def group_digits(cls, strokes: list[Stroke]) -> list[list[Stroke]]:
        """Split the strokes into separate digits, left to right."""
        strokes = [s for s in strokes if s]
        if not strokes:
            return []
        boxes = [cls._box([s]) for s in strokes]
        tall = max(b[3] - b[1] for b in boxes) or 1.0
        # Ignore accidental taps and tiny specks (but keep them if that is all).
        kept = [s for s, b in zip(strokes, boxes)
                if max(b[2] - b[0], b[3] - b[1]) >= tall * 0.12]
        groups: list[list[Stroke]] = [[s] for s in (kept or strokes)]

        def touching(ga: list[Stroke], gb: list[Stroke]) -> bool:
            reach = (tall * 0.12) ** 2
            pa = [p for s in ga for p in s[::2] + s[-1:]]
            pb = [p for s in gb for p in s[::2] + s[-1:]]
            return any((ax - bx) ** 2 + (ay - by) ** 2 < reach
                       for ax, ay in pa for bx, by in pb)

        def belongs(ga: list[Stroke], gb: list[Stroke]) -> bool:
            a, b = cls._box(ga), cls._box(gb)
            wa, wb = a[2] - a[0], b[2] - b[0]
            narrow, wide = (a, b) if wa <= wb else (b, a)
            nw, ww = narrow[2] - narrow[0], wide[2] - wide[0]
            centre = (narrow[0] + narrow[2]) / 2
            inside = wide[0] + ww * 0.12 <= centre <= wide[2] - ww * 0.12
            if inside:
                return True
            if nw < tall * 0.12:   # a thin upright line, like a 1 or a stem
                near_edge = wide[0] - ww * 0.1 <= centre <= wide[2] + ww * 0.1
                return near_edge and touching(ga, gb)
            overlap = min(a[2], b[2]) - max(a[0], b[0])
            if overlap > nw * 0.45:
                return True
            # Pieces that overlap a little and touch (top bar of a 5, flag of a 1).
            return overlap > -tall * 0.05 and touching(ga, gb)

        merged = True
        while merged and len(groups) > 1:
            merged = False
            for i in range(len(groups)):
                for j in range(i + 1, len(groups)):
                    if belongs(groups[i], groups[j]):
                        groups[i] += groups.pop(j)
                        merged = True
                        break
                if merged:
                    break
        groups.sort(key=lambda g: cls._box(g)[0])
        return groups

    # ------------------------------------------------------------------ main
    def read_live(self, strokes: list[Stroke], cache: dict) -> str:
        """Like read(), but remembers digits it already read, so while the
        child writes only the digit being changed is read again (fast on a Pi)."""
        groups = self.group_digits(strokes)
        if not groups or len(groups) > 4:
            return ""
        out = []
        for g in groups:
            key = tuple(sorted((len(s), s[0], s[-1]) for s in g))
            digit = cache.get(key)
            if digit is None:
                digit = cache[key] = self.rank_digit(g)[0][1]
            out.append(str(digit))
        return "".join(out)

    def read(self, strokes: list[Stroke], expected: int | None = None) -> str:
        """Return the number written, as text ('' if nothing could be read)."""
        groups = self.group_digits(strokes)
        if not groups or len(groups) > 4:
            return ""
        ranks = [self.rank_digit(g) for g in groups]
        best = [r[0][1] for r in ranks]

        # Be kind to messy writing: if the right answer is a very close second
        # choice for the unclear digits, take it.
        if LENIENT_READING and expected is not None:
            want = str(expected)
            if len(want) == len(groups):
                ok = True
                for pos, ch in enumerate(want):
                    dist = dict((d, s) for s, d in ranks[pos])
                    if int(ch) != best[pos] and dist[int(ch)] > ranks[pos][0][0] * LENIENT_MARGIN:
                        ok = False
                        break
                if ok:
                    return want
        return "".join(str(d) for d in best)


class LetterReader(DigitReader):
    """Reads one capital letter at a time (for the name on the record board),
    with the same point-cloud matcher as the digits."""

    def __init__(self) -> None:  # noqa: super() would build the digit set too
        self.templates: list[tuple[str, Cloud]] = []   # type: ignore[assignment]
        for letter, strokes in _letter_examples():
            for lean in (0.0, 0.2):
                bent = [[(x + lean * (50 - y), y) for x, y in s] for s in strokes]
                self.templates.append((letter, self._normalise(bent)))

    def rank_letter(self, strokes: list[Stroke]) -> list[tuple[float, str]]:
        """[(distance, letter), ...] best first."""
        cloud = self._normalise(strokes)
        best: dict[str, float] = {}
        for letter, template in self.templates:
            limit = best.get(letter, 1e9)
            best[letter] = min(limit, self._match(cloud, template, limit))
        xs = [x for s in strokes for x, _ in s]
        ys = [y for s in strokes for _, y in s]
        w, h = max(xs) - min(xs), max(ys) - min(ys)
        if h > 0 and w / h < 0.2:
            best["I"] *= 0.6          # a tall thin line is an I
        return sorted((dist, letter) for letter, dist in best.items())


# --------------------------------------------------------------------------
# Two-finger swipe detector (raw multi-touch from the IR frame)
# --------------------------------------------------------------------------
class _TwoFingerSwipe:
    """Given every finger's current height, says True once when exactly two
    fingers are down together and both slide the same way (up or down) far
    enough. Some frames report y upside down, so both directions count."""

    def __init__(self, need: float) -> None:
        self.need = max(1.0, need)
        self.starts: dict[int, float] | None = None
        self.fired = False
        self.last_count = 0

    def update(self, fingers: dict[int, float]) -> bool:
        if len(fingers) != self.last_count:
            if len(fingers) >= 2 or self.last_count >= 2:
                print(f"Two-finger clear: {len(fingers)} finger(s) down", file=sys.stderr)
            self.last_count = len(fingers)
        if len(fingers) < 2:
            self.starts = None
            if not fingers:
                self.fired = False
            return False
        if self.starts is None or set(self.starts) != set(fingers):
            self.starts = dict(fingers)
            return False
        if self.fired:
            return False
        moves = [fingers[k] - self.starts[k] for k in fingers]
        if all(m > self.need for m in moves) or all(m < -self.need for m in moves):
            self.fired = True
            return True
        return False


class _SwipeTracker:
    """Linux / Raspberry Pi: follows the raw multi-touch events of one device."""

    def __init__(self, device) -> None:
        self.device = device
        codes = evdev.ecodes
        axes = dict(device.capabilities().get(codes.EV_ABS, []))
        info = axes[codes.ABS_MT_POSITION_Y]
        self.swipe = _TwoFingerSwipe((info.max - info.min) * SWIPE_DISTANCE)
        self.has_slots = codes.ABS_MT_SLOT in axes
        self.slot = 0
        self.fingers: dict[int, float] = {}     # slot -> current y
        self.frame_ys: list[float] = []          # for devices without slots

    def feed(self, event) -> bool:
        codes = evdev.ecodes
        if event.type == codes.EV_ABS:
            if event.code == codes.ABS_MT_SLOT:
                self.slot = event.value
            elif event.code == codes.ABS_MT_TRACKING_ID:
                if event.value < 0:
                    self.fingers.pop(self.slot, None)
                else:
                    self.fingers.setdefault(self.slot, -1.0)
            elif event.code == codes.ABS_MT_POSITION_Y:
                if self.has_slots:
                    self.fingers[self.slot] = float(event.value)
                else:
                    self.frame_ys.append(float(event.value))
            return False
        if event.type == codes.EV_SYN and event.code == codes.SYN_REPORT:
            if not self.has_slots:   # older protocol: each report lists all fingers
                self.fingers = dict(enumerate(self.frame_ys))
                self.frame_ys = []
            return self.swipe.update({k: v for k, v in self.fingers.items() if v >= 0})
        return False


def _count_turns(values: list[float], amount: float) -> int:
    """How many times a line changes direction by more than `amount`."""
    turns, direction = 0, 0
    high = low = values[0]
    for v in values:
        if direction == 0:
            high, low = max(high, v), min(low, v)
            if high - v > amount:
                direction, low = -1, v
            elif v - low > amount:
                direction, high = 1, v
        elif direction == 1:
            if v > high:
                high = v
            elif high - v > amount:
                turns, direction, low = turns + 1, -1, v
        else:
            if v < low:
                low = v
            elif v - low > amount:
                turns, direction, high = turns + 1, 1, v
    return turns


def name_gesture(strokes: list[list[tuple[float, float]]], pad_w: float,
                 pad_h: float) -> str | None:
    """Marks on the name pad that are not letters:
    "skip"  three or more dots  . . .
    "space" a flat line         _
    "save"  a check mark        (short stroke down, long stroke up)"""
    strokes = [st for st in strokes if st]
    if not strokes:
        return None

    def extent(st: list[tuple[float, float]]) -> float:
        xs, ys = [p[0] for p in st], [p[1] for p in st]
        return max(max(xs) - min(xs), max(ys) - min(ys))

    dot = max(10.0, pad_h * 0.12)
    if len(strokes) >= 3 and all(extent(st) < dot for st in strokes):
        return "skip"
    if len(strokes) != 1:
        return None
    st = strokes[0]
    xs, ys = [p[0] for p in st], [p[1] for p in st]
    w, h = max(xs) - min(xs), max(ys) - min(ys)
    length = sum(math.hypot(x2 - x1, y2 - y1) for (x1, y1), (x2, y2) in zip(st, st[1:]))
    if w >= max(30.0, pad_w * 0.14) and h <= w * 0.25 and length <= w * 1.35:
        return "space"
    if len(st) < 3 or max(w, h) < pad_h * 0.2:
        return None
    k = max(range(len(st)), key=lambda i: st[i][1])     # lowest point
    (sx, sy), (bx, by), (ex, ey) = st[0], st[k], st[-1]
    if not 0 < k < len(st) - 1:
        return None
    drop, rise = by - sy, by - ey
    if (drop > h * 0.08 and rise >= drop * 1.4 and ey < sy
            and sx < bx < ex and (bx - min(xs)) < w * 0.55 and w > h * 0.35):
        return "save"
    return None


def is_scribble(stroke: list[tuple[float, float]]) -> bool:
    """True for a back-and-forth scratch (to erase), False for a digit."""
    if len(stroke) < 12:
        return False
    xs = [p[0] for p in stroke]
    ys = [p[1] for p in stroke]
    size = max(max(xs) - min(xs), max(ys) - min(ys))
    best = 0
    for values in (xs, ys):
        span = max(values) - min(values)
        # A turn only counts if it is big compared with the whole stroke, so a
        # shaky straight line (a 1, the stem of a 4) never looks like a scribble.
        best = max(best, _count_turns(values, max(8.0, span * 0.3, size * 0.2)))
    return best >= SCRIBBLE_TURNS


def _windows_touch_watch(on_swipe: Callable[[], None]) -> None:
    """Windows: read the touch frame's raw HID reports (every finger) through
    the Raw Input API in a hidden window of our own, so Tk is not disturbed.
    Runs in a background thread; calls on_swipe() for a two-finger swipe."""
    import ctypes
    from ctypes import wintypes as W

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    hid = ctypes.WinDLL("hid")
    HIDP_OK = 0x00110000
    WM_INPUT, RID_INPUT, RIM_TYPEHID = 0x00FF, 0x10000003, 2
    RIDI_PREPARSEDDATA, RIDEV_INPUTSINK = 0x20000005, 0x00000100
    PAGE_DIGITIZER, PAGE_DESKTOP = 0x0D, 0x01
    FINGER, TIP, CONTACT_ID, CONTACT_COUNT, USAGE_Y = 0x22, 0x42, 0x51, 0x54, 0x31

    class RAWINPUTDEVICE(ctypes.Structure):
        _fields_ = [("usUsagePage", W.USHORT), ("usUsage", W.USHORT),
                    ("dwFlags", W.DWORD), ("hwndTarget", W.HWND)]

    class RAWINPUTHEADER(ctypes.Structure):
        _fields_ = [("dwType", W.DWORD), ("dwSize", W.DWORD),
                    ("hDevice", W.HANDLE), ("wParam", W.WPARAM)]

    class LINKNODE(ctypes.Structure):
        _fields_ = [("LinkUsage", W.USHORT), ("LinkUsagePage", W.USHORT),
                    ("Parent", W.USHORT), ("NumberOfChildren", W.USHORT),
                    ("NextSibling", W.USHORT), ("FirstChild", W.USHORT),
                    ("Bits", W.ULONG), ("UserContext", ctypes.c_void_p)]

    class HIDP_CAPS(ctypes.Structure):
        _fields_ = [("Usage", W.USHORT), ("UsagePage", W.USHORT),
                    ("InputReportByteLength", W.USHORT),
                    ("OutputReportByteLength", W.USHORT),
                    ("FeatureReportByteLength", W.USHORT),
                    ("Reserved", W.USHORT * 17),
                    ("NumberLinkCollectionNodes", W.USHORT),
                    ("Others", W.USHORT * 9)]

    user32.CreateWindowExW.argtypes = [W.DWORD, W.LPCWSTR, W.LPCWSTR, W.DWORD,
                                       ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                       ctypes.c_int, W.HWND, W.HMENU, W.HINSTANCE,
                                       W.LPVOID]
    user32.CreateWindowExW.restype = W.HWND
    user32.RegisterRawInputDevices.argtypes = [ctypes.POINTER(RAWINPUTDEVICE), W.UINT, W.UINT]
    user32.RegisterRawInputDevices.restype = W.BOOL
    user32.GetRawInputData.argtypes = [W.HANDLE, W.UINT, W.LPVOID,
                                       ctypes.POINTER(W.UINT), W.UINT]
    user32.GetRawInputData.restype = W.UINT
    user32.GetRawInputDeviceInfoW.argtypes = [W.HANDLE, W.UINT, W.LPVOID,
                                              ctypes.POINTER(W.UINT)]
    user32.GetRawInputDeviceInfoW.restype = W.UINT
    user32.GetMessageW.argtypes = [ctypes.POINTER(W.MSG), W.HWND, W.UINT, W.UINT]
    user32.GetMessageW.restype = W.BOOL
    user32.TranslateMessage.argtypes = [ctypes.POINTER(W.MSG)]
    user32.DispatchMessageW.argtypes = [ctypes.POINTER(W.MSG)]
    hid.HidP_GetCaps.argtypes = [ctypes.c_void_p, ctypes.POINTER(HIDP_CAPS)]
    hid.HidP_GetCaps.restype = ctypes.c_long
    hid.HidP_GetLinkCollectionNodes.argtypes = [ctypes.POINTER(LINKNODE),
                                                ctypes.POINTER(W.ULONG), ctypes.c_void_p]
    hid.HidP_GetLinkCollectionNodes.restype = ctypes.c_long
    hid.HidP_GetUsageValue.argtypes = [ctypes.c_int, W.USHORT, W.USHORT, W.USHORT,
                                       ctypes.POINTER(W.ULONG), ctypes.c_void_p,
                                       ctypes.c_char_p, W.ULONG]
    hid.HidP_GetUsageValue.restype = ctypes.c_long
    hid.HidP_GetUsages.argtypes = [ctypes.c_int, W.USHORT, W.USHORT,
                                   ctypes.POINTER(W.USHORT), ctypes.POINTER(W.ULONG),
                                   ctypes.c_void_p, ctypes.c_char_p, W.ULONG]
    hid.HidP_GetUsages.restype = ctypes.c_long
    hid.HidP_GetSpecificValueCaps.argtypes = [ctypes.c_int, W.USHORT, W.USHORT, W.USHORT,
                                              ctypes.c_void_p, ctypes.POINTER(W.USHORT),
                                              ctypes.c_void_p]
    hid.HidP_GetSpecificValueCaps.restype = ctypes.c_long

    hwnd = user32.CreateWindowExW(0, "STATIC", "maths-quiz-touch", 0, 0, 0, 0, 0,
                                  W.HWND(-3), None, None, None)   # message-only window
    if not hwnd:
        print("Two-finger clear: could not make the touch window", file=sys.stderr)
        return
    wanted = (RAWINPUTDEVICE * 2)(
        RAWINPUTDEVICE(PAGE_DIGITIZER, 0x04, RIDEV_INPUTSINK, hwnd),   # touch screen
        RAWINPUTDEVICE(PAGE_DIGITIZER, 0x01, RIDEV_INPUTSINK, hwnd),   # digitizer
    )
    if not user32.RegisterRawInputDevices(wanted, 2, ctypes.sizeof(RAWINPUTDEVICE)):
        print(f"Two-finger clear: Windows said no ({ctypes.get_last_error()})",
              file=sys.stderr)
        return
    print("Two-finger clear (Windows): listening to the touch frame", file=sys.stderr)

    devices: dict[int, dict] = {}
    header_size = ctypes.sizeof(RAWINPUTHEADER)

    def describe(handle: int) -> dict | None:
        size = W.UINT(0)
        user32.GetRawInputDeviceInfoW(handle, RIDI_PREPARSEDDATA, None, ctypes.byref(size))
        if not size.value:
            return None
        data = ctypes.create_string_buffer(size.value)
        if user32.GetRawInputDeviceInfoW(handle, RIDI_PREPARSEDDATA, data,
                                         ctypes.byref(size)) in (0, 0xFFFFFFFF):
            return None
        caps = HIDP_CAPS()
        if hid.HidP_GetCaps(data, ctypes.byref(caps)) != HIDP_OK:
            return None
        count = W.ULONG(caps.NumberLinkCollectionNodes)
        nodes = (LINKNODE * max(1, count.value))()
        if hid.HidP_GetLinkCollectionNodes(nodes, ctypes.byref(count), data) != HIDP_OK:
            return None
        # Finger slots: any collection holding a Contact ID. (Some frames label
        # only the first slot "Finger" and leave the others unnamed.)
        fingers = []
        probe = ctypes.create_string_buffer(72 * 4)
        for i in range(1, count.value):
            n = W.USHORT(4)
            labelled = (nodes[i].LinkUsagePage == PAGE_DIGITIZER
                        and nodes[i].LinkUsage == FINGER)
            has_id = hid.HidP_GetSpecificValueCaps(0, PAGE_DIGITIZER, i, CONTACT_ID, probe,
                                                   ctypes.byref(n), data) == HIDP_OK
            if labelled or has_id:
                fingers.append(i)
        low, high = 0, 32767
        if fingers:
            value_caps = ctypes.create_string_buffer(72 * 4)
            n = W.USHORT(4)
            if hid.HidP_GetSpecificValueCaps(0, PAGE_DESKTOP, fingers[0], USAGE_Y,
                                             value_caps, ctypes.byref(n), data) == HIDP_OK:
                low = int.from_bytes(value_caps.raw[40:44], "little", signed=True)
                high = int.from_bytes(value_caps.raw[44:48], "little", signed=True)
        print(f"Two-finger clear: touch frame reports up to {len(fingers)} finger(s)"
              + ("" if len(fingers) >= 2 else
                 " (if it sends one finger per message the swipe can still work)"),
              file=sys.stderr)
        return {"data": data, "fingers": fingers, "left": 0, "contacts": {},
                "swipe": _TwoFingerSwipe(max(1, high - low) * SWIPE_DISTANCE)}

    def value(dev: dict, page: int, link: int, usage: int, report: bytes) -> int | None:
        out = W.ULONG(0)
        if hid.HidP_GetUsageValue(0, page, link, usage, ctypes.byref(out), dev["data"],
                                  report, len(report)) != HIDP_OK:
            return None
        return out.value

    def touching(dev: dict, link: int, report: bytes) -> bool:
        usages = (W.USHORT * 16)()
        n = W.ULONG(16)
        if hid.HidP_GetUsages(0, PAGE_DIGITIZER, link, usages, ctypes.byref(n),
                              dev["data"], report, len(report)) != HIDP_OK:
            return False
        return TIP in usages[:n.value]

    def handle_report(dev: dict, report: bytes) -> None:
        fingers = dev["fingers"]
        if not fingers:
            return
        count = value(dev, PAGE_DIGITIZER, 0, CONTACT_COUNT, report)
        if count:                       # first report of a frame
            valid = min(count, len(fingers))
            dev["left"] = count - valid
        elif dev["left"] > 0:           # "hybrid" frames: more fingers follow
            valid = min(dev["left"], len(fingers))
            dev["left"] -= valid
        else:
            valid = len(fingers)
        now = time.monotonic()
        contacts = dev["contacts"]
        for link in fingers[:valid]:
            ident = value(dev, PAGE_DIGITIZER, link, CONTACT_ID, report)
            y = value(dev, PAGE_DESKTOP, link, USAGE_Y, report)
            if ident is None or y is None:
                continue
            if touching(dev, link, report):
                contacts[ident] = (float(y), now)
            else:
                contacts.pop(ident, None)
        for ident in [k for k, (_y, seen) in contacts.items() if now - seen > 0.3]:
            del contacts[ident]         # a lift we never heard about
        if dev["swipe"].update({k: y for k, (y, _seen) in contacts.items()}):
            on_swipe()

    def handle_input(lparam: int) -> None:
        size = W.UINT(0)
        user32.GetRawInputData(lparam, RID_INPUT, None, ctypes.byref(size), header_size)
        if not size.value:
            return
        buf = ctypes.create_string_buffer(size.value)
        if user32.GetRawInputData(lparam, RID_INPUT, buf, ctypes.byref(size),
                                  header_size) != size.value:
            return
        header = RAWINPUTHEADER.from_buffer_copy(buf.raw[:header_size])
        if header.dwType != RIM_TYPEHID:
            return
        key = header.hDevice or 0
        if key not in devices:
            devices[key] = describe(header.hDevice)
        dev = devices[key]
        if dev is None:
            return
        raw = buf.raw
        each = int.from_bytes(raw[header_size:header_size + 4], "little")
        count = int.from_bytes(raw[header_size + 4:header_size + 8], "little")
        start = header_size + 8
        for i in range(count):
            handle_report(dev, raw[start + i * each:start + (i + 1) * each])

    msg = W.MSG()
    while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
        if msg.message == WM_INPUT:
            try:
                handle_input(msg.lParam)
            except Exception as error:  # keep listening whatever happens
                print(f"Two-finger clear: {error}", file=sys.stderr)
        user32.TranslateMessage(ctypes.byref(msg))
        user32.DispatchMessageW(ctypes.byref(msg))


# --------------------------------------------------------------------------
# The app
# --------------------------------------------------------------------------
class MathsQuiz:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title("Maths Fun")
        self.root.geometry("800x480")
        self.root.minsize(320, 240)
        self.root.configure(bg=COLORS["background"])
        self.windowed_geometry = "800x480"
        self._set_window_icon()

        available = set(tkfont.families(self.root))
        self.font_family = next(
            (name for name in FONT_CHOICES if name in available), "TkDefaultFont"
        )
        self.scale = 1.0

        self.events: queue.Queue[tuple[str, object]] = queue.Queue()
        self.operation: str | None = None
        self.screen = "welcome"
        self.question_number = 0
        self.score = 0
        self.streak = 0
        self.mistakes = 0
        self.quiz_started = 0.0
        self.answer = 0
        self.current_question: tuple[int, str, int, int] | None = None
        self.attempt_number = 0
        self.hints_used = 0
        self.applied_size: tuple[int, int] = (0, 0)
        self.last_look = 0.0
        self.rocket_drawn_at: float | None = None
        self.question_history: list[str] = []
        self.used_questions: set[tuple[str, int, int]] = set()
        self.question_token = 0
        self.strokes: list[list[tuple[float, float]]] = []
        self.typed_text = ""
        self.live_text = ""          # what the "?" box shows while writing
        self.live_version = 0        # bumps on every change to the writing
        self.live_done = -1          # version the live_text belongs to
        self.live_job: str | None = None
        self.live_cache: dict = {}
        self.last_lift: tuple[float, float, float] | None = None   # time, x, y
        self.old_ink: list[list[tuple[float, float]]] = []   # last correct answer
        self.counting_down = False
        self.countdown_job: str | None = None
        self.upcoming_question: tuple[int, str, int, int] | None = None
        self.reader = DigitReader()
        self.reading = False
        # Record board
        self.records, self.player_name = load_records()
        self.name_text = ""
        self.name_prefilled = False   # last player's name shown, replaced by typing
        self.pending_result: dict | None = None
        self.last_record: dict | None = None
        self.records_back_to = "welcome"
        self.letter_reader: LetterReader | None = None
        self.name_mode = "write"      # "write" letters with a finger, or "keys"
        self.name_strokes: list[list[tuple[float, float]]] = []
        self.name_read_job: str | None = None
        self.name_read_token = 0
        self.name_alternates: list[str] = []
        # Quiz clock: time counted so far, and when it last started (None = paused).
        self.clock_total = 0.0
        self.clock_since: float | None = None
        self.clock_shown = ""
        self.animation_after_id: str | None = None
        self.tick_count = 0
        self.feedback_pending = False
        self.rocket_x = 0.0
        self.slide_job: str | None = None
        self.shake_job: str | None = None
        self.blink_at = 60
        self.bubbles: list[dict[str, float | str]] = []
        self.title_letters: list[tuple[int, int, float, float, float]] = []
        self.answer_box_center: tuple[float, float] = (0.0, 0.0)
        self.speech_queue: queue.Queue[str | None] = queue.Queue()
        self.speech_program, self.audio_player = self._find_voice()
        self.voice_stop = threading.Event()
        self.speech_generation = 0   # bumps when speech is cut off
        self.voice_process: subprocess.Popen | None = None
        self.voice_cut: subprocess.Popen | None = None
        self.voice_lock = threading.Lock()
        if self.speech_program:
            threading.Thread(target=self._speech_worker, daemon=True).start()
            threading.Thread(target=self._prepare_common_phrases, daemon=True).start()

        self._build_ui()
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.root.bind_all("<F11>", self._toggle_fullscreen)
        self.root.bind_all("<Escape>", self._leave_fullscreen)
        self.root.bind_all("<KeyPress-s>", self._handle_start_hotkey)
        self.root.bind_all("<KeyPress-S>", self._handle_start_hotkey)
        self.root.bind_all("<KeyPress-h>", self._handle_hint_hotkey)
        self.root.bind_all("<KeyPress-H>", self._handle_hint_hotkey)
        self.root.bind_all("<KeyPress-q>", self._quit_hotkey)
        self.root.bind_all("<KeyPress-Q>", self._quit_hotkey)
        self.root.bind_all("<Return>", self._handle_enter_key, add="+")
        self.root.bind_all("<KP_Enter>", self._handle_enter_key, add="+")
        self.root.bind_all("<BackSpace>", self._handle_backspace, add="+")
        self.root.bind_all("<Key>", self._handle_digit_key, add="+")
        # Writing anywhere on the question screen goes into the answer pad.
        self.screen_stroke = False
        self.root.bind_all("<ButtonPress-1>", self._screen_press, add="+")
        self.root.bind_all("<B1-Motion>", self._screen_drag, add="+")
        self.root.bind_all("<ButtonRelease-1>", self._screen_release, add="+")
        # Clearing without the Clear button: two-finger swipe / scroll, or Delete.
        self.scroll_amount = 0.0
        self.scroll_time = 0.0
        self.last_swipe_clear = 0.0
        self.root.bind_all("<MouseWheel>", self._on_scroll, add="+")   # Windows / Mac
        self.root.bind_all("<Button-4>", self._on_scroll, add="+")     # Linux scroll up
        self.root.bind_all("<Button-5>", self._on_scroll, add="+")     # Linux scroll down
        self.root.bind_all("<Delete>", lambda _e: self._swipe_clear("key"), add="+")
        self.swipe_status = self._start_swipe_watch()
        self.root.bind_all("<Motion>", self._on_pointer_motion, add="+")
        self.root.bind("<Configure>", self._on_root_resize, add="+")
        self.gpio_buttons: list = []
        self.gpio_status = ""
        self._setup_gpio_buttons()
        if self.swipe_status:
            print(self.swipe_status, file=sys.stderr)
        if self.gpio_status:
            self.status_label.configure(text=self.gpio_status)
            self.root.after_idle(self._layout_welcome)  # card size may change
        self.root.after_idle(self._enter_fullscreen)
        self.root.after(100, self._process_events)

    def _set_window_icon(self) -> None:
        """Zip's face on the title bar / taskbar (also inside the Windows app)."""
        folder = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
        path = os.path.join(folder, "icons", "icon-192.png")
        try:
            if sys.platform == "win32" and os.path.exists(path[:-12] + "icon.ico"):
                self.root.iconbitmap(default=path[:-12] + "icon.ico")
            self.window_icon = tk.PhotoImage(file=path)
            self.root.iconphoto(True, self.window_icon)
        except (tk.TclError, OSError):
            pass

    def _setup_gpio_buttons(self) -> None:
        """Physical Start/Hint button modules. They run in a GPIO thread, so they
        only post an event; the Tk loop does the real work in _process_events."""
        if GPIOButton is None:
            self.gpio_status = ("Keyboard: S = Start, H = Hint" if not _running_on_pi()
                                else "Push buttons off (gpiozero missing)")
            print("Push buttons off: install with "
                  "sudo apt install python3-gpiozero python3-lgpio", file=sys.stderr)
            return
        try:
            for power_pin in (START_POWER_PIN, HINT_POWER_PIN, CLEAR_POWER_PIN):
                if power_pin is not None:
                    self.gpio_buttons.append(DigitalOutputDevice(power_pin, initial_value=True))
            time.sleep(0.1)  # let the modules power up before reading them
            start = self._make_gpio_button(START_PIN, "Start")
            hint = self._make_gpio_button(HINT_PIN, "Hint")
            clear = (self._make_gpio_button(CLEAR_PIN, "Clear")
                     if CLEAR_PIN is not None else None)
        except Exception as error:  # no GPIO chip (e.g. running on a PC)
            print(f"GPIO buttons not available: {error}", file=sys.stderr)
            self.gpio_status = "Push buttons not working (see terminal)"
            return
        start.when_pressed = lambda: self.events.put(("gpio_start", None))
        hint.when_pressed = lambda: self.events.put(("gpio_hint", None))
        self.gpio_buttons += [start, hint]
        if clear is not None:
            clear.when_pressed = lambda: self.events.put(("swipe_clear", "button"))
            self.gpio_buttons.append(clear)
        self.gpio_status = "Push buttons ready!"

    def _make_gpio_button(self, pin: int, name: str):
        level = BUTTON_PRESSED_LEVEL
        if level == "auto":
            # Read the resting level with a weak pull-down. A module whose OUT
            # rests HIGH goes LOW when pressed, and the other way round.
            probe = DigitalInputDevice(pin, pull_up=False)
            time.sleep(0.05)
            resting_high = bool(probe.value)
            probe.close()
            level = "low" if resting_high else "high"
        print(f"{name} button on GPIO{pin}: a press reads {level.upper()}", file=sys.stderr)
        if level == "low":
            return GPIOButton(pin, pull_up=True, bounce_time=0.08)
        return GPIOButton(pin, pull_up=False, bounce_time=0.08)

    # ------------------------------------------------------------------ fonts
    def _font(self, px: float, weight: str = "bold") -> tuple[str, int, str]:
        return (self.font_family, -max(8, int(px * self.scale)), weight)

    # --------------------------------------------------------------- building
    def _build_ui(self) -> None:
        self.screens: dict[str, tk.Frame] = {}
        self._build_welcome_screen()
        self._build_question_screen()
        self._build_result_screen()
        self._build_name_screen()
        self._build_records_screen()
        self.show_screen("welcome")

    def _new_screen(self, name: str) -> tk.Frame:
        screen = tk.Frame(self.root, bg=COLORS["background"])
        self.screens[name] = screen
        return screen

    def _card(self, parent: tk.Widget, name: str) -> tuple[tk.Canvas, tk.Frame, Sky]:
        """A starry backdrop with a rounded card frame centred on it."""
        backdrop = tk.Canvas(parent, bg=COLORS["background"], highlightthickness=0)
        backdrop.pack(fill="both", expand=True)
        sky = Sky(backdrop)
        content = tk.Frame(parent, bg=COLORS["panel"], padx=0, pady=0)
        content.place(relx=0.5, rely=0.52, anchor="center")
        setattr(self, f"{name}_sky", sky)
        return backdrop, content, sky

    def _draw_card_plate(self, backdrop: tk.Canvas, content: tk.Frame, margin: int,
                         accent: str) -> None:
        backdrop.delete("plate")
        content.update_idletasks()
        w, h = content.winfo_reqwidth(), content.winfo_reqheight()
        cx, cy = backdrop.winfo_width() / 2, backdrop.winfo_height() * 0.52
        x1, y1, x2, y2 = cx - w / 2 - margin, cy - h / 2 - margin, cx + w / 2 + margin, cy + h / 2 + margin
        radius = 30 * self.scale
        round_rect(backdrop, x1 + 4, y1 + 8, x2 + 4, y2 + 8, radius,
                   fill="#050816", outline="", tags="plate")
        round_rect(backdrop, x1, y1, x2, y2, radius,
                   fill=COLORS["panel"], outline=accent, width=3, tags="plate")
        backdrop.tag_raise("plate", "star")

    def _build_welcome_screen(self) -> None:
        screen = self._new_screen("welcome")
        self.welcome_backdrop, self.welcome_content, self.welcome_sky = self._card(
            screen, "welcome")
        content = self.welcome_content
        panel = COLORS["panel"]
        content.configure(padx=int(26), pady=int(10))

        self.title_canvas = tk.Canvas(content, bg=panel, highlightthickness=0,
                                      width=420, height=70)
        self.title_canvas.pack()
        self.welcome_subtitle = tk.Label(
            content, text="A little math magic is ready!",
            fg=COLORS["text"], bg=panel)
        self.welcome_subtitle.pack(pady=(0, 8))

        self.start_button = self._action_button(
            content, "Start", self.start_quiz, COLORS["green"])
        self.start_button.configure(bg=panel)
        self.start_button.pack(pady=(6, 8))
        self.welcome_records_button = self._action_button(
            content, "Record board", lambda: self.show_records("welcome"), COLORS["yellow"])
        self.welcome_records_button.configure(bg=panel)
        self.welcome_records_button.pack(pady=(0, 12))

        self.status_label = tk.Label(
            content,
            text="Voice helper ready!" if self.speech_program
            else "For offline voice, install espeak-ng: sudo apt install espeak-ng",
            bg=panel, fg=COLORS["muted"])
        self.status_label.pack(pady=(0, 8))

        # Zip waves hello from the left of the card.
        self.welcome_zip = Mascot(self.welcome_backdrop, 110, 260, 52, "zip_welcome")
        self.welcome_backdrop.bind("<Configure>", self._on_welcome_resize)
        self._make_bubbles()

    @staticmethod
    def _bubble_x() -> float:
        return random.choice((random.uniform(0.03, 0.15), random.uniform(0.85, 0.97)))

    def _make_bubbles(self) -> None:
        symbols = ("+", "−", "×", "÷", "=", "+", "×", "÷", "−")
        colors = (COLORS["green"], COLORS["orange"], COLORS["purple"], COLORS["blue"],
                  COLORS["pink"], COLORS["yellow"], COLORS["green"], COLORS["red"],
                  COLORS["blue"])
        self.bubbles = []
        for index, (symbol, color) in enumerate(zip(symbols, colors)):
            self.bubbles.append({
                "symbol": symbol, "color": color,
                "x": self._bubble_x(), "y": random.uniform(0.0, 1.0),
                "r": 15 + (index % 3) * 6, "speed": random.uniform(0.0008, 0.002),
                "phase": random.uniform(0, 6.28), "item": -1,
            })

    def _draw_bubbles(self) -> None:
        canvas = self.welcome_backdrop
        canvas.delete("bubble")
        for bubble in self.bubbles:
            r = float(bubble["r"]) * self.scale
            x = float(bubble["x"]) * canvas.winfo_width()
            y = float(bubble["y"]) * canvas.winfo_height()
            color = str(bubble["color"])
            tags = ("bubble", f"b{id(bubble)}")
            canvas.create_oval(x - r, y - r, x + r, y + r,
                               fill=mix(color, COLORS["background"], 0.55),
                               outline=color, width=3, tags=tags)
            canvas.create_oval(x - r * 0.6, y - r * 0.7, x - r * 0.1, y - r * 0.3,
                               fill=mix(color, "#FFFFFF", 0.5), outline="", tags=tags)
            canvas.create_text(x, y, text=str(bubble["symbol"]),
                               font=(self.font_family, -int(r * 1.1), "bold"),
                               fill="#FFFFFF", tags=tags)
            bubble["item"] = 1
        if canvas.find_withtag("plate"):
            canvas.tag_lower("bubble", "plate")
        elif canvas.find_withtag("star"):
            canvas.tag_raise("bubble", "star")

    def _on_welcome_resize(self, event: tk.Event) -> None:
        self.welcome_sky.resize(event.width, event.height)
        self._draw_bubbles()
        self._layout_welcome()

    def _layout_welcome(self) -> None:
        backdrop = self.welcome_backdrop
        width, height = backdrop.winfo_width(), backdrop.winfo_height()
        if width < 50:
            return
        self._draw_title()
        self._draw_card_plate(backdrop, self.welcome_content, int(14 * self.scale),
                              COLORS["purple"])
        # Zip sits in the free space left of the card when there is room.
        content_w = self.welcome_content.winfo_reqwidth()
        free = (width - content_w) / 2
        radius = max(18.0, min(56.0 * self.scale, free * 0.34))
        self.welcome_zip.place(free / 2 + 4, height * 0.58, radius)
        backdrop.tag_raise("zip_welcome")

    def _draw_title(self) -> None:
        canvas = self.title_canvas
        size = int(54 * self.scale)
        font = get_font(self.font_family, size)
        text = "Math Quiz"
        letter_w = [text_width(self.font_family, size, ch) for ch in text]
        total = sum(letter_w) + 2 * len(text)
        height = int(size * 1.35)
        canvas.configure(width=total + 20, height=height)
        canvas.delete("all")
        self.title_letters = []
        palette = (COLORS["yellow"], COLORS["pink"], COLORS["blue"], COLORS["green"],
                   COLORS["panel"], COLORS["orange"], COLORS["purple"],
                   COLORS["red"], COLORS["green"])
        x = 10.0
        for index, ch in enumerate(text):
            cx = x + letter_w[index] / 2
            cy = height * 0.55
            if ch != " ":
                shadow = canvas.create_text(cx + 3, cy + 4, text=ch, font=font,
                                            fill=mix(palette[index], "#000000", 0.6))
                main = canvas.create_text(cx, cy, text=ch, font=font, fill=palette[index])
                self.title_letters.append((main, shadow, cx, cy, index * 0.55))
            x += letter_w[index] + 2

    # -------------------------------------------------------- question screen
    def _build_question_screen(self) -> None:
        screen = self._new_screen("question")
        panel = COLORS["background"]
        screen.configure(padx=10, pady=6)

        top = tk.Frame(screen, bg=panel)
        top.pack(fill="x")
        left_box = tk.Frame(top, bg=panel)
        left_box.pack(side="left")
        self.progress_label = tk.Label(
            left_box, text="Question 1 of 10", fg=COLORS["muted"], bg=panel, width=15, anchor="w")
        self.progress_label.pack(anchor="w")
        self.level_label = tk.Label(
            left_box, text="Easy", fg=COLORS["green"], bg=panel, anchor="w")
        self.level_label.pack(anchor="w")
        self.score_badge = tk.Label(
            top, text="★ 0 / 10", fg=COLORS["yellow"], bg=COLORS["panel_light"],
            padx=14, pady=1)
        self.score_badge.pack(side="right")
        self.timer_badge = tk.Label(
            top, text="Time 0:00", fg=COLORS["blue"], bg=COLORS["panel_light"],
            padx=12, pady=1)
        self.timer_badge.pack(side="right", padx=(0, 8))
        self.progress_bar = tk.Canvas(top, height=44, bg=panel, highlightthickness=0)
        self.progress_bar.pack(side="left", fill="x", expand=True, padx=8)
        self.progress_bar.bind("<Configure>", lambda _event: self._draw_progress())

        # Bottom of the screen, packed first so the pad always keeps its size:
        # one big answer pad (write with a finger OR type on a keyboard) with
        # the buttons stacked neatly on its right.
        work_row = tk.Frame(screen, bg=panel)
        work_row.pack(side="bottom", fill="x", pady=(4, 2))
        button_column = tk.Frame(work_row, bg=panel)
        button_column.pack(side="right", fill="y", padx=(10, 0))
        self.submit_button = self._action_button(
            button_column, "Check", self.check_answer, COLORS["green"])
        self.submit_button.pack(side="top", pady=(0, 6))
        self.hint_button = self._action_button(
            button_column, "Hint", self.request_hint, COLORS["purple"])
        self.hint_button.pack(side="top", pady=(0, 6))
        self.clear_button = self._action_button(
            button_column, "Clear", self.clear_canvas, COLORS["pink"])
        self.clear_button.pack(side="top")
        # Kept for older code paths: "Read it" and "Check" are now one button.
        self.read_button = self.submit_button

        self.canvas = tk.Canvas(
            work_row, height=170, background=COLORS["paper"],
            highlightthickness=4, highlightbackground=COLORS["blue"], cursor="pencil")
        self.canvas.pack(side="left", fill="both", expand=True)
        self.canvas.bind("<Button-1>", self._begin_stroke)
        self.canvas.bind("<B1-Motion>", self._continue_stroke)
        self.canvas.bind("<ButtonRelease-1>", self._end_stroke)
        self.canvas.bind("<Configure>", self._on_canvas_resize)

        feedback_row = tk.Frame(screen, bg=panel)
        feedback_row.pack(side="bottom", fill="x")
        self.zip_canvas = tk.Canvas(feedback_row, width=64, height=62, bg=panel,
                                    highlightthickness=0)
        self.zip_canvas.pack(side="left", padx=(2, 8))
        self.zip = Mascot(self.zip_canvas, 32, 34, 22, "zip_small")
        self.feedback_label = tk.Label(
            feedback_row, text="", fg=COLORS["yellow"], bg=panel,
            justify="left", anchor="w", wraplength=640)
        self.feedback_label.pack(side="left", fill="x", expand=True)

        self.question_canvas = tk.Canvas(screen, bg=panel, highlightthickness=0, height=60)
        self.question_canvas.pack(fill="both", expand=True, pady=(4, 4))
        self.question_canvas.bind("<Configure>", lambda _event: self._render_question())
        self.confetti = Confetti(self.question_canvas, self.root)

    def _action_button(self, parent: tk.Widget, text: str,
                       command: Callable[[], None], color: str) -> PillButton:
        return PillButton(parent, text, command, color, self.font_family,
                          COLORS["background"])

    def _draw_progress(self) -> None:
        bar = self.progress_bar
        bar.delete("all")
        width, height = max(bar.winfo_width(), 80), max(bar.winfo_height(), 20)
        left, right = 20.0 * self.scale, width - 26.0 * self.scale
        mid = height / 2
        bar.create_line(left, mid, right, mid, fill=COLORS["panel_light"],
                        width=max(4, int(8 * self.scale)), capstyle=tk.ROUND)
        target = left + (right - left) * self.score / QUESTION_COUNT
        bar.create_line(left, mid, max(left, min(self.rocket_x, target)), mid,
                        fill=COLORS["green"], width=max(4, int(8 * self.scale)),
                        capstyle=tk.ROUND)
        dot = 5 * self.scale
        for index in range(1, QUESTION_COUNT):
            x = left + (right - left) * index / QUESTION_COUNT
            if index <= self.score:
                fill, outline = COLORS["green"], COLORS["green"]
            elif index == self.question_number:
                fill, outline = COLORS["panel"], COLORS["blue"]
            else:
                fill, outline = COLORS["panel_light"], COLORS["panel_light"]
            bar.create_oval(x - dot, mid - dot, x + dot, mid + dot, fill=fill,
                            outline=outline, width=2)
        # destination planet
        pr = 11 * self.scale
        bar.create_oval(right - pr, mid - pr, right + pr, mid + pr,
                        fill=COLORS["yellow"] if self.score >= QUESTION_COUNT else COLORS["purple"],
                        outline="")
        bar.create_arc(right - pr * 1.7, mid - pr * 0.5, right + pr * 1.7, mid + pr * 0.5,
                       start=0, extent=359, style="arc", outline=COLORS["pink"], width=2)
        self._draw_rocket()

    def _rocket_target(self) -> float:
        bar = self.progress_bar
        width = max(bar.winfo_width(), 80)
        left, right = 20.0 * self.scale, width - 26.0 * self.scale
        return left + (right - left) * self.score / QUESTION_COUNT

    def _draw_rocket(self) -> None:
        bar = self.progress_bar
        self.rocket_drawn_at = self.rocket_x
        bar.delete("rocket")
        height = max(bar.winfo_height(), 20)
        x, y = self.rocket_x, height / 2
        s = self.scale * (1.0 + 0.0)
        t = ("rocket",)
        flame = random.uniform(10, 17) * s
        bar.create_polygon(x - 12 * s, y - 4 * s, x - 12 * s - flame, y,
                           x - 12 * s, y + 4 * s, fill=COLORS["orange"], outline="", tags=t)
        bar.create_polygon(x - 12 * s, y - 2 * s, x - 12 * s - flame * 0.55, y,
                           x - 12 * s, y + 2 * s, fill=COLORS["yellow"], outline="", tags=t)
        for side in (-1, 1):
            bar.create_polygon(x - 12 * s, y + side * 5 * s, x - 3 * s, y + side * 6 * s,
                               x - 15 * s, y + side * 13 * s, fill=COLORS["red"],
                               outline="", tags=t)
        bar.create_oval(x - 15 * s, y - 7 * s, x + 12 * s, y + 7 * s, fill="#FFFFFF",
                        outline="", tags=t)
        bar.create_polygon(x + 6 * s, y - 6.5 * s, x + 21 * s, y, x + 6 * s, y + 6.5 * s,
                           fill=COLORS["red"], outline="", tags=t)
        bar.create_oval(x - 4 * s, y - 3.5 * s, x + 3 * s, y + 3.5 * s,
                        fill=COLORS["blue"], outline=COLORS["panel"], width=1, tags=t)

    def _render_question(self, answer_text: str | None = None,
                         state: str | None = None) -> None:
        if answer_text is None:
            answer_text = self.live_text or "?"
            state = "live" if self.live_text else "idle"
        state = state or "idle"
        canvas = self.question_canvas
        canvas.delete("qframe")
        canvas.delete("qcontent")
        if self.current_question is None:
            return
        width, height = canvas.winfo_width(), canvas.winfo_height()
        if width < 120 or height < 60:
            return
        first, symbol, second, _answer = self.current_question
        accent = OP_COLORS[symbol]
        radius = 28 * self.scale
        round_rect(canvas, 6, 10, width - 6, height - 2, radius,
                   fill="#070B1F", outline="", tags="qframe")
        round_rect(canvas, 4, 4, width - 8, height - 8, radius,
                   fill=COLORS["panel"], outline=accent, width=4, tags="qframe")
        round_rect(canvas, 14, 14, width - 18, height * 0.42, radius * 0.7,
                   fill=mix(COLORS["panel"], "#FFFFFF", 0.04), outline="", tags="qframe")

        # Choose the biggest font where the whole equation fits. Text width grows
        # in step with font size, so measure once at 100px and scale.
        family = self.font_family

        def equation_width(px: int) -> tuple[float, float, float, float]:
            badge_w = px * 0.92
            gap_w = px * 0.28
            box = max(text_width(family, px, answer_text), text_width(family, px, "00")) + px * 0.5
            full = (text_width(family, px, str(first)) + text_width(family, px, str(second))
                    + badge_w + text_width(family, px, "=") + box + gap_w * 4)
            return full, badge_w, gap_w, box

        at_100 = equation_width(100)[0]
        size = max(18, min(int(height * 0.56), int(100 * width * 0.9 / at_100)))
        total, badge, gap, box_w = equation_width(size)
        while total > width * 0.9 and size > 18:  # rarely needed: rounding
            size -= 2
            total, badge, gap, box_w = equation_width(size)
        font = get_font(family, size)
        x = (width - total) / 2
        cy = height / 2 - 2
        shadow = "#070B1F"

        def number(text: str, left: float, fill: str) -> float:
            w = text_width(family, size, text)
            canvas.create_text(left + w / 2 + 3, cy + 5, text=text, font=font,
                               fill=shadow, tags="qcontent")
            canvas.create_text(left + w / 2, cy, text=text, font=font, fill=fill,
                               tags="qcontent")
            return left + w

        x = number(str(first), x, COLORS["text"]) + gap
        canvas.create_oval(x, cy - badge / 2 + 4, x + badge, cy + badge / 2 + 4,
                           fill=mix(accent, "#000000", 0.45), outline="", tags="qcontent")
        canvas.create_oval(x, cy - badge / 2, x + badge, cy + badge / 2, fill=accent,
                           outline="", tags="qcontent")
        canvas.create_oval(x + badge * 0.18, cy - badge * 0.38, x + badge * 0.5,
                           cy - badge * 0.12, fill=mix(accent, "#FFFFFF", 0.4),
                           outline="", tags="qcontent")
        canvas.create_text(x + badge / 2, cy - 1,
                           text=symbol, font=get_font(family, int(size * 0.7)),
                           fill=COLORS["background"], tags="qcontent")
        x += badge + gap
        x = number(str(second), x, COLORS["text"]) + gap
        x = number("=", x, COLORS["muted"]) + gap

        box_colors = {
            "idle": (COLORS["yellow"], "#0E1330", COLORS["yellow"]),
            "live": (COLORS["blue"], "#0E1330", COLORS["text"]),
            "right": (COLORS["green"], COLORS["green"], COLORS["background"]),
            "wrong": (COLORS["red"], "#0E1330", COLORS["red"]),
        }
        outline, fill, text_fill = box_colors[state]
        top, bottom = cy - size * 0.6, cy + size * 0.6
        round_rect(canvas, x, top, x + box_w, bottom, size * 0.25, fill=fill,
                   outline=outline, width=4, dash=(8, 5) if state == "idle" else (),
                   tags="qcontent")
        canvas.create_text(x + box_w / 2, cy, text=answer_text, font=font,
                           fill=text_fill, tags="qcontent")
        self.answer_box_center = (x + box_w / 2, cy)
        canvas.tag_raise("confetti")

    def _slide_in_question(self, when_done: Callable[[], None] | None = None) -> None:
        if self.slide_job is not None:
            self.root.after_cancel(self.slide_job)
            self.slide_job = None
        canvas = self.question_canvas
        distance = max(40, canvas.winfo_width() * 0.25)
        steps = 9 if LITE else 12
        canvas.move("qcontent", distance, 0)

        def step(frame: int = 1) -> None:
            self.slide_job = None
            remaining = distance * (1 - (1 - (frame / steps)) ** 3)
            previous = distance * (1 - (1 - ((frame - 1) / steps)) ** 3)
            canvas.move("qcontent", -(remaining - previous), 0)
            if frame < steps:
                self.slide_job = self.root.after(22 if LITE else 18,
                                                 lambda: step(frame + 1))
            elif when_done is not None:
                when_done()

        self.slide_job = self.root.after(22 if LITE else 18, step)

    def _shake(self, tag: str = "qcontent") -> None:
        if self.shake_job is not None:
            self.root.after_cancel(self.shake_job)
        offsets = [10, -20, 16, -12, 8, -4, 2]

        def step(index: int = 0) -> None:
            self.shake_job = None
            if index < len(offsets):
                self.question_canvas.move(tag, offsets[index], 0)
                self.shake_job = self.root.after(35, lambda: step(index + 1))

        step()

    # ---------------------------------------------------------- result screen
    def _build_result_screen(self) -> None:
        screen = self._new_screen("result")
        self.result_backdrop, content, self.result_sky = self._card(screen, "result")
        self.result_content = content
        panel = COLORS["panel"]
        content.configure(padx=30, pady=8)

        self.result_stars = tk.Canvas(content, bg=panel, highlightthickness=0,
                                      width=420, height=44)
        self.result_stars.pack()
        self.result_message = tk.Label(content, text="", fg=COLORS["yellow"], bg=panel)
        self.result_message.pack()
        self.result_label = tk.Label(content, text="", fg=COLORS["text"], bg=panel,
                                     justify="center")
        self.result_label.pack()
        self.result_time_label = tk.Label(content, text="", fg=COLORS["blue"], bg=panel)
        self.result_time_label.pack(pady=(0, 2))
        self.result_rank_label = tk.Label(content, text="", fg=COLORS["green"], bg=panel)
        self.result_rank_label.pack(pady=(0, 6))
        columns = tk.Frame(content, bg=panel)
        columns.pack()
        self.review_left = tk.Label(columns, text="", fg=COLORS["text"], bg=panel,
                                    justify="left", anchor="n")
        self.review_left.pack(side="left", padx=(0, 26), anchor="n")
        self.review_right = tk.Label(columns, text="", fg=COLORS["text"], bg=panel,
                                     justify="left", anchor="n")
        self.review_right.pack(side="left", anchor="n")
        self.review_label = self.review_left
        result_buttons = tk.Frame(content, bg=panel)
        result_buttons.pack(pady=(10, 4))
        self.again_button = self._action_button(
            result_buttons, "Play again", self.start_quiz, COLORS["green"])
        self.again_button.configure(bg=panel)
        self.again_button.pack(side="left", padx=(0, 12))
        self.result_records_button = self._action_button(
            result_buttons, "Record board", lambda: self.show_records("result"),
            COLORS["yellow"])
        self.result_records_button.configure(bg=panel)
        self.result_records_button.pack(side="left")
        self.result_confetti = Confetti(self.result_backdrop, self.root)
        self.result_zip = Mascot(self.result_backdrop, 100, 260, 50, "zip_result")
        self.result_backdrop.bind("<Configure>", self._on_result_resize)

    # ------------------------------------------------- name + record board
    def _build_name_screen(self) -> None:
        """After the 10th question: the player writes their name one letter
        at a time with a finger (like the answers), or uses the letter keys."""
        screen = self._new_screen("name")
        self.name_backdrop, content, self.name_sky = self._card(screen, "name")
        self.name_content = content
        panel = COLORS["panel"]
        content.configure(padx=22, pady=8)
        self.name_headline = tk.Label(content, text="You did it!", fg=COLORS["yellow"], bg=panel)
        self.name_headline.pack()
        self.name_prompt = tk.Label(content, text="", fg=COLORS["text"], bg=panel)
        self.name_prompt.pack(pady=(0, 6))
        self.name_box = tk.Label(content, text="", fg=COLORS["ink"], bg=COLORS["paper"],
                                 width=NAME_MAX + 2, highlightthickness=4,
                                 highlightbackground=COLORS["blue"])
        self.name_box.pack(pady=(0, 8))
        self.name_small_buttons: list[PillButton] = []
        self.name_big_buttons: list[PillButton] = []

        def button(parent: tk.Widget, text: str, command: Callable[[], None], color: str,
                   small: bool = False) -> PillButton:
            b = self._action_button(parent, text, command, color)
            b.configure(bg=panel)
            (self.name_small_buttons if small else self.name_big_buttons).append(b)
            return b

        # --- write mode: a pad for one letter, buttons beside it
        self.name_write_area = tk.Frame(content, bg=panel)
        self.name_pad = tk.Canvas(self.name_write_area, bg=COLORS["paper"],
                                  highlightthickness=4, highlightbackground=COLORS["green"],
                                  cursor="pencil")
        self.name_pad.pack(side="left", padx=(0, 14))
        self.name_pad.bind("<ButtonPress-1>", self._name_pen_down)
        self.name_pad.bind("<B1-Motion>", self._name_pen_move)
        self.name_pad.bind("<ButtonRelease-1>", self._name_pen_up)
        self.name_pad.bind("<Configure>", lambda _e: self._draw_name_pad_guides())
        side = tk.Frame(self.name_write_area, bg=panel)
        side.pack(side="left", fill="y")
        self.name_fix_row = tk.Frame(side, bg=panel)
        self.name_fix_row.pack(pady=(0, 8))
        self.name_fix_label = tk.Label(self.name_fix_row, text="", fg=COLORS["muted"], bg=panel)
        self.name_fix_label.pack(side="left", padx=(0, 6))
        self.name_fix_buttons = [
            button(self.name_fix_row, " ", lambda i=i: self._fix_last_letter(i),
                   COLORS["yellow"], small=True) for i in range(3)]
        for row_items in ((("Delete", self._delete_name_letter, COLORS["pink"]),
                           ("Save", self._save_name, COLORS["green"])),
                          (("Skip", self._skip_name, COLORS["purple"]),
                           ("ABC keys", lambda: self._set_name_mode("keys"), COLORS["orange"]))):
            line = tk.Frame(side, bg=panel)
            line.pack(pady=(0, 8))
            for text, command, color in row_items:
                button(line, text, command, color).pack(side="left", padx=4)
        self.name_tips = tk.Label(side, text="Draw   _  space     \u2713  save\n"
                                  ". . .  skip     scribble  delete",
                                  fg=COLORS["muted"], bg=panel, justify="left")
        self.name_tips.pack(pady=(2, 0))

        # --- keys mode: big letter keys
        self.name_keys_area = tk.Frame(content, bg=panel)
        self.name_keys: list[PillButton] = []
        for row in KEYBOARD_ROWS:
            line = tk.Frame(self.name_keys_area, bg=panel)
            line.pack(pady=(0, 4))
            for letter in row:
                key = PillButton(line, letter, lambda c=letter: self._press_name_key(c),
                                 COLORS["blue"], self.font_family, panel)
                key.pack(side="left", padx=2)
                self.name_keys.append(key)
        bottom = tk.Frame(self.name_keys_area, bg=panel)
        bottom.pack(pady=(4, 2))
        for text, command, color in (("Space", lambda: self._press_name_key(" "), COLORS["blue"]),
                                     ("Delete", self._delete_name_letter, COLORS["pink"]),
                                     ("Write", lambda: self._set_name_mode("write"), COLORS["orange"]),
                                     ("Skip", self._skip_name, COLORS["purple"]),
                                     ("Save", self._save_name, COLORS["green"])):
            button(bottom, text, command, color).pack(side="left", padx=4)
        self._set_name_mode("write")
        self._show_letter_fixes([])
        self.name_backdrop.bind("<Configure>", self._on_name_resize)

    def _set_name_mode(self, mode: str) -> None:
        self.name_mode = mode
        self._clear_name_pad()
        if mode == "keys":
            self.name_write_area.pack_forget()
            self.name_keys_area.pack()
            self.name_prompt.configure(text="Type your name for the record board")
        else:
            self.name_keys_area.pack_forget()
            self.name_write_area.pack()
            self.name_prompt.configure(
                text="Write your name for the record board, one big letter at a time")
        self._layout_name()

    # --- writing letters with a finger
    def _name_pen_width(self) -> float:
        return max(5.0, 9 * self.scale)

    def _draw_name_pad_guides(self) -> None:
        pad = self.name_pad
        pad.delete("guide")
        w, h = pad.winfo_width(), pad.winfo_height()
        if w < 20:
            return
        for y in (0.2, 0.8):
            pad.create_line(14, h * y, w - 14, h * y, fill="#D5DCF0", dash=(6, 6), tags="guide")
        if not self.name_strokes:
            pad.create_text(w / 2, h / 2, text="write a letter", fill="#B9C2DE",
                            font=self._font(15), tags=("guide", "guidetext"))
        pad.tag_lower("guide")

    def _clear_name_pad(self) -> None:
        if self.name_read_job is not None:
            self.root.after_cancel(self.name_read_job)
            self.name_read_job = None
        self.name_read_token += 1
        self.name_strokes = []
        self.name_pad.delete("all")
        self._draw_name_pad_guides()

    def _name_pen_down(self, event: tk.Event) -> None:
        if self.name_read_job is not None:          # still the same letter
            self.root.after_cancel(self.name_read_job)
            self.name_read_job = None
        self.name_read_token += 1
        self.name_pad.delete("guidetext")
        self.name_strokes.append([(event.x, event.y)])
        r = self._name_pen_width() / 2
        self.name_pad.create_oval(event.x - r, event.y - r, event.x + r, event.y + r,
                                  fill=COLORS["ink"], outline="", tags="ink")

    def _name_pen_move(self, event: tk.Event) -> None:
        if not self.name_strokes:
            return
        stroke = self.name_strokes[-1]
        px, py = stroke[-1]
        if abs(event.x - px) + abs(event.y - py) < 2:
            return
        stroke.append((event.x, event.y))
        self.name_pad.create_line(px, py, event.x, event.y, fill=COLORS["ink"],
                                  width=self._name_pen_width(), capstyle=tk.ROUND, tags="ink")

    def _name_pen_up(self, _event: tk.Event) -> None:
        if self.name_strokes and is_scribble(self.name_strokes[-1]):
            # Scribble: rub out the letter being written, or the last letter.
            had_letter = len(self.name_strokes) > 1
            self._clear_name_pad()
            if not had_letter:
                self._delete_name_letter()
            return
        if self.name_strokes:
            self.name_read_job = self.root.after(NAME_READ_DELAY_MS, self._read_name_letter)

    def _read_name_letter(self) -> None:
        self.name_read_job = None
        strokes = [st[:] for st in self.name_strokes if st]
        if not strokes:
            return
        gesture = name_gesture(strokes, self.name_pad.winfo_width(),
                               self.name_pad.winfo_height())
        if gesture is not None:
            self._clear_name_pad()
            if gesture == "space":
                self._show_letter_fixes([])
                self._type_name_char(" ")
            elif gesture == "save":
                self._save_name()
            elif gesture == "skip":
                self._skip_name()
            return
        xs = [x for st in strokes for x, _ in st]
        ys = [y for st in strokes for _, y in st]
        if max(max(xs) - min(xs), max(ys) - min(ys)) < 12 * self.scale:
            self._clear_name_pad()       # just a dot or a tap
            return
        token = self.name_read_token

        def work() -> None:
            try:
                if self.letter_reader is None:
                    self.letter_reader = LetterReader()
                ranks = self.letter_reader.rank_letter(strokes)
                self.events.put(("letter_result", (token, [letter for _, letter in ranks[:4]])))
            except Exception as error:  # never leave the pad stuck
                print(f"Could not read the letter: {error}", file=sys.stderr)
                self.events.put(("letter_result", (token, [])))

        threading.Thread(target=work, daemon=True).start()

    def _on_letter_read(self, token: int, letters: list[str]) -> None:
        if token != self.name_read_token or self.screen != "name":
            return              # the child kept writing, or left the screen
        self._clear_name_pad()
        if not letters:
            return
        before = self.name_text
        self._type_name_char(letters[0], auto_case=True)
        added = self.name_text != before and len(self.name_text) > 0
        self._show_letter_fixes(letters[1:4] if added else [])

    def _show_letter_fixes(self, letters: list[str]) -> None:
        """"Not right?" buttons with the next best guesses for the last letter."""
        self.name_alternates = letters
        self.name_fix_label.configure(text="Not right?" if letters else "")
        for i, b in enumerate(self.name_fix_buttons):
            if i < len(letters):
                b.label = letters[i]
                b.redraw()
                if not b.winfo_ismapped():
                    b.pack(side="left", padx=3)
            else:
                b.pack_forget()

    def _fix_last_letter(self, index: int) -> None:
        if index >= len(self.name_alternates) or not self.name_text:
            return
        letter = self.name_alternates[index]
        self.name_text = self.name_text[:-1]
        self._type_name_char(letter, auto_case=True)
        self._show_letter_fixes([])

    def _on_name_resize(self, event: tk.Event) -> None:
        self.name_sky.resize(event.width, event.height)
        self._layout_name()

    def _layout_name(self) -> None:
        if self.name_backdrop.winfo_width() < 50:
            return
        self._draw_card_plate(self.name_backdrop, self.name_content,
                              int(12 * self.scale), COLORS["green"])

    def _draw_name(self) -> None:
        if self.name_prefilled and self.name_text:
            # The last player's name, shown "selected": a new letter replaces it.
            self.name_box.configure(text=self.name_text, bg=COLORS["blue"],
                                    fg=COLORS["background"])
        else:
            self.name_box.configure(text=self.name_text + "|", bg=COLORS["paper"],
                                    fg=COLORS["ink"])

    def _type_name_char(self, char: str, auto_case: bool = False) -> str | None:
        if self.screen != "name":
            return None
        if not char or not (char.isalnum() or char in " -'"):
            return None
        if self.name_prefilled:
            self.name_text, self.name_prefilled = "", False
        if char == " " and (not self.name_text or self.name_text.endswith(" ")):
            self._draw_name()
            return "break"
        if len(self.name_text) < NAME_MAX:
            starts_word = not self.name_text or self.name_text.endswith((" ", "-"))
            if auto_case:
                char = char.upper() if starts_word else char.lower()
            elif starts_word:
                char = char.upper()
            self.name_text += char
        self._draw_name()
        return "break"

    def _press_name_key(self, char: str) -> None:
        self._show_letter_fixes([])
        self._type_name_char(char, auto_case=True)

    def _delete_name_letter(self) -> None:
        self._show_letter_fixes([])
        if self.name_prefilled:
            self.name_text, self.name_prefilled = "", False
        else:
            self.name_text = self.name_text[:-1]
        self._draw_name()

    def _finish_quiz(self) -> None:
        """All 10 done: ask for a name before showing the result."""
        self._pause_clock()
        elapsed = self._clock_seconds()
        self.operation = None
        self.pending_result = {
            "seconds": round(elapsed, 1),
            "score": self.score,
            "mistakes": self.mistakes,
            "stars": self.speed_stars(elapsed),
        }
        self.name_text = self.player_name
        self.name_prefilled = bool(self.player_name)
        self._show_letter_fixes([])
        self._clear_name_pad()
        self.name_headline.configure(
            text=f"You did it!  {self.score} / {QUESTION_COUNT} in {self.format_time(elapsed)}")
        self._draw_name()
        self.show_screen("name")
        self._speak("You did it! Write your name for the record board.")

    def _save_name(self) -> None:
        if self.screen != "name" or self.pending_result is None:
            return
        name = " ".join(self.name_text.split())[:NAME_MAX] or "Player"
        record = dict(self.pending_result, name=name,
                      when=datetime.datetime.now().strftime("%Y-%m-%d %H:%M"))
        self.records = sort_records(self.records + [record])[:RECORDS_KEPT]
        self.player_name = name
        saved = save_records(self.records, name)
        self.last_record = record if any(r is record for r in self.records) else None
        self._show_result(saved=saved)

    def _skip_name(self) -> None:
        if self.screen != "name":
            return
        self.last_record = None
        self._show_result(saved=None)

    def _record_rank(self, record: dict | None) -> int | None:
        for index, item in enumerate(self.records):
            if item is record:
                return index + 1
        return None

    def _build_records_screen(self) -> None:
        screen = self._new_screen("records")
        self.records_backdrop, content, self.records_sky = self._card(screen, "records")
        self.records_content = content
        panel = COLORS["panel"]
        content.configure(padx=26, pady=8)
        self.records_title = tk.Label(content, text="Record board", fg=COLORS["yellow"], bg=panel)
        self.records_title.pack()
        self.records_sub = tk.Label(content, text="Fastest to finish all 10",
                                    fg=COLORS["muted"], bg=panel)
        self.records_sub.pack(pady=(0, 6))
        self.records_table = tk.Frame(content, bg=panel)
        self.records_table.pack()
        buttons = tk.Frame(content, bg=panel)
        buttons.pack(pady=(10, 4))
        self.records_play = self._action_button(buttons, "Play", self.start_quiz,
                                                COLORS["green"])
        self.records_back = self._action_button(buttons, "Back", self._records_go_back,
                                                COLORS["purple"])
        for button in (self.records_play, self.records_back):
            button.configure(bg=panel)
            button.pack(side="left", padx=6)
        self.records_backdrop.bind("<Configure>", self._on_records_resize)

    def _on_records_resize(self, event: tk.Event) -> None:
        self.records_sky.resize(event.width, event.height)
        self._layout_records()

    def _layout_records(self) -> None:
        if self.records_backdrop.winfo_width() < 50:
            return
        self._draw_card_plate(self.records_backdrop, self.records_content,
                              int(12 * self.scale), COLORS["yellow"])

    def _fill_records_table(self) -> None:
        table = self.records_table
        for child in table.winfo_children():
            child.destroy()
        panel = COLORS["panel"]
        rows = self.records[:RECORDS_SHOWN]
        if not rows:
            tk.Label(table, text="No records yet.\nFinish a quiz to get on the board!",
                     fg=COLORS["text"], bg=panel, font=self._font(18),
                     justify="center").grid(row=0, column=0, pady=12)
            return
        headings = ("", "Name", "Time", "Stars", "Mistakes", "Day")
        for column, heading in enumerate(headings):
            tk.Label(table, text=heading, fg=COLORS["muted"], bg=panel,
                     font=self._font(13)).grid(row=0, column=column, padx=8 * self.scale,
                                               sticky="w")
        medal = (COLORS["yellow"], "#D7DEF5", COLORS["orange"])
        for index, record in enumerate(rows):
            newest = record is self.last_record
            color = COLORS["green"] if newest else (
                medal[index] if index < 3 else COLORS["text"])
            mistakes = int(record.get("mistakes", 0))
            cells = (f"{index + 1}.", str(record.get("name", "")),
                     self.format_time(float(record.get("seconds", 0))),
                     f"{int(record.get('stars', 0))}/{STAR_COUNT}",
                     "none" if mistakes == 0 else str(mistakes),
                     str(record.get("when", ""))[:10])
            for column, text in enumerate(cells):
                tk.Label(table, text=text, fg=color, bg=panel,
                         font=self._font(16 if column < 3 else 14,
                                         "bold" if newest or column < 3 else "normal")
                         ).grid(row=index + 1, column=column, padx=8 * self.scale,
                                sticky="e" if column == 0 else "w")

    def show_records(self, back_to: str = "welcome") -> None:
        if self.counting_down:
            return
        self.records_back_to = back_to
        self._fill_records_table()
        self.show_screen("records")
        self._layout_records()

    def _records_go_back(self) -> None:
        self.show_screen(self.records_back_to if self.records_back_to in self.screens
                         else "welcome")

    def _on_result_resize(self, event: tk.Event) -> None:
        self.result_sky.resize(event.width, event.height)
        self._layout_result()

    def _layout_result(self) -> None:
        backdrop = self.result_backdrop
        width, height = backdrop.winfo_width(), backdrop.winfo_height()
        if width < 50:
            return
        self._draw_card_plate(backdrop, self.result_content, int(14 * self.scale),
                              COLORS["yellow"])
        free = (width - self.result_content.winfo_reqwidth()) / 2
        radius = max(18.0, min(52.0 * self.scale, free * 0.34))
        self.result_zip.place(free / 2 + 4, height * 0.58, radius)
        backdrop.tag_raise("zip_result")

    def _draw_result_stars(self, earned: int) -> None:
        canvas = self.result_stars
        canvas.delete("all")
        width = int(canvas.cget("width"))
        height = int(canvas.cget("height"))
        size = min(height * 0.48, width / (STAR_COUNT * 2.3))
        step = width / STAR_COUNT
        for index in range(STAR_COUNT):
            cx, cy = step * (index + 0.5), height / 2
            if index < earned:
                canvas.create_polygon(star_points(cx + 1, cy + 3, size, size * 0.45),
                                      fill=mix(COLORS["yellow"], "#000000", 0.55), outline="")
                canvas.create_polygon(star_points(cx, cy, size, size * 0.45),
                                      fill=COLORS["yellow"], outline=COLORS["orange"], width=2)
            else:
                canvas.create_polygon(star_points(cx, cy, size, size * 0.45),
                                      fill=COLORS["panel_light"], outline=COLORS["muted"],
                                      width=1)

    @staticmethod
    def speed_stars(seconds: float) -> int:
        """10 stars up to 1:00, then one fewer for every extra 30 seconds."""
        slots = math.ceil(seconds / 30.0)
        return max(1, STAR_COUNT - max(0, slots - 2))

    @staticmethod
    def format_time(seconds: float) -> str:
        whole = int(round(seconds))
        return f"{whole // 60}:{whole % 60:02d}"

    # ------------------------------------------------------------ key handlers
    def _handle_enter_key(self, _event: tk.Event) -> str | None:
        if self.screen == "name":
            self._save_name()
            return "break"
        if self.screen in {"review", "result", "records"}:
            self.start_quiz()
            return "break"
        if self.screen == "question":
            self.check_answer()
            return "break"
        return None

    def _handle_digit_key(self, event: tk.Event) -> str | None:
        """Typing on a keyboard writes the digits into the answer pad."""
        if self.screen == "name":
            return self._type_name_char(event.char)
        if (self.screen != "question" or self.feedback_pending or self.reading
                or self.counting_down):
            return None
        if event.char and event.char in "0123456789":
            if self.strokes:            # typing replaces any finger writing
                self._cancel_live_read()
                self.canvas.delete("ink")
                self.strokes.clear()
            if len(self.typed_text) < 4:
                self.typed_text += event.char
            self._draw_typed()
            self._set_live_text(self.typed_text)
            return "break"
        return None

    def _handle_result_click(self, _event: tk.Event) -> str:
        self.start_quiz()
        return "break"

    def _handle_backspace(self, _event: tk.Event) -> str | None:
        if self.screen == "name":
            self._delete_name_letter()
            return "break"
        if self.screen == "question" and not self.feedback_pending and not self.reading:
            if self.typed_text:
                self.typed_text = self.typed_text[:-1]
                self._draw_typed()
                self._set_live_text(self.typed_text)
                return "break"
            if self.strokes:            # undo the last finger stroke
                self.strokes.pop()
                self._redraw_ink()
                self._schedule_live_read(0)
                return "break"
        self._go_back()
        return "break"

    def _go_back(self) -> None:
        if self.screen == "question":
            self._cancel_countdown()
            self._stop_speaking()
            self._pause_clock()
            self.reading = False
            self.question_token += 1
            self.feedback_pending = False
            self.operation = None
            self.show_screen("welcome")
        elif self.screen in {"review", "result"}:
            self.show_screen("welcome")
        elif self.screen == "records":
            self._records_go_back()

    def _on_pointer_motion(self, event: tk.Event) -> None:
        now = time.monotonic()
        if now - self.last_look < (0.08 if LITE else 0.03):
            return
        self.last_look = now
        pairs: list[tuple[Mascot, tk.Canvas]] = []
        if self.screen == "welcome":
            pairs.append((self.welcome_zip, self.welcome_backdrop))
        elif self.screen == "question":
            pairs.append((self.zip, self.zip_canvas))
        elif self.screen == "result":
            pairs.append((self.result_zip, self.result_backdrop))
        for mascot, canvas in pairs:
            if mascot.mood in {"happy", "oops"} and not mascot.blinking:
                mascot.look_towards(
                    event.x_root - (canvas.winfo_rootx() + mascot.cx),
                    event.y_root - (canvas.winfo_rooty() + mascot.cy),
                )

    # ---------------------------------------------------------------- screens
    def show_screen(self, name: str) -> None:
        same_screen = name == self.screen and self.screens[name].winfo_ismapped()
        if not same_screen:
            for screen in self.screens.values():
                screen.pack_forget()
            self.screens[name].pack(fill="both", expand=True)
        self.screen = name
        self.confetti.clear()
        self.result_confetti.clear()
        if self.animation_after_id is not None:
            self.root.after_cancel(self.animation_after_id)
            self.animation_after_id = None
        if name == "question":
            self.root.focus_set()
        elif name == "welcome":
            self.welcome_zip.set_mood("happy")
            self.root.focus_set()
        elif name in {"name", "records"}:
            self.root.focus_set()
        elif name == "result":
            self.root.focus_set()
            self.result_zip.set_mood("cheer")
            self.root.after(150, lambda: self.result_confetti.rain(
                max(300, self.result_backdrop.winfo_width())))
        if not same_screen:
            self.root.update_idletasks()
            size = (self.root.winfo_width(), self.root.winfo_height())
            if size != self.applied_size:
                self._apply_scale(*size)
            else:
                self._layout_screen()
        self._tick()

    def _layout_screen(self) -> None:
        """Lay out only the screen being shown (fonts and buttons are unchanged)."""
        if self.screen == "welcome":
            self._draw_bubbles()
            self._layout_welcome()
        elif self.screen == "result":
            self._layout_result()
        elif self.screen == "name":
            self._layout_name()
        elif self.screen == "records":
            self._layout_records()
        elif self.screen == "question":
            self._draw_progress()
            self._render_question()

    def _tick(self) -> None:
        self.animation_after_id = None
        self.tick_count += 1
        t = self.tick_count
        if self.screen == "welcome":
            self._tick_welcome(t)
        elif self.screen == "question":
            self._tick_question(t)
        elif self.screen == "result":
            if t % 2 == 0:
                self.result_sky.step()
        elif self.screen == "name":
            if t % 2 == 0:
                self.name_sky.step()
        elif self.screen == "records":
            if t % 2 == 0:
                self.records_sky.step()
        self.animation_after_id = self.root.after(TICK_MS, self._tick)

    def _tick_welcome(self, t: int) -> None:
        canvas = self.welcome_backdrop
        width, height = canvas.winfo_width(), canvas.winfo_height()
        if width <= 1:
            return
        if t % 2 == 0:
            self.welcome_sky.step()
        for bubble in ([] if LITE else self.bubbles):
            bubble["y"] = float(bubble["y"]) - float(bubble["speed"])
            drift = math.sin(t * 0.04 + float(bubble["phase"])) * 0.6
            if float(bubble["y"]) < -0.08:
                bubble["y"] = 1.08
                bubble["x"] = self._bubble_x()
            canvas.move(f"b{id(bubble)}", drift, -float(bubble["speed"]) * height)
        for main, shadow, cx, cy, phase in self.title_letters:
            lift = math.sin(t * 0.12 * TICK_MS / 40 + phase) * 4 * self.scale
            self.title_canvas.coords(main, cx, cy + lift)
            self.title_canvas.coords(shadow, cx + 3, cy + 4 + lift)
        bob = math.sin(t * 0.09 * TICK_MS / 40) * 5 * self.scale
        self.welcome_zip.place(self.welcome_zip.cx, height * 0.58 + bob)
        self._blink(self.welcome_zip, t)

    def _tick_question(self, t: int) -> None:
        target = self._rocket_target()
        self.rocket_x += (target - self.rocket_x) * 0.16
        if abs(target - self.rocket_x) < 0.5:
            self.rocket_x = target
        moving = abs(target - self.rocket_x) > 0.5
        if moving and t % 3 == 0:
            self._draw_progress()
        elif moving or not LITE:
            self._draw_rocket()  # flickering flame; skipped on a Pi when parked
        elif self.rocket_drawn_at != self.rocket_x:
            self._draw_rocket()
        self._blink(self.zip, t)
        self._update_clock_badge()

    # ------------------------------------------------------------ quiz clock
    def _clock_seconds(self) -> float:
        running = 0.0 if self.clock_since is None else time.monotonic() - self.clock_since
        return self.clock_total + running

    def _pause_clock(self) -> None:
        if self.clock_since is not None:
            self.clock_total += time.monotonic() - self.clock_since
            self.clock_since = None
        self._update_clock_badge()

    def _resume_clock(self) -> None:
        if self.clock_since is None and self.operation is not None:
            self.clock_since = time.monotonic()
        self._update_clock_badge()

    def _update_clock_badge(self) -> None:
        whole = int(self._clock_seconds())
        paused = self.clock_since is None
        text = f"Time {whole // 60}:{whole % 60:02d}" + ("  ||" if paused else "")
        if text != self.clock_shown:
            self.clock_shown = text
            self.timer_badge.configure(
                text=text, fg=COLORS["muted"] if paused else COLORS["blue"])

    def _blink(self, mascot: Mascot, t: int) -> None:
        if t == self.blink_at:
            mascot.blink(True)
        elif t == self.blink_at + 3:
            mascot.blink(False)
            self.blink_at = t + random.randint(50, 110)

    # ------------------------------------------------------------ fullscreen
    def _toggle_fullscreen(self, _event: tk.Event | None = None) -> str:
        if bool(self.root.attributes("-fullscreen")):
            self._leave_fullscreen()
        else:
            self._enter_fullscreen()
        return "break"

    def _leave_fullscreen(self, _event: tk.Event | None = None) -> str:
        self.root.attributes("-fullscreen", False)
        self.root.state("normal")
        self.root.geometry(self.windowed_geometry)
        return "break"

    def _enter_fullscreen(self) -> None:
        self.root.deiconify()
        self.root.update_idletasks()
        if sys.platform == "win32":
            self.root.state("zoomed")
        self.root.geometry(
            f"{self.root.winfo_screenwidth()}x{self.root.winfo_screenheight()}+0+0"
        )
        self.root.attributes("-fullscreen", True)
        self.root.update_idletasks()

    def _quit_hotkey(self, _event: tk.Event | None = None) -> str:
        if self.screen == "name" and _event is not None:
            self._type_name_char(_event.char)
            return "break"
        self.close()
        return "break"

    # ------------------------------------------------------------- resizing
    def _on_root_resize(self, event: tk.Event) -> None:
        if event.widget is not self.root or event.width < 300 or event.height < 180:
            return
        if (event.width, event.height) == self.applied_size:
            return
        self._apply_scale(event.width, event.height)

    def _apply_scale(self, width: int, height: int) -> None:
        if width < 300 or height < 180:
            return
        new_scale = max(0.45, min(2.0, min(width / BASE_WIDTH, height / BASE_HEIGHT)))
        self.scale = new_scale
        self.applied_size = (width, height)
        f = self._font
        self.welcome_subtitle.configure(font=f(19))
        self.start_button.resize(int(38 * new_scale), int(76 * new_scale))
        self.status_label.configure(font=f(13))
        self.progress_label.configure(font=f(15))
        self.level_label.configure(font=f(15))
        self.score_badge.configure(font=f(18))
        self.progress_bar.configure(height=int(44 * new_scale))
        self.feedback_label.configure(font=f(18), wraplength=int(width * 0.78))
        self.timer_badge.configure(font=f(18))
        # The answer pad takes about a third of the screen height; the three
        # buttons beside it share one width and fill the pad's height.
        pad_h = max(90, int(height * 0.36))
        self.canvas.configure(height=pad_h)
        gap = int(6 * new_scale)
        button_h = max(30, int((pad_h - 2 * gap) / 3 / 1.08))
        button_px = int(min(26 * new_scale, button_h * 0.48))
        side_buttons = (self.submit_button, self.hint_button, self.clear_button)
        same_width = max(b.natural_width(button_px, button_h) for b in side_buttons)
        same_width = max(same_width, int(width * 0.16))
        for button in side_buttons:
            button.resize(button_px, button_h, same_width)
        self.submit_button.pack_configure(pady=(0, gap))
        self.hint_button.pack_configure(pady=(0, gap))
        self.again_button.resize(int(24 * new_scale), int(48 * new_scale))
        zip_px = int(64 * new_scale)
        self.zip_canvas.configure(width=zip_px, height=zip_px)
        self.zip.place(zip_px / 2, zip_px * 0.52, zip_px * 0.34)
        self.result_label.configure(font=f(34))
        self.result_message.configure(font=f(24))
        self.result_time_label.configure(font=f(16))
        self.review_left.configure(font=f(15))
        self.review_right.configure(font=f(15))
        self.result_stars.configure(width=int(420 * new_scale), height=int(44 * new_scale))
        self.result_rank_label.configure(font=f(16))
        self.welcome_records_button.resize(int(18 * new_scale), int(38 * new_scale))
        self.result_records_button.resize(int(24 * new_scale), int(48 * new_scale))
        # Name screen: big square letter keys that fit the screen.
        self.name_headline.configure(font=f(24))
        self.name_prompt.configure(font=f(17))
        self.name_box.configure(font=f(30))
        key_h = max(28, int(min(46 * new_scale, height * 0.095)))
        key_px = int(key_h * 0.52)
        for key in self.name_keys:
            key.resize(key_px, key_h, int(key_h * 1.18))
        for button in self.name_big_buttons:
            button.resize(int(key_h * 0.5), key_h)
        for button in self.name_small_buttons:
            button.resize(int(key_h * 0.55), int(key_h * 0.9), int(key_h * 1.0))
        self.name_fix_label.configure(font=f(14))
        self.name_tips.configure(font=f(13))
        pad_h = max(120, int(min(190 * new_scale, height * 0.4)))
        self.name_pad.configure(width=int(pad_h * 1.45), height=pad_h)
        self.records_title.configure(font=f(28))
        self.records_sub.configure(font=f(15))
        self.records_play.resize(int(24 * new_scale), int(48 * new_scale))
        self.records_back.resize(int(24 * new_scale), int(48 * new_scale))
        if self.screen == "records":
            self._fill_records_table()
        if self.screen == "welcome":
            self._draw_bubbles()
            self._layout_welcome()
        elif self.screen == "result":
            self._layout_result()
        elif self.screen == "name":
            self._layout_name()
        elif self.screen == "records":
            self._layout_records()
        elif self.screen == "question":
            self._draw_progress()
            self._render_question()

    # ---------------------------------------------------------------- guides
    def _draw_guides(self, canvas: tk.Canvas, hint: str | None) -> None:
        canvas.delete("guide")
        width, height = canvas.winfo_width(), canvas.winfo_height()
        baseline = max(34, height - 22 * self.scale)
        canvas.create_line(10, baseline, max(10, width - 10), baseline,
                           fill=COLORS["paper_line"], dash=(4, 6), width=2, tags="guide")
        if hint is not None:
            canvas.create_text(width / 2, height / 2 - 4,
                               text=hint, font=self._font(26),
                               fill=COLORS["paper_line"], tags=("guide", "hint"))
        canvas.tag_lower("guide")

    def _draw_writing_guides(self) -> None:
        empty = not self.strokes and not self.typed_text and not self.old_ink
        self._draw_guides(self.canvas, "write or type your answer here" if empty else None)

    def _on_canvas_resize(self, _event: tk.Event) -> None:
        self._draw_writing_guides()
        self._draw_typed()

    def _draw_typed(self) -> None:
        canvas = self.canvas
        canvas.delete("typed")
        canvas.delete("hint")
        if self.typed_text:
            height = max(40, canvas.winfo_height())
            canvas.create_text(canvas.winfo_width() / 2, height / 2,
                               text=self.typed_text,
                               font=get_font(self.font_family, int(height * 0.62)),
                               fill=COLORS["ink"], tags="typed")
        elif not self.strokes:
            self._draw_writing_guides()

    def _pen_width(self) -> int:
        return max(6, int(9 * self.scale))

    def _draw_old_ink(self) -> None:
        """The last correct answer, faded, until it is scribbled away."""
        self.canvas.delete("old_ink")
        width = self._pen_width()
        faded = mix(COLORS["ink"], COLORS["paper"], 0.55)
        for stroke in self.old_ink:
            if len(stroke) > 1:
                self.canvas.create_line(*[c for p in stroke for c in p], fill=faded,
                                        width=width, capstyle=tk.ROUND,
                                        joinstyle=tk.ROUND, tags="old_ink")
            elif stroke:
                x, y = stroke[0]
                r = width / 2
                self.canvas.create_oval(x - r, y - r, x + r, y + r, fill=faded,
                                        outline="", tags="old_ink")
        self.canvas.tag_raise("old_ink", "guide")

    def _redraw_ink(self) -> None:
        self.canvas.delete("ink")
        self._draw_old_ink()
        width = self._pen_width()
        for stroke in self.strokes:
            if len(stroke) == 1:
                x, y = stroke[0]
                r = width / 2
                self.canvas.create_oval(x - r, y - r, x + r, y + r,
                                        fill=COLORS["ink"], outline="", tags="ink")
            else:
                self.canvas.create_line(*[c for p in stroke for c in p],
                                        fill=COLORS["ink"], width=width,
                                        capstyle=tk.ROUND, joinstyle=tk.ROUND,
                                        tags="ink")
        if not self.strokes and not self.typed_text:
            self._draw_writing_guides()

    def _handle_start_hotkey(self, _event: tk.Event) -> str | None:
        """S starts (or restarts) the game; it is not shown on the welcome screen."""
        if self.screen == "name":
            return self._type_name_char(_event.char)
        if self.screen in {"welcome", "result", "records"}:
            self.start_quiz()
            return "break"
        return None

    def _handle_hint_hotkey(self, _event: tk.Event) -> str | None:
        if self.screen == "name":
            return self._type_name_char(_event.char)
        if self.screen == "question":
            self.request_hint()
            return "break"
        return None

    # --------------------------------------------------------------- quiz flow
    def start_quiz(self) -> None:
        if self.counting_down:
            return
        self._stop_speaking()
        self.upcoming_question = None
        self.current_question = None
        self.operation = "Mixed"
        self.question_number = 0
        self.score = 0
        self.streak = 0
        self.mistakes = 0
        self.quiz_started = time.monotonic()
        self.clock_total = 0.0
        self.clock_since = None
        self.reading = False
        self.rocket_x = 20.0 * self.scale
        self.attempt_number = 0
        self.question_history.clear()
        self.feedback_pending = False
        self.score_badge.configure(text=f"★ 0 / {QUESTION_COUNT}")
        self.status_label.configure(
            text="Mixed maths quiz. Listen carefully and try your best!",
            fg=COLORS["muted"],
        )
        self.show_screen("question")
        self._start_countdown()

    # -------------------------------------------------------------- countdown
    COUNTDOWN = ("3", "2", "1", "Go!")
    COUNTDOWN_MS = 850

    def _start_countdown(self) -> None:
        """3, 2, 1, Go! The quiz screen is already up behind it, so the Pi does
        all its heavy drawing now, and the first question's voice is made
        ready in advance. When Go! ends, question and voice arrive together."""
        self.counting_down = True
        self.question_canvas.delete("qframe", "qcontent")
        self.clear_canvas()
        self.progress_label.configure(text=f"Question 1 of {QUESTION_COUNT}")
        level_name, level_color, _rules = self._level(1)
        self.level_label.configure(text=f"Level: {level_name}", fg=level_color)
        self.feedback_label.configure(text="Get ready...", fg=COLORS["yellow"])
        self.zip.set_mood("happy")
        self._draw_progress()
        self._prepare_upcoming()
        self._countdown_step(0)

    def _countdown_step(self, index: int) -> None:
        self.countdown_job = None
        if self.screen != "question" or not self.counting_down:
            self.counting_down = False
            return
        if index >= len(self.COUNTDOWN):
            self.question_canvas.delete("countdown")
            self.counting_down = False
            self._next_question()
            return
        label = self.COUNTDOWN[index]
        self._draw_countdown(label, index)
        self._speak(label if label != "Go!" else "Go!")
        self.countdown_job = self.root.after(self.COUNTDOWN_MS,
                                             lambda: self._countdown_step(index + 1))

    def _draw_countdown(self, label: str, index: int) -> None:
        canvas = self.question_canvas
        canvas.delete("countdown")
        width, height = canvas.winfo_width(), canvas.winfo_height()
        if width < 60 or height < 60:
            return
        color = (COLORS["red"], COLORS["orange"], COLORS["yellow"], COLORS["green"])[index % 4]
        radius = 28 * self.scale
        round_rect(canvas, 4, 4, width - 8, height - 8, radius,
                   fill=COLORS["panel"], outline=color, width=4, tags="countdown")
        r = min(height * 0.42, width * 0.3)
        cx, cy = width / 2, height / 2
        canvas.create_oval(cx - r, cy - r + 4, cx + r, cy + r + 4,
                           fill=mix(color, "#000000", 0.45), outline="", tags="countdown")
        canvas.create_oval(cx - r, cy - r, cx + r, cy + r,
                           fill=color, outline="", tags="countdown")
        size = int(r * (0.9 if label == "Go!" else 1.3))
        canvas.create_text(cx, cy, text=label, font=get_font(self.font_family, size),
                           fill=COLORS["background"], tags="countdown")

    def _cancel_countdown(self) -> None:
        self.counting_down = False
        if self.countdown_job is not None:
            self.root.after_cancel(self.countdown_job)
            self.countdown_job = None
        self.question_canvas.delete("countdown")

    def _question_text(self, question: tuple[int, str, int, int]) -> str:
        first, symbol, second, _answer = question
        spoken = {"+": "plus", "−": "minus", "×": "times", "÷": "divided by"}[symbol]
        return f"What is {first} {spoken} {second}?"

    def _prepare_upcoming(self) -> None:
        """Pick the next question now and make its voice file in the background,
        so it can be shown and spoken the instant it is needed."""
        if self.upcoming_question is not None or self.question_number >= QUESTION_COUNT:
            return
        self.upcoming_question = self._make_question(self.question_number + 1)
        if self.speech_program:
            text = self._question_text(self.upcoming_question)
            threading.Thread(target=self._voice_file, args=(text,), daemon=True).start()

    def _next_question(self) -> None:
        if self.question_number >= QUESTION_COUNT:
            self._finish_quiz()
            return

        self.question_number += 1
        self.question_token += 1
        self.feedback_pending = False
        self.attempt_number = 0
        self.hints_used = 0
        self.reading = False
        keep = ([s[:] for s in self.old_ink + self.strokes if s]
                if KEEP_CORRECT_INK else [])
        self.clear_canvas()
        if keep:
            self.old_ink = keep
            self.canvas.delete("hint")
            self._draw_old_ink()
        if self.old_ink:
            feedback = "Scribble to erase your last answer, then write the new one."
        elif self.speech_program:
            feedback = "Listen, then write or type your answer."
        else:
            feedback = (
                "Voice helper unavailable. Install espeak-ng to hear questions and feedback."
            )
        self.feedback_label.configure(text=feedback, fg=COLORS["muted"])
        self.zip.set_mood("think")
        self.progress_label.configure(
            text=f"Question {self.question_number} of {QUESTION_COUNT}"
        )
        self.score_badge.configure(text=f"★ {self.score} / {QUESTION_COUNT}")

        level_name, level_color, _rules = self._level()
        self.level_label.configure(text=f"Level: {level_name}", fg=level_color)
        self.current_question = self.upcoming_question or self._make_question()
        self.upcoming_question = None
        first, symbol, second, self.answer = self.current_question
        self.show_screen("question")
        self.root.update_idletasks()
        self._render_question()
        self._draw_progress()
        token = self.question_token

        def question_is_up() -> None:
            # Speak only once the question has finished sliding in, so the
            # voice never runs ahead of the picture on a slow Pi.
            if token != self.question_token or self.screen != "question":
                return
            self._resume_clock()     # the clock runs again once the question is up
            self._speak_question(first, symbol, second)
            # Use the quiet time while the child thinks to get the next one ready.
            self.root.after(400, self._prepare_upcoming)

        self.root.update_idletasks()
        self._slide_in_question(question_is_up)

    # ------------------------------------------------------------------ voice
    @staticmethod
    def _find_voice() -> tuple[str | None, str | None]:
        """Pick a voice for this computer.
        Raspberry Pi / Linux: espeak-ng made into a .wav, played with aplay.
        Windows laptop: espeak-ng if installed, otherwise the voice built into
        Windows (no install needed); sound is played with Python's winsound."""
        program = shutil.which("espeak-ng") or shutil.which("espeak")
        if sys.platform == "win32":
            if program is None:
                for folder in (os.environ.get("ProgramFiles", r"C:\Program Files"),
                               os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")):
                    candidate = os.path.join(folder, "eSpeak NG", "espeak-ng.exe")
                    if os.path.exists(candidate):
                        program = candidate
                        break
            if program is None and shutil.which("powershell"):
                program = WINDOWS_VOICE
            return program, (WINSOUND if program else None)
        return program, shutil.which("aplay")

    @staticmethod
    def _quiet_flags() -> dict:
        """Stop a black console window flashing up on Windows."""
        if sys.platform == "win32":
            return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}
        return {}

    def _play_winsound(self, wav: str) -> None:
        import wave
        import winsound
        try:
            with wave.open(wav, "rb") as sound:
                seconds = sound.getnframes() / float(sound.getframerate() or 1)
        except (OSError, EOFError, wave.Error):
            seconds = 3.0
        self.voice_stop.clear()
        winsound.PlaySound(wav, winsound.SND_FILENAME | winsound.SND_ASYNC
                           | winsound.SND_NODEFAULT)
        if self.voice_stop.wait(seconds + 0.1):   # cut off on purpose
            winsound.PlaySound(None, 0)

    def _voice_args(self) -> list[str]:
        args = ["-s", str(VOICE_SPEED)]
        if VOICE_NAME:
            args += ["-v", VOICE_NAME]
        return args

    def _voice_file(self, text: str) -> str | None:
        """Make (or reuse) a .wav file for this sentence. None = play directly."""
        if not self.audio_player or not self.speech_program:
            return None
        key = f"{self.speech_program}|{VOICE_NAME}|{VOICE_SPEED}|{text}"
        path = os.path.join(VOICE_CACHE, hashlib.md5(key.encode()).hexdigest() + ".wav")
        if os.path.exists(path):
            return path
        try:
            os.makedirs(VOICE_CACHE, exist_ok=True)
            part = f"{path}.{threading.get_ident()}.part"
            if self.speech_program == WINDOWS_VOICE:
                # Windows' own voice. Rate -10..10; about -1 matches VOICE_SPEED.
                rate = max(-10, min(10, round((VOICE_SPEED - 175) / 25)))
                quoted = text.replace("'", "''")
                out = part.replace("'", "''")
                script = (
                    "Add-Type -AssemblyName System.Speech;"
                    "$v = New-Object System.Speech.Synthesis.SpeechSynthesizer;"
                    f"$v.Rate = {rate};"
                    f"$v.SetOutputToWaveFile('{out}');"
                    f"$v.Speak('{quoted}');"
                    "$v.Dispose()"
                )
                subprocess.run(["powershell", "-NoProfile", "-NonInteractive",
                                "-Command", script],
                               check=True, capture_output=True, timeout=30,
                               **self._quiet_flags())
            else:
                subprocess.run([self.speech_program, *self._voice_args(), "-w", part, text],
                               check=True, capture_output=True, timeout=30,
                               **self._quiet_flags())
            os.replace(part, path)
            return path
        except (OSError, subprocess.SubprocessError):
            return None

    def _prepare_common_phrases(self) -> None:
        """Make the sentences that repeat a lot while the welcome screen is up."""
        for text in (*self.COUNTDOWN, *CORRECT_MESSAGES, "Not quite."):
            self._voice_file(text)

    def _speech_worker(self) -> None:
        while True:
            text = self.speech_queue.get()
            if text is None:
                return
            generation = self.speech_generation
            try:
                wav = self._voice_file(text)
                if generation != self.speech_generation:
                    continue  # cut off while the voice was being made
                if self.audio_player == WINSOUND:
                    if wav:
                        self._play_winsound(wav)
                    else:
                        self.events.put(("speech_error", "could not make the voice"))
                    continue
                if wav:
                    command = [self.audio_player, "-q", wav]
                else:
                    command = [self.speech_program, *self._voice_args(), text]
                with self.voice_lock:
                    self.voice_process = subprocess.Popen(
                        command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                        **self._quiet_flags())
                    process = self.voice_process
                process.wait(timeout=30)
                if process.returncode == 0 or self.voice_cut is process:
                    continue  # finished, or cut off on purpose
                if wav:
                    # aplay could not play here: use espeak-ng directly from now on.
                    print("aplay could not play; using espeak-ng directly", file=sys.stderr)
                    self.audio_player = None
                    self.speech_queue.put(text)
                else:
                    self.events.put(("speech_error", f"exit code {process.returncode}"))
            except (OSError, subprocess.SubprocessError, RuntimeError) as error:
                self.events.put(("speech_error", str(error)))

    def _stop_speaking(self) -> None:
        """Drop sentences still waiting and cut off the one playing now."""
        while True:
            try:
                self.speech_queue.get_nowait()
            except queue.Empty:
                break
        self.voice_stop.set()        # Windows: stop the sound playing now
        self.speech_generation += 1
        with self.voice_lock:
            process = self.voice_process
        if process is not None and process.poll() is None:
            self.voice_cut = process
            try:
                process.terminate()
            except OSError:
                pass

    def _speak(self, text: str, interrupt: bool = True) -> None:
        """Say something now. With interrupt=False it waits for the current
        sentence to finish (but anything older still waiting is dropped)."""
        if not self.speech_program:
            return
        if interrupt:
            self._stop_speaking()
        else:
            while True:
                try:
                    self.speech_queue.get_nowait()
                except queue.Empty:
                    break
        self.speech_queue.put(text)

    def _speak_question(self, first: int, symbol: str, second: int) -> None:
        spoken_symbol = {
            "+": "plus",
            "−": "minus",
            "×": "times",
            "÷": "divided by",
        }[symbol]
        self._speak(self._question_text((first, symbol, second, 0)), interrupt=False)

    def _level(self, number: int | None = None) -> tuple[str, str, dict]:
        number = self.question_number if number is None else number
        for last_question, name, color, rules in LEVELS:
            if number <= last_question:
                return name, color, rules
        _last, name, color, rules = LEVELS[-1]
        return name, color, rules

    def _make_question(self, number: int | None = None) -> tuple[int, str, int, int]:
        _name, _color, rules = self._level(number)
        operation = (
            random.choice(tuple(OPERATIONS))
            if self.operation == "Mixed"
            else self.operation
        )
        candidates: list[tuple[int, str, int, int]] = []
        if operation == "Addition":
            low, high = rules["add"]
            candidates = [
                (a, "+", b, a + b)
                for a in range(low, high + 1) for b in range(low, high + 1)
            ]
        elif operation == "Subtraction":
            low, high = rules["sub"]
            candidates = [
                (a, "−", b, a - b)
                for a in range(low, high + 1) for b in range(low, a)
            ]
        elif operation == "Multiplication":
            (a_low, a_high), (b_low, b_high) = rules["mul"]
            candidates = [
                (a, "×", b, a * b)
                for a in range(a_low, a_high + 1) for b in range(b_low, b_high + 1)
            ]
        elif operation == "Division":
            (d_low, d_high), (q_low, q_high) = rules["div"]
            candidates = [
                (d * q, "÷", d, q)
                for d in range(d_low, d_high + 1) for q in range(q_low, q_high + 1)
            ]
        else:
            raise ValueError(f"Unknown quiz operation: {operation}")

        # Keep every number (both operands and the answer) within 0-MAX_NUMBER.
        candidates = [
            question for question in candidates
            if max(question[0], question[2], question[3]) <= MAX_NUMBER
        ]

        available = [
            question
            for question in candidates
            if self._question_key(question) not in self.used_questions
        ]
        if not available:
            # Every question of this type has been used; reset only this pool.
            for question in candidates:
                self.used_questions.discard(self._question_key(question))
            available = candidates
        question = random.choice(available)
        self.used_questions.add(self._question_key(question))
        return question

    @staticmethod
    def _question_key(question: tuple[int, str, int, int]) -> tuple[str, int, int]:
        first, symbol, second, _answer = question
        if symbol in {"+", "×"} and second < first:
            first, second = second, first
        return symbol, first, second

    def check_answer(self) -> None:
        """The one Check button: checks typed digits, or reads the writing."""
        if (self.operation is None or self.feedback_pending or self.reading
                or self.counting_down):
            return
        if self.typed_text:
            self._record_answer(int(self.typed_text))
        elif self.strokes:
            if self.live_done == self.live_version and self.live_text:
                # The box already shows what was read: that is the answer.
                self._record_answer(int(self.live_text), read=True)
            else:
                self.read_handwriting()
        else:
            self.feedback_label.configure(
                text="Write or type your answer in the white pad first.",
                fg=COLORS["yellow"])
            self.zip.set_mood("think")

    # Older names, so anything that still calls them keeps working.
    def submit_typed_answer(self) -> None:
        self.check_answer()

    def read_handwriting(self) -> None:
        if self.operation is None or self.feedback_pending or self.reading:
            return
        if not self.strokes:
            self.check_answer()
            return
        self.reading = True
        self._pause_clock()      # reading time does not count
        token = self.question_token
        strokes = [stroke[:] for stroke in self.strokes]
        self.feedback_label.configure(text="Reading your writing...", fg=COLORS["blue"])
        self.zip.set_mood("think")
        threading.Thread(
            target=self._recognize_handwriting,
            args=(token, strokes, None),
            daemon=True,
        ).start()

    def _recognize_handwriting(self, token: int,
                               strokes: list[list[tuple[float, float]]],
                               expected: int | None) -> None:
        try:
            recognized = self.reader.read_live(strokes, self.live_cache)
            self.events.put(("ocr_result", (token, recognized)))
        except Exception as error:  # never leave the game stuck on "Reading..."
            self.events.put(("ocr_error", (token, f"Could not read that ({error}).")))

    def _begin_stroke(self, event: tk.Event) -> None:
        if self.feedback_pending or self.reading or self.counting_down:
            return
        self.canvas.delete("hint")
        if self.typed_text:          # writing replaces typed digits
            self.typed_text = ""
            self.canvas.delete("typed")
        self._cancel_live_read()     # wait until this stroke is finished
        if self._continues_last_line(event.x, event.y):
            stroke = self.strokes[-1]
            px, py = stroke[-1]
            stroke.append((event.x, event.y))
            self.canvas.create_line(px, py, event.x, event.y, fill=COLORS["ink"],
                                    width=self._pen_width(), capstyle=tk.ROUND,
                                    tags="ink")
            return
        self.strokes.append([(event.x, event.y)])
        r = self._pen_width() / 2
        self.canvas.create_oval(
            event.x - r, event.y - r, event.x + r, event.y + r,
            fill=COLORS["ink"], outline="", tags="ink")

    def _continue_stroke(self, event: tk.Event) -> None:
        if not self.strokes or self.feedback_pending or self.reading:
            return
        stroke = self.strokes[-1]
        previous = stroke[-1]
        current = (event.x, event.y)
        if abs(current[0] - previous[0]) + abs(current[1] - previous[1]) < 2:
            return  # skip tiny moves: fewer points = faster drawing and reading
        stroke.append(current)
        self.canvas.create_line(
            previous[0], previous[1], current[0], current[1],
            fill=COLORS["ink"], width=self._pen_width(),
            capstyle=tk.ROUND, tags="ink",
        )

    # ------------------------------------------------- two-finger swipe clear
    def _swipe_clear(self, source: str) -> None:
        """Wipe the answer pad (two-finger swipe, scroll, Delete or button)."""
        now = time.monotonic()
        if now - self.last_swipe_clear < 0.6:
            return
        if (self.screen != "question" or self.feedback_pending or self.reading
                or self.counting_down):
            return
        if not self.strokes and not self.typed_text and not self.old_ink:
            return
        self.last_swipe_clear = now
        self.screen_stroke = False       # ignore the rest of the finger's movement
        self.clear_canvas()
        self.feedback_label.configure(text="Cleared! Now write your answer.", fg=COLORS["blue"])

    def _on_scroll(self, event: tk.Event) -> None:
        """Laptop: a two-finger swipe on the touchpad arrives as scrolling."""
        if not SWIPE_CLEAR or self.screen != "question":
            return
        now = time.monotonic()
        if now - self.scroll_time > 0.6:
            self.scroll_amount = 0.0
        self.scroll_time = now
        step = abs(getattr(event, "delta", 0) or 120)
        if sys.platform == "darwin":
            step *= 40               # Mac sends small numbers
        self.scroll_amount += step
        if self.scroll_amount >= 240:    # about two wheel clicks
            self.scroll_amount = 0.0
            self._swipe_clear("scroll")

    def _start_swipe_watch(self) -> str:
        """Pi: watch the IR frame's raw touches in the background, because the
        normal screen input only passes on one finger."""
        if not SWIPE_CLEAR:
            return ""
        if sys.platform == "win32":
            def run() -> None:
                try:
                    _windows_touch_watch(lambda: self.events.put(("swipe_clear", "touch")))
                except Exception as error:
                    print(f"Two-finger clear off on Windows: {error}", file=sys.stderr)
            threading.Thread(target=run, daemon=True).start()
            return "Two-finger clear: starting (Windows)..."
        if evdev is None:
            if sys.platform.startswith("linux"):
                return ("Two-finger clear off: install with "
                        "sudo apt install python3-evdev")
            return ""
        threading.Thread(target=self._swipe_watch_loop, daemon=True).start()
        return "Two-finger clear: looking for the touch frame..."

    @staticmethod
    def _multitouch_devices() -> list:
        found = []
        for path in evdev.list_devices():
            try:
                device = evdev.InputDevice(path)
                axes = dict(device.capabilities().get(evdev.ecodes.EV_ABS, []))
            except OSError:
                continue
            if evdev.ecodes.ABS_MT_POSITION_Y in axes:
                found.append(device)
            else:
                device.close()
        return found

    def _swipe_watch_loop(self) -> None:
        import select
        reported = False
        while True:
            devices = self._multitouch_devices()
            if not devices:
                if not reported:
                    print("Two-finger clear: no multi-touch frame found "
                          "(is the IR frame plugged in? is the user in the 'input' group?)",
                          file=sys.stderr)
                    reported = True
                time.sleep(3)
                continue
            for device in devices:
                print(f"Two-finger clear: watching {device.name} ({device.path})",
                      file=sys.stderr)
            reported = False
            trackers = {device.fd: _SwipeTracker(device) for device in devices}
            try:
                while True:
                    ready, _, _ = select.select(list(trackers), [], [], 5)
                    for fd in ready:
                        tracker = trackers[fd]
                        for event in tracker.device.read():
                            if tracker.feed(event):
                                self.events.put(("swipe_clear", "touch"))
            except OSError:
                print("Two-finger clear: touch frame unplugged, looking again...",
                      file=sys.stderr)
                for tracker in trackers.values():
                    try:
                        tracker.device.close()
                    except OSError:
                        pass
                time.sleep(2)

    # -------------------------------------------- writing on the whole screen
    # With the IR frame (or a mouse on a laptop) you can write anywhere on the
    # question screen, even up near the question: the ink lands in the answer
    # pad, shrunk to fit. Writing inside the pad works exactly as before, and
    # taps that start on a button still press the button.
    def _from_screen(self, event: tk.Event) -> object | None:
        if self.screen != "question" or self.current_question is None:
            return None
        widget = event.widget
        if widget is self.canvas or isinstance(widget, PillButton):
            return None
        if not isinstance(widget, tk.Misc) or widget.winfo_toplevel() is not self.root:
            return None
        root_x, root_y = self.root.winfo_rootx(), self.root.winfo_rooty()
        root_w, root_h = max(1, self.root.winfo_width()), max(1, self.root.winfo_height())
        pad_w, pad_h = max(1, self.canvas.winfo_width()), max(1, self.canvas.winfo_height())
        # Same scale both ways so digits keep their shape; centred in the pad.
        scale = min(pad_w / root_w, pad_h / root_h) * 0.94
        left = (pad_w - root_w * scale) / 2
        top = (pad_h - root_h * scale) / 2
        x = left + (event.x_root - root_x) * scale
        y = top + (event.y_root - root_y) * scale
        return type("PadPoint", (), {"x": x, "y": y})()

    def _screen_press(self, event: tk.Event) -> None:
        point = self._from_screen(event)
        self.screen_stroke = point is not None
        if point is not None:
            self._begin_stroke(point)

    def _screen_drag(self, event: tk.Event) -> None:
        if self.screen_stroke:
            point = self._from_screen(event)
            if point is not None:
                self._continue_stroke(point)

    def _screen_release(self, _event: tk.Event) -> None:
        if self.screen_stroke:
            self.screen_stroke = False
            self._end_stroke()

    def _continues_last_line(self, x: float, y: float) -> bool:
        """A marker tip that blinked off for a moment: carry on the same line."""
        lift, self.last_lift = self.last_lift, None
        if not STITCH_MS or lift is None or not self.strokes:
            return False
        when, lx, ly = lift
        near = max(12.0, self.canvas.winfo_height() * STITCH_DISTANCE)
        return (time.monotonic() - when) * 1000 <= STITCH_MS and \
            math.hypot(x - lx, y - ly) <= near

    def _end_stroke(self, _event: tk.Event | None = None) -> None:
        if self.strokes and self.strokes[-1]:
            x, y = self.strokes[-1][-1]
            self.last_lift = (time.monotonic(), x, y)
        if self.strokes and not self.feedback_pending and not self.reading:
            if SCRIBBLE_ERASE and is_scribble(self.strokes[-1]):
                self.last_swipe_clear = 0.0
                self.strokes.pop()           # the scribble itself
                if not self.strokes and not self.typed_text and not self.old_ink:
                    self.strokes.append([(0.0, 0.0)])  # so the clear still runs
                self._swipe_clear("scribble")
                self._flash_pad()
                return
            self._schedule_live_read()

    def _flash_pad(self) -> None:
        """Quick pink flash on the pad border so the child sees it was erased."""
        self.canvas.configure(highlightbackground=COLORS["pink"])
        self.root.after(350, lambda: self.canvas.configure(
            highlightbackground=COLORS["blue"]))

    # ----------------------------------------------------- live reading
    def _cancel_live_read(self) -> None:
        self.live_version += 1       # any reading still running is now stale
        if self.live_job is not None:
            self.root.after_cancel(self.live_job)
            self.live_job = None

    def _schedule_live_read(self, delay: int = 120) -> None:
        """Read the writing shortly after the pen lifts (a 4 or 5 is often two
        strokes, so a short wait avoids flashing a half-written digit)."""
        self._cancel_live_read()
        self.live_job = self.root.after(delay, self._start_live_read)

    def _start_live_read(self) -> None:
        self.live_job = None
        if not self.strokes:
            self._set_live_text("")
            return
        version = self.live_version
        token = self.question_token
        strokes = [stroke[:] for stroke in self.strokes]

        def work() -> None:
            try:
                text = self.reader.read_live(strokes, self.live_cache)
            except Exception:
                text = ""
            self.events.put(("live_read", (token, version, text)))

        threading.Thread(target=work, daemon=True).start()

    def _set_live_text(self, text: str) -> None:
        self.live_done = self.live_version
        if text != self.live_text:
            self.live_text = text
            if (self.screen == "question" and not self.feedback_pending
                    and self.current_question is not None and not self.counting_down):
                self._render_question()

    def clear_canvas(self) -> None:
        if self.reading:
            return
        self._cancel_live_read()
        self.canvas.delete("all")
        self.strokes.clear()
        self.typed_text = ""
        self.live_cache.clear()
        self.last_lift = None
        self.old_ink = []
        self._draw_writing_guides()
        self._set_live_text("")

    def _process_events(self) -> None:
        while True:
            try:
                event_type, payload = self.events.get_nowait()
            except queue.Empty:
                break

            if event_type == "letter_result":
                self._on_letter_read(*payload)
                continue
            if event_type == "swipe_clear":
                self._swipe_clear(str(payload))
                continue
            if event_type == "live_read":
                token, version, text = payload
                if (token == self.question_token and version == self.live_version
                        and self.strokes and not self.feedback_pending):
                    self._set_live_text(text)
                continue
            if event_type == "ocr_result":
                token, recognized = payload
                if token != self.question_token or self.operation is None:
                    continue
                self.reading = False
                if re.fullmatch(r"\d+", recognized):
                    self._record_answer(int(recognized), read=True)
                else:
                    self._resume_clock()
                    self.zip.set_mood("oops")
                    self.feedback_label.configure(
                        text="I couldn't read that. Write each number a bit bigger "
                        "with a small gap between them, or type it.",
                        fg=COLORS["yellow"],
                    )
            elif event_type == "ocr_error":
                token, message = payload
                if token == self.question_token:
                    self.reading = False
                    self._resume_clock()
                    self.zip.set_mood("oops")
                    self.feedback_label.configure(
                        text=f"{message} You can type your answer.", fg=COLORS["yellow"])
            elif event_type == "gpio_start":
                print("Start button pressed", file=sys.stderr)
                if self.screen in {"welcome", "result", "records"}:
                    self.start_quiz()
                elif self.screen == "name":
                    self._save_name()
            elif event_type == "gpio_hint":
                print("Hint button pressed", file=sys.stderr)
                if self.screen == "question":
                    self.request_hint()
            elif event_type == "speech_error":
                if self.screen == "question":
                    self.feedback_label.configure(
                        text=f"{self.feedback_label.cget('text')} "
                        "(Offline voice could not start; ask an adult to check espeak-ng.)"
                    )
        self.root.after(100, self._process_events)

    def _record_answer(self, submitted: int, read: bool = False) -> None:
        if self.feedback_pending or self.operation is None:
            return
        self.feedback_pending = True
        self._pause_clock()      # stays paused until the next question / retry
        correct = submitted == self.answer
        if correct:
            self.score += 1
            self.streak += 1
            first, symbol, second, _answer = self.current_question or (0, "+", 0, 0)
            self.question_history.append(
                f"{self.question_number}.  {first} {symbol} {second} = {self.answer}"
            )
            if self.streak >= 3:
                message = f"{self.streak} in a row! You're on fire!"
            else:
                message = random.choice(CORRECT_MESSAGES)
            self.feedback_label.configure(fg=COLORS["green"])
            self.zip.set_mood("cheer")
            self._render_question(str(self.answer), "right")
            x, y = self.answer_box_center
            self.confetti.burst(x, y, count=42)
            self._speak(message)
        else:
            self.streak = 0
            self.mistakes += 1
            self.attempt_number += 1
            hint = self._make_hint(min(self.attempt_number, 2))
            prefix = "Not quite. "
            seen = f"I read {submitted}. " if read else ""
            message = f"{seen}{prefix}{hint} Try again."
            self.feedback_label.configure(fg=COLORS["yellow"])
            self.zip.set_mood("oops")
            self._render_question(str(submitted), "wrong")
            self._shake()
            self._wipe_pad()         # clear the writing at once, ready to retry
            self._speak(f"{prefix}{hint} Try again.")
        self.feedback_label.configure(text=message)
        self.score_badge.configure(text=f"★ {self.score} / {QUESTION_COUNT}")
        token = self.question_token
        if correct:
            self.root.after(1300, lambda: self._advance_after_feedback(token))
        else:
            self.root.after(1600, lambda: self._retry_after_feedback(token))

    def _wipe_pad(self) -> None:
        self._cancel_live_read()
        self.canvas.delete("all")
        self.strokes.clear()
        self.typed_text = ""
        self.live_text = ""
        self.live_cache.clear()
        self.last_lift = None
        self.old_ink = []
        self._draw_writing_guides()

    def _advance_after_feedback(self, token: int) -> None:
        if token == self.question_token and self.feedback_pending:
            self._next_question()

    def _retry_after_feedback(self, token: int) -> None:
        if token != self.question_token or not self.feedback_pending:
            return
        self.feedback_pending = False
        self.reading = False
        self.clear_canvas()
        self._render_question()
        self.zip.set_mood("think")
        self._resume_clock()

    def request_hint(self) -> None:
        """Hint button: each press gives a bigger clue for the current question."""
        if self.screen != "question" or self.current_question is None:
            return
        if self.feedback_pending or self.reading or self.counting_down:
            return
        self.hints_used = min(self.hints_used + 1, 3)
        hint = self._make_hint(self.hints_used)
        label = "Hint" if self.hints_used < 3 else "Last hint"
        self.feedback_label.configure(text=f"{label}: {hint}", fg=COLORS["blue"])
        self.zip.set_mood("think")
        self._speak(hint)

    def _make_hint(self, level: int | None = None) -> str:
        if self.current_question is None:
            raise RuntimeError("There is no active question to hint.")
        first, symbol, second, answer = self.current_question
        if level is None:
            level = self.attempt_number
        if level >= 3:
            low = max(0, answer - random.randint(1, 3))
            return f"The answer is between {low} and {low + 5}."
        if symbol == "+":
            if level == 1:
                return f"Start at {first} and count up {second}."
            return f"Break {second} into tens and ones. Add the tens first."
        if symbol == "−":
            if level == 1:
                return f"Start at {second} and count up to {first}. Count the steps."
            return "Use jumps: reach the next ten, then count tens and leftover ones."
        if symbol == "×":
            if level == 1:
                return f"Think of {first} groups of {second}; add the groups together."
            return f"Skip-count by {second}, {first} times."
        if level == 1:
            return f"Think: what number times {second} makes {first}?"
        return f"Skip-count by {second} until you reach {first}, then count the jumps."

    def _show_result(self, saved: bool | None = None) -> None:
        self._pause_clock()
        result = self.pending_result or {}
        elapsed = float(result.get("seconds", self._clock_seconds()))
        self.operation = None
        stars = self.speed_stars(elapsed)
        if stars >= 10:
            headline = "Lightning fast"
        elif stars >= 8:
            headline = "Superstar"
        elif stars >= 5:
            headline = "Great job"
        else:
            headline = "Nice work"
        name = self.last_record.get("name") if self.last_record else (
            self.player_name if saved else "")
        headline = f"{headline}, {name}!" if name else f"{headline}!"
        if stars < 5:
            headline += " Beat your time!"
        mistakes = "no mistakes" if self.mistakes == 0 else (
            f"{self.mistakes} mistake" + ("" if self.mistakes == 1 else "s"))
        self.result_message.configure(text=headline)
        self.result_label.configure(text=f"{self.score} / {QUESTION_COUNT}")
        self.result_time_label.configure(
            text=f"Time {self.format_time(elapsed)}  -  {stars} of {STAR_COUNT} stars  -  {mistakes}")
        rank = self._record_rank(self.last_record)
        if saved is None:
            rank_text, rank_color = "", COLORS["muted"]
        elif rank == 1:
            rank_text, rank_color = "NEW RECORD! Number 1 on the record board!", COLORS["green"]
        elif rank is not None and rank <= RECORDS_SHOWN:
            rank_text, rank_color = f"You are number {rank} on the record board!", COLORS["green"]
        elif rank is not None:
            rank_text, rank_color = f"Saved! You are number {rank}. Go faster to reach the top {RECORDS_SHOWN}!", COLORS["blue"]
        else:
            rank_text, rank_color = "Saved!", COLORS["blue"]
        if saved is False:
            rank_text, rank_color = "Could not save the record board (see terminal).", COLORS["yellow"]
        self.result_rank_label.configure(text=rank_text, fg=rank_color)
        half = (len(self.question_history) + 1) // 2
        self.review_left.configure(text="\n".join(self.question_history[:half]))
        self.review_right.configure(text="\n".join(self.question_history[half:]))
        self.pending_result = None
        self.show_screen("result")
        self._draw_result_stars(stars)
        self._layout_result()
        if rank == 1 and saved:
            self._speak(f"New record! Well done {name}!")
        elif name:
            self._speak(f"Well done {name}!")

    def close(self) -> None:
        self._stop_speaking()
        self.speech_queue.put(None)
        for button in self.gpio_buttons:
            try:
                button.close()
            except Exception:
                pass
        if self.animation_after_id is not None:
            self.root.after_cancel(self.animation_after_id)
        self.root.destroy()


def main() -> None:
    root = tk.Tk()
    MathsQuiz(root)
    root.mainloop()


if __name__ == "__main__":
    main()