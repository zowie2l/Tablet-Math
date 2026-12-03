"""Touch check: tests where the REAL desktop thinks you touched.

Run it on the Pi's own screen (after installing the correction and rebooting):
    python3 touch_check.py

Touch the centre of any cross. A yellow dot appears where the desktop put your
touch, and the screen shows how far it missed. Tap QUIT (or press Esc) to end;
the result is also printed in the terminal.
"""
import math
import tkinter as tk

SPOTS = [(0.1, 0.1), (0.5, 0.1), (0.9, 0.1),
         (0.1, 0.5), (0.5, 0.5), (0.9, 0.5),
         (0.1, 0.9), (0.5, 0.9), (0.9, 0.9)]
NAMES = {0.1: ("top", "left"), 0.5: ("middle", "centre"), 0.9: ("bottom", "right")}


def name(tx: float, ty: float) -> str:
    return f"{NAMES[ty][0]}-{NAMES[tx][1]}"


class Check:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.misses: dict[str, list[float]] = {}
        self.dots: list[tuple[float, float]] = []
        self.offsets: list[tuple[float, float, float, float]] = []
        self.last = "Touch the centre of a cross"
        root.attributes("-fullscreen", True)
        root.configure(bg="#0B1026")
        self.canvas = tk.Canvas(root, bg="#0B1026", highlightthickness=0)
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<Configure>", lambda _e: self.draw())
        self.canvas.bind("<ButtonPress-1>", self.touch)
        root.bind("<Escape>", lambda _e: self.quit())

    def size(self) -> tuple[int, int]:
        return self.canvas.winfo_width(), self.canvas.winfo_height()

    def quit_box(self, w: int, h: int) -> tuple[float, float, float, float]:
        return (w * 0.40, h * 0.30, w * 0.60, h * 0.39)

    def draw(self) -> None:
        c = self.canvas
        c.delete("all")
        w, h = self.size()
        font = "DejaVu Sans"
        arm = max(10, min(w, h) * 0.04)
        for tx, ty in SPOTS:
            cx, cy = tx * w, ty * h
            c.create_line(cx - arm, cy, cx + arm, cy, fill="#7C8CC8", width=2)
            c.create_line(cx, cy - arm, cx, cy + arm, fill="#7C8CC8", width=2)
            c.create_oval(cx - arm * 0.6, cy - arm * 0.6, cx + arm * 0.6, cy + arm * 0.6,
                          outline="#7C8CC8", width=1)
        c.create_text(w / 2, h * 0.17, text="Touch check", fill="white",
                      font=(font, max(11, int(h * 0.05)), "bold"))
        c.create_text(w / 2, h * 0.24, text=self.last, fill="#FFD43B",
                      font=(font, max(8, int(h * 0.032))))
        x0, y0, x1, y1 = self.quit_box(w, h)
        c.create_rectangle(x0, y0, x1, y1, fill="#FF922B", outline="")
        c.create_text((x0 + x1) / 2, (y0 + y1) / 2, text="QUIT", fill="#0B1026",
                      font=(font, max(9, int(h * 0.04)), "bold"))
        for dx, dy in self.dots[-15:]:
            r = max(5, min(w, h) * 0.015)
            c.create_oval(dx - r, dy - r, dx + r, dy + r, fill="#FFD43B", outline="#0B1026", width=2)

    def touch(self, event: tk.Event) -> None:
        w, h = self.size()
        x0, y0, x1, y1 = self.quit_box(w, h)
        if x0 <= event.x <= x1 and y0 <= event.y <= y1:
            self.quit()
            return
        spot = min(SPOTS, key=lambda s: math.hypot(event.x - s[0] * w, event.y - s[1] * h))
        miss = math.hypot(event.x - spot[0] * w, event.y - spot[1] * h)
        self.misses.setdefault(name(*spot), []).append(miss)
        self.offsets.append((spot[0], spot[1], (event.x - spot[0] * w) / w, (event.y - spot[1] * h) / h))
        pct = 100 * miss / w
        self.last = f"{name(*spot)}: missed by {miss:.0f} px ({pct:.1f}% of the screen width)"
        self.dots.append((event.x, event.y))
        self.draw()

    def summary(self) -> str:
        w, _h = self.size()
        if not self.misses:
            return "No touches were recorded."
        lines = ["TOUCH CHECK", f"screen width {w}px  (1% is about {w / 100:.0f} px)"]
        every = []
        for key in sorted(self.misses):
            vals = self.misses[key]
            every += vals
            lines.append(f"  {key:14s} {len(vals)} touches, average miss {sum(vals) / len(vals):5.1f} px, worst {max(vals):5.1f} px")
        lines.append("")
        lines.append("DIRECTION of each touch (target x,y -> offset in % of screen; + is right/down):")
        for tx, ty, ox, oy in self.offsets:
            lines.append(f"  target {tx:.1f},{ty:.1f}  right {100 * ox:+5.1f}%  down {100 * oy:+5.1f}%")
        n = len(self.offsets)
        lines.append(f"  AVERAGE        right {100 * sum(o[2] for o in self.offsets) / n:+5.1f}%  down {100 * sum(o[3] for o in self.offsets) / n:+5.1f}%")
        lines.append(f"  window {self.size()[0]}x{self.size()[1]} px")
        lines.append(f"  ALL            {len(every)} touches, average miss {sum(every) / len(every):5.1f} px, worst {max(every):5.1f} px")
        return "\n".join(lines)

    def quit(self) -> None:
        text = self.summary()
        self.root.destroy()
        print(text)


def main() -> None:
    root = tk.Tk()
    Check(root)
    root.mainloop()


if __name__ == "__main__":
    main()
