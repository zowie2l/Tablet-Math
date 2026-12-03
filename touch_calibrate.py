"""Touchscreen calibration for the ADS7846 resistive touch on a Raspberry Pi.

Run it on the Pi's own screen (not over SSH):
    python3 touch_calibrate.py

Tap the centre of each target (a fingernail or stylus is most accurate).
Then test it: touch anywhere and a dot shows where the corrected touch lands.
If the dots are under your finger, tap SAVE (or press Enter); press R to redo.
It saves the correction as ~/99-touch.rules. Install it with the two commands
it prints:
    sudo cp ~/99-touch.rules /etc/udev/rules.d/99-touch.rules
    sudo reboot

Press Esc to quit without saving.
"""
import fcntl
import math
import os
import queue
import select
import time
import statistics
import struct
import sys
import threading
import tkinter as tk

DEVICE_NAME = "ADS7846"
EVENT_FORMAT = "llHHi"                    # struct input_event on Linux
EVENT_SIZE = struct.calcsize(EVENT_FORMAT)
EV_KEY, EV_ABS = 1, 3
ABS_X, ABS_Y, BTN_TOUCH = 0, 1, 330
# Corners, centre, then the middle of each edge: 9 taps average out the
# unevenness of a resistive screen.
TARGETS = [(0.1, 0.1), (0.9, 0.1), (0.9, 0.9), (0.1, 0.9), (0.5, 0.5),
           (0.5, 0.1), (0.9, 0.5), (0.5, 0.9), (0.1, 0.5)]
RULE_PATH = os.path.expanduser("~/99-touch.rules")
BOUNCE_S = 0.3        # a lift shorter than this is part of the same tap
HOLD_S = 0.5          # a steady press this long counts as a tap, even if still down
MIN_APART = 250       # raw units: taps closer than this are "the same spot"


def find_device() -> str:
    if len(sys.argv) > 1:
        return sys.argv[1]
    with open("/proc/bus/input/devices", encoding="utf-8") as f:
        blocks = f.read().split("\n\n")
    for block in blocks:
        if DEVICE_NAME.lower() in block.lower():
            for line in block.splitlines():
                if line.startswith("H: Handlers="):
                    for word in line.split("=", 1)[1].split():
                        if word.startswith("event"):
                            return f"/dev/input/{word}"
    sys.exit("Could not find the ADS7846 touchscreen. Is the dtoverlay line in config.txt?")


def axis_range(fd: int, axis: int) -> tuple[int, int]:
    """Read min/max of an axis (EVIOCGABS). libinput uses these to normalise."""
    size = struct.calcsize("6i")
    request = (2 << 30) | (size << 16) | (ord("E") << 8) | (0x40 + axis)
    try:
        data = fcntl.ioctl(fd, request, bytes(size))
        _value, minimum, maximum = struct.unpack("6i", data)[:3]
        return minimum, maximum
    except OSError:
        return 0, 4095


def tap_position(xs: list[int], ys: list[int]) -> tuple[float, float]:
    """One position for a whole tap. The first readings are taken while the
    finger is still pressing down and drift, so use the later ones."""
    start = len(xs) // 3
    return statistics.median(xs[start:]), statistics.median(ys[start:])


def solve3(rows: list[tuple[float, float, float]], targets: list[float]) -> list[float]:
    """Least squares for target = a*x + b*y + c (normal equations, 3x3)."""
    m = [[0.0] * 3 for _ in range(3)]
    v = [0.0] * 3
    for row, t in zip(rows, targets):
        for i in range(3):
            v[i] += row[i] * t
            for j in range(3):
                m[i][j] += row[i] * row[j]
    # Gaussian elimination with partial pivoting
    for col in range(3):
        pivot = max(range(col, 3), key=lambda r: abs(m[r][col]))
        if abs(m[pivot][col]) < 1e-12:
            raise ValueError("taps were too close together")
        m[col], m[pivot] = m[pivot], m[col]
        v[col], v[pivot] = v[pivot], v[col]
        for r in range(3):
            if r != col:
                factor = m[r][col] / m[col][col]
                for c in range(col, 3):
                    m[r][c] -= factor * m[col][c]
                v[r] -= factor * v[col]
    return [v[i] / m[i][i] for i in range(3)]


def calibration_matrix(raw: list[tuple[float, float]], screen: list[tuple[float, float]],
                       x_range: tuple[int, int], y_range: tuple[int, int]) -> list[float]:
    rows = []
    for rx, ry in raw:
        nx = (rx - x_range[0]) / (x_range[1] - x_range[0])
        ny = (ry - y_range[0]) / (y_range[1] - y_range[0])
        rows.append((nx, ny, 1.0))
    top = solve3(rows, [s[0] for s in screen])
    bottom = solve3(rows, [s[1] for s in screen])
    return top + bottom


class Calibrator:
    def __init__(self, root: tk.Tk, device: str) -> None:
        self.root = root
        self.taps: queue.Queue = queue.Queue()
        try:
            self.fd = os.open(device, os.O_RDONLY)
        except PermissionError:
            sys.exit(f"No permission to read {device}.\n"
                     "Run:  sudo usermod -aG input $USER   then reboot and try again.")
        self.x_range = axis_range(self.fd, ABS_X)
        self.y_range = axis_range(self.fd, ABS_Y)
        self.raw: list[tuple[float, float]] = []
        self.index = 0
        self.matrix: list[float] | None = None
        self.dots: list[tuple[float, float]] = []
        self.message = ""
        self.last_ok = ""
        self.touching = False
        self.raw_text = ""
        # Cover the whole screen exactly: the touch maps to the whole screen.
        root.geometry(f"{root.winfo_screenwidth()}x{root.winfo_screenheight()}+0+0")
        root.attributes("-fullscreen", True)
        root.configure(bg="#0B1026", cursor="none")
        self.canvas = tk.Canvas(root, bg="#0B1026", highlightthickness=0)
        self.canvas.pack(fill="both", expand=True)
        root.bind("<Escape>", lambda _e: self.quit("Cancelled - nothing saved."))
        root.bind("<Return>", lambda _e: self.save() if self.matrix else None)
        root.bind("<KP_Enter>", lambda _e: self.save() if self.matrix else None)
        root.bind("<r>", lambda _e: self.restart())
        root.bind("<R>", lambda _e: self.restart())
        threading.Thread(target=self.read_device, daemon=True).start()
        root.after(300, self.draw)
        root.after(50, self.poll)

    def read_device(self) -> None:
        """Turn raw events into taps and send them to the screen code.

        A tap counts when you lift OR when you have pressed steadily for HOLD_S,
        whichever comes first. Resistive screens often lift for a moment in the
        middle of one press, so short lifts are joined into one tap."""
        x = y = None
        xs: list[int] = []
        ys: list[int] = []
        touching = False
        down_at = 0.0
        released_at: float | None = None
        sent = False                      # this press already produced its tap
        last_raw = 0.0
        while True:
            ready, _, _ = select.select([self.fd], [], [], 0.05)
            now = time.monotonic()
            if released_at is not None and now - released_at > BOUNCE_S:
                if xs and not sent:      # lifted: even a one-reading tap counts
                    self.taps.put(("tap", tap_position(xs, ys)))
                xs, ys, released_at, sent = [], [], None, False
                self.taps.put(("up", None))
            if touching and not sent and xs and now - down_at > HOLD_S:
                self.taps.put(("tap", tap_position(xs, ys)))
                sent = True
            if not ready:
                continue
            data = os.read(self.fd, EVENT_SIZE)
            if len(data) < EVENT_SIZE:
                continue
            _s, _us, etype, code, value = struct.unpack(EVENT_FORMAT, data)
            if etype == EV_ABS and code == ABS_X:
                x = value
            elif etype == EV_ABS and code == ABS_Y:
                y = value
            elif etype == EV_KEY and code == BTN_TOUCH:
                touching = bool(value)
                if touching:
                    if released_at is None:          # a brand new press
                        xs, ys, sent, down_at = [], [], False, now
                        self.taps.put(("down", None))
                    released_at = None
                else:
                    released_at = now
                continue
            if etype == 0 and touching and x is not None and y is not None:
                xs.append(x)
                ys.append(y)
                if now - last_raw > 0.1:
                    last_raw = now
                    self.taps.put(("raw", (x, y)))

    def draw(self) -> None:
        c = self.canvas
        c.delete("all")
        w, h = self.root.winfo_width(), self.root.winfo_height()
        if self.matrix is not None:
            self.draw_verify(w, h)
            return
        if self.index >= len(TARGETS):
            return
        tx, ty = TARGETS[self.index]
        x, y = tx * w, ty * h
        r = max(14, min(w, h) * 0.05)
        ring = "#51CF66" if self.touching else "#FFD43B"   # green = touch is arriving
        c.create_oval(x - r, y - r, x + r, y + r, outline=ring, width=3)
        c.create_line(x - r * 1.6, y, x + r * 1.6, y, fill=ring, width=2)
        c.create_line(x, y - r * 1.6, x, y + r * 1.6, fill=ring, width=2)
        c.create_oval(x - 3, y - 3, x + 3, y + 3, fill="#FF6B6B", outline="")
        c.create_text(w / 2, h * 0.32 if ty > 0.5 or ty == 0.5 else h * 0.68,
                      text=f"Tap the centre of the target  ({self.index + 1} of {len(TARGETS)})",
                      fill="white", font=("DejaVu Sans", max(10, int(h * 0.04)), "bold"))
        c.create_text(w / 2, (h * 0.32 if ty >= 0.5 else h * 0.68) + h * 0.07,
                      text="Press and hold still for a moment, then lift. Esc to cancel.",
                      fill="#9AA5CE", font=("DejaVu Sans", max(8, int(h * 0.03))))
        if self.last_ok and self.index > 0:
            c.create_text(w / 2, h * 0.06, text=f"OK  -  {self.last_ok}",
                          fill="#51CF66", font=("DejaVu Sans", max(7, int(h * 0.03)), "bold"))
        if self.message:
            c.create_text(w / 2, (h * 0.32 if ty >= 0.5 else h * 0.68) + h * 0.14,
                          text=self.message, fill="#FF8787",
                          font=("DejaVu Sans", max(8, int(h * 0.035)), "bold"))

    def show_raw(self) -> None:
        """Small live reading at the bottom: proof the touch is reaching here."""
        c = self.canvas
        c.delete("raw")
        w, h = self.root.winfo_width(), self.root.winfo_height()
        c.create_text(w / 2, h * 0.97, text=self.raw_text, tags="raw", fill="#6C7AA8",
                      font=("DejaVu Sans", max(7, int(h * 0.025))))

    def buttons(self, w: int, h: int) -> dict[str, tuple[float, float, float, float]]:
        # Between the middle and bottom rows of crosses, so nothing overlaps.
        return {"save": (w * 0.58, h * 0.60, w * 0.88, h * 0.76),
                "redo": (w * 0.12, h * 0.60, w * 0.42, h * 0.76)}

    def draw_verify(self, w: int, h: int) -> None:
        c = self.canvas
        c.create_text(w / 2, h * 0.21, text="Test it: touch anywhere",
                      fill="white", font=("DejaVu Sans", max(10, int(h * 0.045)), "bold"))
        c.create_text(w / 2, h * 0.29,
                      text="Touch the centre of a cross: a yellow dot should appear on it.",
                      fill="#9AA5CE", font=("DejaVu Sans", max(8, int(h * 0.03))))
        for x0, y0, x1, y1, label, color in (
                (*self.buttons(w, h)["save"], "SAVE  (Enter)", "#2ECC71"),
                (*self.buttons(w, h)["redo"], "REDO  (R)", "#FF922B")):
            c.create_rectangle(x0, y0, x1, y1, fill=color, outline="")
            c.create_text((x0 + x1) / 2, (y0 + y1) / 2, text=label, fill="#0B1026",
                          font=("DejaVu Sans", max(9, int(h * 0.04)), "bold"))
        for tx, ty in TARGETS:
            cx, cy, arm = tx * w, ty * h, max(8, min(w, h) * 0.035)
            c.create_line(cx - arm, cy, cx + arm, cy, fill="#3B4A7A", width=2)
            c.create_line(cx, cy - arm, cx, cy + arm, fill="#3B4A7A", width=2)
        misses = []
        for raw, target in zip(self.raw, TARGETS):
            px, py = self.corrected(*raw)
            misses.append(math.hypot((px - target[0]) * w, (py - target[1]) * h))
        if misses:
            c.create_text(w / 2, h * 0.36,
                          text=f"Average miss while calibrating: about {sum(misses) / len(misses):.0f} px",
                          fill="#9AA5CE", font=("DejaVu Sans", max(8, int(h * 0.03))))
        for sx, sy in self.dots[-12:]:
            r = max(6, min(w, h) * 0.02)
            c.create_oval(sx * w - r, sy * h - r, sx * w + r, sy * h + r,
                          fill="#FFD43B", outline="#0B1026", width=2)

    def corrected(self, rx: float, ry: float) -> tuple[float, float]:
        m = self.matrix or [1, 0, 0, 0, 1, 0]
        nx = (rx - self.x_range[0]) / (self.x_range[1] - self.x_range[0])
        ny = (ry - self.y_range[0]) / (self.y_range[1] - self.y_range[0])
        return m[0] * nx + m[1] * ny + m[2], m[3] * nx + m[4] * ny + m[5]

    def restart(self) -> None:
        self.raw, self.index, self.matrix, self.dots = [], 0, None, []
        self.message = ""
        self.last_ok = ""
        self.draw()

    def poll(self) -> None:
        try:
            while True:
                kind, tap = self.taps.get_nowait()
                if kind == "down" or kind == "up":
                    self.touching = kind == "down"
                    if kind == "up":
                        self.raw_text = ""
                    self.draw()
                    continue
                if kind == "raw":
                    self.raw_text = f"touch reading:  x {tap[0]}   y {tap[1]}"
                    self.show_raw()
                    continue
                if self.matrix is not None:
                    self.verify_tap(tap)
                    continue
                if self.raw and all(abs(tap[i] - self.raw[-1][i]) < MIN_APART for i in (0, 1)):
                    self.message = "That was the same spot as before - tap the NEW target."
                    self.draw()
                    continue
                self.message = ""
                if self.index < len(TARGETS):
                    self.last_ok = f"Tap {self.index + 1} registered - lift, then press the next target"
                    self.raw.append(tap)
                    self.index += 1
                    if self.index == len(TARGETS):
                        self.finish()
                    self.draw()
        except queue.Empty:
            pass
        self.root.after(50, self.poll)

    def finish(self) -> None:
        try:
            self.matrix = calibration_matrix(self.raw, TARGETS, self.x_range, self.y_range)
        except ValueError as error:
            self.message = f"Calibration failed ({error}). Try again."
            self.raw, self.index = [], 0
            return
        # Check: each target, corrected, should land near where it was drawn.
        worst = max(max(abs(a - b) for a, b in zip(self.corrected(*raw), target))
                    for raw, target in zip(self.raw, TARGETS))
        if worst > 0.15:
            self.matrix = None
            self.raw, self.index = [], 0
            self.message = "Some taps were far off. Let's try again - tap each centre."

    def verify_tap(self, tap: tuple[float, float]) -> None:
        sx, sy = self.corrected(*tap)
        w, h = self.root.winfo_width(), self.root.winfo_height()
        px, py = sx * w, sy * h
        for name, (x0, y0, x1, y1) in self.buttons(w, h).items():
            if x0 <= px <= x1 and y0 <= py <= y1:
                if name == "save":
                    self.save()
                else:
                    self.restart()
                return
        self.dots.append((sx, sy))
        self.draw()

    def save(self) -> None:
        numbers = " ".join(f"{v:.4f}" for v in self.matrix)
        rule = (f'ATTRS{{name}}=="ADS7846 Touchscreen", '
                f'ENV{{LIBINPUT_CALIBRATION_MATRIX}}="{numbers}"\n')
        with open(RULE_PATH, "w", encoding="utf-8") as f:
            f.write(rule)
        self.quit("Calibration saved to ~/99-touch.rules\n"
                  f"  matrix: {numbers}\n\n"
                  "Now install it and reboot:\n"
                  "  sudo cp ~/99-touch.rules /etc/udev/rules.d/99-touch.rules\n"
                  "  sudo reboot")

    def quit(self, message: str) -> None:
        print(message)
        self.root.destroy()


def main() -> None:
    device = find_device()
    root = tk.Tk()
    Calibrator(root, device)
    root.mainloop()


if __name__ == "__main__":
    main()
