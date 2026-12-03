"""Touch probe: measures how good your touchscreen really is.

Run it on the Pi's own screen (not over SSH):
    python3 touch_probe.py

It shows 9 spots, 3 taps on each (27 taps, about a minute). Tap the CENTRE of
each ring with a normal quick press. Nothing is changed or saved except a text
report, ~/touch_report.txt, which is also printed in the terminal when you
press Esc. Send that report to Claude.
"""
import fcntl
import math
import os
import queue
import select
import statistics
import struct
import sys
import threading
import time
import tkinter as tk

DEVICE_NAME = "ADS7846"
EVENT_FORMAT = "llHHi"
EVENT_SIZE = struct.calcsize(EVENT_FORMAT)
EV_KEY, EV_ABS = 1, 3
ABS_X, ABS_Y, BTN_TOUCH = 0, 1, 330
BOUNCE_S = 0.3                 # a lift shorter than this is part of the same tap
TAPS_PER_SPOT = 3
# Problem area first, then the rest.
SPOTS = [(0.1, 0.9), (0.9, 0.9), (0.5, 0.5), (0.1, 0.1), (0.9, 0.1),
         (0.5, 0.9), (0.1, 0.5), (0.9, 0.5), (0.5, 0.1)]
REPORT_PATH = os.path.expanduser("~/touch_report.txt")


def spot_name(tx: float, ty: float) -> str:
    v = "top" if ty < 0.3 else "middle" if ty < 0.7 else "bottom"
    h = "left" if tx < 0.3 else "centre" if tx < 0.7 else "right"
    return f"{v}-{h}"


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
    sys.exit("Could not find the ADS7846 touchscreen.")


def axis_range(fd: int, axis: int) -> tuple[int, int]:
    size = struct.calcsize("6i")
    request = (2 << 30) | (size << 16) | (ord("E") << 8) | (0x40 + axis)
    try:
        data = fcntl.ioctl(fd, request, bytes(size))
        _v, minimum, maximum = struct.unpack("6i", data)[:3]
        return minimum, maximum
    except OSError:
        return 0, 4095


def lstsq(rows: list[list[float]], ys: list[float]) -> list[float]:
    n = len(rows[0])
    m = [[sum(r[i] * r[j] for r in rows) for j in range(n)] for i in range(n)]
    v = [sum(r[i] * y for r, y in zip(rows, ys)) for i in range(n)]
    for col in range(n):
        piv = max(range(col, n), key=lambda r: abs(m[r][col]))
        if abs(m[piv][col]) < 1e-12:
            raise ValueError("not enough different spots")
        m[col], m[piv] = m[piv], m[col]
        v[col], v[piv] = v[piv], v[col]
        for r in range(n):
            if r != col:
                f = m[r][col] / m[col][col]
                for c in range(col, n):
                    m[r][c] -= f * m[col][c]
                v[r] -= f * v[col]
    return [v[i] / m[i][i] for i in range(n)]


FEATURES = {
    "straight (what libinput can do)": lambda x, y: [1, x, y],
    "bilinear": lambda x, y: [1, x, y, x * y],
    "curved (quadratic)": lambda x, y: [1, x, y, x * y, x * x, y * y],
}


def tap_position(readings: list[tuple[float, int, int]]) -> tuple[float, float]:
    """Median of the later readings (the first ones drift while pressing)."""
    start = len(readings) // 3
    use = readings[start:]
    return (statistics.median(r[1] for r in use), statistics.median(r[2] for r in use))


def analyse(data: dict[int, list[dict]], w: int, h: int,
            x_range: tuple[int, int], y_range: tuple[int, int]) -> str:
    out: list[str] = []
    add = out.append
    add("TOUCH PROBE REPORT")
    add(f"screen {w}x{h}   touch axis ranges: x {x_range[0]}-{x_range[1]}  y {y_range[0]}-{y_range[1]}")
    add("")
    add("1) How consistent is each spot? (3 taps on the same ring)")
    add(f"{'spot':14s}{'mean raw x,y':>16s}{'spread x,y':>14s}{'spread %':>10s}{'readings':>10s}")
    means: dict[int, tuple[float, float]] = {}
    spreads: list[float] = []
    for i, (tx, ty) in enumerate(SPOTS):
        taps = [t for t in data.get(i, []) if t["readings"]]
        if not taps:
            add(f"{spot_name(tx, ty):14s}   no usable taps")
            continue
        pos = [tap_position(t["readings"]) for t in taps]
        mx = statistics.mean(p[0] for p in pos)
        my = statistics.mean(p[1] for p in pos)
        sx = max(p[0] for p in pos) - min(p[0] for p in pos)
        sy = max(p[1] for p in pos) - min(p[1] for p in pos)
        pct = 100 * max(sx / (x_range[1] - x_range[0]), sy / (y_range[1] - y_range[0]))
        spreads.append(pct)
        means[i] = (mx, my)
        nread = statistics.median(len(t["readings"]) for t in taps)
        add(f"{spot_name(tx, ty):14s}{f'{mx:.0f},{my:.0f}':>16s}{f'{sx:.0f},{sy:.0f}':>14s}{pct:>9.1f}%{nread:>10.0f}")
    if spreads:
        add(f"   worst spread {max(spreads):.1f}%  (1% is about {(w + h) / 200:.0f} px on this screen)")
    add("")
    add("2) How far off is the touch after the best correction? (average of the 3 taps per spot)")
    norm = {i: ((m[0] - x_range[0]) / (x_range[1] - x_range[0]),
                (m[1] - y_range[0]) / (y_range[1] - y_range[0])) for i, m in means.items()}
    ids = sorted(norm)
    if len(ids) >= 6:
        for name, feat in FEATURES.items():
            try:
                rows = [feat(*norm[i]) for i in ids]
                cx = lstsq(rows, [SPOTS[i][0] for i in ids])
                cy = lstsq(rows, [SPOTS[i][1] for i in ids])
            except ValueError as error:
                add(f"   {name}: could not be fitted ({error})")
                continue
            miss = {}
            for i, r in zip(ids, rows):
                px = sum(a * b for a, b in zip(cx, r))
                py = sum(a * b for a, b in zip(cy, r))
                miss[i] = math.hypot((px - SPOTS[i][0]) * w, (py - SPOTS[i][1]) * h)
            worst = max(miss, key=miss.get)
            avg = sum(miss.values()) / len(miss)
            add(f"   {name:34s} average miss {avg:5.1f} px   worst {miss[worst]:5.1f} px at {spot_name(*SPOTS[worst])}")
            if name.startswith("straight"):
                grid = {SPOTS[i]: miss[i] for i in ids}
                for ty in (0.1, 0.5, 0.9):
                    cells = [f"{grid.get((tx, ty), float('nan')):6.1f}" for tx in (0.1, 0.5, 0.9)]
                    add(f"        {spot_name(0.5 if ty == 0.5 else 0.1, ty).split('-')[0]:7s}" + " ".join(cells))
                add("        (px off, left / centre / right)")
    else:
        add("   not enough spots were tapped")
    add("")
    add("3) Timing and bounce")
    allt = [t for ts in data.values() for t in ts]
    empty = sum(1 for t in allt if not t["readings"])
    bounced = sum(1 for t in allt if t["lifts"] > 0)
    good = [t for t in allt if t["readings"]]
    add(f"   touches seen: {len(allt)}   with no position at all: {empty}   split by a lift: {bounced}")
    if good:
        delay = [1000 * (t["readings"][0][0] - t["t_down"]) for t in good]
        length = [1000 * (t["t_up"] - t["t_down"]) for t in good]
        count = [len(t["readings"]) for t in good]
        add(f"   readings per tap: median {statistics.median(count):.0f}, fewest {min(count)}")
        add(f"   press to first reading: median {statistics.median(delay):.0f} ms, slowest {max(delay):.0f} ms")
        add(f"   how long each press lasted: median {statistics.median(length):.0f} ms, shortest {min(length):.0f} ms")
    return "\n".join(out)


class Probe:
    def __init__(self, root: tk.Tk, device: str) -> None:
        self.root = root
        self.events: queue.Queue = queue.Queue()
        try:
            self.fd = os.open(device, os.O_RDONLY)
        except PermissionError:
            sys.exit(f"No permission to read {device}.\n"
                     "Run:  sudo usermod -aG input $USER   then reboot and try again.")
        self.x_range = axis_range(self.fd, ABS_X)
        self.y_range = axis_range(self.fd, ABS_Y)
        self.data: dict[int, list[dict]] = {}
        self.step = 0
        self.total = len(SPOTS) * TAPS_PER_SPOT
        self.touching = False
        self.note = ""
        self.report = ""
        self.finished_at = 0.0
        root.geometry(f"{root.winfo_screenwidth()}x{root.winfo_screenheight()}+0+0")
        root.attributes("-fullscreen", True)
        root.configure(bg="#0B1026", cursor="none")
        self.canvas = tk.Canvas(root, bg="#0B1026", highlightthickness=0)
        self.canvas.pack(fill="both", expand=True)
        root.bind("<Escape>", lambda _e: self.quit())
        threading.Thread(target=self.read_device, daemon=True).start()
        root.after(300, self.draw)
        root.after(50, self.poll)

    def read_device(self) -> None:
        x = y = None
        cur: dict | None = None
        touching = False
        while True:
            ready, _, _ = select.select([self.fd], [], [], 0.05)
            now = time.monotonic()
            if cur is not None and cur["up_wall"] is not None and now - cur["up_wall"] > BOUNCE_S:
                self.events.put(("tap", cur))
                cur = None
                self.events.put(("up", None))
            if not ready:
                continue
            data = os.read(self.fd, EVENT_SIZE)
            if len(data) < EVENT_SIZE:
                continue
            sec, usec, etype, code, value = struct.unpack(EVENT_FORMAT, data)
            stamp = sec + usec / 1e6
            if etype == EV_ABS and code == ABS_X:
                x = value
            elif etype == EV_ABS and code == ABS_Y:
                y = value
            elif etype == EV_KEY and code == BTN_TOUCH:
                touching = bool(value)
                if touching:
                    if cur is not None and cur["up_wall"] is not None:
                        cur["lifts"] += 1                    # a bounce inside one tap
                        cur["up_wall"] = None
                    else:
                        cur = {"t_down": stamp, "t_up": stamp, "up_wall": None,
                               "lifts": 0, "readings": []}
                        self.events.put(("down", None))
                elif cur is not None:
                    cur["t_up"] = stamp
                    cur["up_wall"] = now
                continue
            if etype == 0 and touching and cur is not None and x is not None and y is not None:
                cur["readings"].append((stamp, x, y))

    def current_spot(self) -> int:
        return self.step // TAPS_PER_SPOT

    def draw(self) -> None:
        c = self.canvas
        c.delete("all")
        w, h = self.root.winfo_width(), self.root.winfo_height()
        font = "DejaVu Sans"
        if self.step >= self.total:
            c.create_text(w / 2, h * 0.18, text="All done - thank you!", fill="#51CF66",
                          font=(font, max(12, int(h * 0.06)), "bold"))
            c.create_text(w / 2, h * 0.32, text="Tap the screen (or press Esc) to finish.",
                          fill="white", font=(font, max(9, int(h * 0.035))))
            c.create_text(w / 2, h * 0.42, text="The report is printed in the terminal and saved as ~/touch_report.txt",
                          fill="#9AA5CE", font=(font, max(8, int(h * 0.028))))
            for k, line in enumerate(self.report.splitlines()[-9:]):
                c.create_text(w * 0.04, h * (0.52 + 0.05 * k), text=line, anchor="w", fill="#9AA5CE",
                              font=("DejaVu Sans Mono", max(7, int(h * 0.022))))
            return
        tx, ty = SPOTS[self.current_spot()]
        x, y = tx * w, ty * h
        r = max(14, min(w, h) * 0.05)
        ring = "#51CF66" if self.touching else "#FFD43B"
        c.create_oval(x - r, y - r, x + r, y + r, outline=ring, width=3)
        c.create_line(x - r * 1.6, y, x + r * 1.6, y, fill=ring, width=2)
        c.create_line(x, y - r * 1.6, x, y + r * 1.6, fill=ring, width=2)
        c.create_oval(x - 3, y - 3, x + 3, y + 3, fill="#FF6B6B", outline="")
        top = ty > 0.5 or ty == 0.5
        mid = h * 0.30 if top else h * 0.66
        c.create_text(w / 2, mid, text=f"Tap the centre of the ring   ({self.step + 1} of {self.total})",
                      fill="white", font=(font, max(10, int(h * 0.04)), "bold"))
        c.create_text(w / 2, mid + h * 0.07, text="A normal quick press, then lift. Esc to quit.",
                      fill="#9AA5CE", font=(font, max(8, int(h * 0.03))))
        if self.note:
            c.create_text(w / 2, mid + h * 0.14, text=self.note, fill="#FF8787",
                          font=(font, max(8, int(h * 0.032)), "bold"))

    def poll(self) -> None:
        try:
            while True:
                kind, payload = self.events.get_nowait()
                if kind in ("down", "up"):
                    self.touching = kind == "down"
                    self.draw()
                elif kind == "tap" and self.step >= self.total:
                    if time.monotonic() - self.finished_at > 1.5:   # ignore the last tap
                        self.quit()
                        return
                elif kind == "tap" and self.step < self.total:
                    if payload["readings"]:
                        self.note = ""
                        self.data.setdefault(self.current_spot(), []).append(payload)
                        self.step += 1
                        if self.step == self.total:
                            self.finish()
                    else:
                        self.data.setdefault(self.current_spot(), []).append(payload)
                        self.note = "Touch seen but no position - tap again"
                    self.draw()
        except queue.Empty:
            pass
        self.root.after(50, self.poll)

    def finish(self) -> None:
        w, h = self.root.winfo_width(), self.root.winfo_height()
        self.report = analyse(self.data, w, h, self.x_range, self.y_range)
        with open(REPORT_PATH, "w", encoding="utf-8") as f:
            f.write(self.report + "\n")
        self.finished_at = time.monotonic()
        self.root.bind("<Key>", lambda _e: self.quit())

    def quit(self) -> None:
        self.root.destroy()
        if self.report:
            print(self.report)
            print(f"\n(saved as {REPORT_PATH})")
        else:
            print("Stopped before the end - no report.")


def main() -> None:
    device = find_device()
    root = tk.Tk()
    Probe(root, device)
    root.mainloop()


if __name__ == "__main__":
    main()
