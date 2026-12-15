"""Strata Live Overlay - a compact always-on-top window with the Live and Hardware readings.

Started and stopped from the Strata Usage dashboard ("Overlay" button in its header, via the
usage server's /api/overlay). It polls the usage server's /api/live - the same feed the dashboard's
Live/Hardware/Engine panels use - and shows every field of both panels, bars and sparklines
included, in a small window that stays above other windows.  Below the hardware readings it also shows
the stored all-time usage figures (data sent/received, disk read/write, and their local / LAN / other
split) and the current combined network transfer rate from /api/totals, refreshed every second.

Standalone: when no model is loaded the usage server forwards the Strata desktop app's hardware
readings (they need no model) - the overlay then shows "Strata app · no model loaded" with the
Hardware section live and the live section empty; if the Strata app is closed entirely, it says
"Strata offline" as before. The network speed keeps working either way: the usage server measures
the whole PC itself once per second, all the time - model loaded or not.

  py -3 webui\\overlay.py --port 8737 [--rate 1]

Stdlib only (tkinter + urllib), like the rest of the tooling. Close it with its x button, from
the dashboard's Overlay button, or by closing the dashboard (which stops the overlay with it).
Closed with its x button, the usage server opens the dashboard in the default browser - but only
when no dashboard tab is open, so a webui that is already open never gets a second copy.
"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.request

import tkinter as tk

BG = "#0b0e14"; PANEL = "#121724"; PANEL2 = "#1a2133"; BORDER = "#232c42"
TEXT = "#dfe6f2"; MUTED = "#8b96ad"; FAINT = "#5c677d"
BLUE = "#58a6ff"; PURPLE = "#bc8cff"; GREEN = "#3fb950"; AMBER = "#d29922"
RED = "#f85149"; CYAN = "#39c5cf"; DISK = "#f0883e"
TEAL = "#1aa7a0"; TEAL_FILL = "#0d6b67"      # Task Manager's disk-activity graphs
W, PAD = 312, 10


def fmt(n):
    if n is None:
        return "—"
    n = float(n); a = abs(n)
    if a >= 1e9: return f"{n / 1e9:.2f}".rstrip("0").rstrip(".") + "B"
    if a >= 1e6: return f"{n / 1e6:.2f}".rstrip("0").rstrip(".") + "M"
    if a >= 1e3: return f"{n / 1e3:.1f}".rstrip("0").rstrip(".") + "K"
    return str(int(round(n)))


def fmt_dur(s):
    if s is None: return "—"
    s = int(round(s))
    if s < 60: return f"{s}s"
    m, s = divmod(s, 60)
    if m < 60: return f"{m}m {s}s"
    h, m = divmod(m, 60)
    return f"{h}h {m}m"


def gb(b):
    return "—" if b is None else f"{b / 1073741824:.1f} GiB"


def fmt_disk(v):
    if v is None: return "—"
    if v >= 1000: return f"{v / 1024:.2f} GB/s"
    return (f"{v:.1f}" if v < 10 else str(int(round(v)))) + " MB/s"


def fmt_bytes(n):
    if n is None: return "—"
    n = float(n); a = abs(n)
    if a >= 2**30: return f"{n / 2**30:.2f}".rstrip("0").rstrip(".") + " GB"
    if a >= 2**20: return f"{n / 2**20:.2f}".rstrip("0").rstrip(".") + " MB"
    if a >= 2**10: return f"{n / 2**10:.0f} KB"
    return f"{int(round(n))} B"


def fmt_rate(b):
    """A disk speed in the short Task-Manager style: 12.3M, 340K, 512 (bytes per second)."""
    if b is None: return "—"
    b = float(b); a = abs(b)
    if a >= 2**30: return f"{b / 2**30:.1f}G"
    if a >= 2**20: return f"{b / 2**20:.1f}M"
    if a >= 2**10: return f"{b / 2**10:.0f}K"
    return str(int(round(b)))


class Bar:
    """A thin track with a fill - the dashboard's .hwrow bars."""

    def __init__(self, parent, w, h=8):
        self.w, self.h = w, h
        self.cv = tk.Canvas(parent, width=w, height=h, bg=BG, highlightthickness=0)
        self.track = self.cv.create_rectangle(0, 0, w, h, fill=PANEL2, outline="")
        self.fill = self.cv.create_rectangle(0, 0, 0, h, fill=BLUE, outline="")

    def set(self, pct, color, show=True):
        pct = 0.0 if pct is None else max(0.0, min(100.0, float(pct)))
        self.cv.coords(self.fill, 0, 0, self.w * pct / 100.0, self.h)
        self.cv.itemconfig(self.fill, fill=color)
        self.cv.itemconfig(self.track, fill=PANEL2 if show else BG)   # show=False hides the empty track


class Spark:
    """A mini line graph of the last minute of samples, like the dashboard's sparks."""

    def __init__(self, parent, w=140, h=30):
        self.w, self.h = w, h
        self.cv = tk.Canvas(parent, width=w, height=h, bg=BG, highlightthickness=0)

    def draw(self, vals, color, fill=None, fixed_max=None):
        self.cv.delete("all")
        pts = [v for v in (vals or []) if isinstance(v, (int, float)) and v == v]
        if len(pts) < 2:
            self.cv.create_line(0, self.h - 2, self.w, self.h - 2, fill=BORDER)
            return
        pts = pts[-60:]
        if fixed_max is not None:                      # the disk graphs keep a fixed 0-100% scale,
            lo, hi = 0.0, float(fixed_max)            # like Task Manager's, not a per-graph auto-scale
        else:
            lo, hi = min(pts), max(pts)
            if hi - lo < 1e-9:
                lo -= 0.5; hi += 0.5
        step = self.w / (len(pts) - 1)
        xy = []
        for i, v in enumerate(pts):
            v = max(lo, min(hi, v))
            y = self.h - 2 - (self.h - 5) * (v - lo) / (hi - lo)
            xy.extend((i * step, y))
        if fill:
            self.cv.create_polygon(*(xy + [xy[-2], self.h - 1, xy[0], self.h - 1]),
                                   fill=fill, outline="")
        self.cv.create_line(*xy, fill=color, width=1.5)


class Overlay:
    def __init__(self, port: int, rate: float):
        self.url = f"http://127.0.0.1:{port}/api/live"
        self.totals_url = f"http://127.0.0.1:{port}/api/totals"   # all-time data sent/received + disk I/O
        self.rate_ms = max(1, int(rate)) * 1000
        self.data = None          # the last /api/live payload, or None when unreachable
        self.host = None          # the desktop host's readings while no model is loaded, or None
        self.disks = []           # per-physical-disk rows from /api/live (Task Manager style graphs)
        self.totals = None        # the last /api/totals payload (polled every second: the speed needs every poll)
        self.fetch_failed = False

        self.root = tk.Tk()
        self.root.title("Strata Live Overlay")
        self.root.overrideredirect(True)                      # no title bar: the header below replaces it
        self.root.attributes("-topmost", True)                # stays above every other window
        self.root.configure(bg=BORDER)
        sw = self.root.winfo_screenwidth()
        self.root.geometry(f"{W}x492+{sw - W - 14}+36")       # provisional; _fit() sizes it to the content
        self._h = 0

        body = tk.Frame(self.root, bg=BG)
        body.pack(fill="both", expand=True, padx=1, pady=1)   # the root bg shows as a 1px border

        # ---- header: drag to move, x to close ----
        head = tk.Frame(body, bg=PANEL)
        head.pack(fill="x")
        tk.Label(head, text="\u25c6 Strata Live", bg=PANEL, fg=TEXT,
                 font=("Segoe UI", 10, "bold")).pack(side="left", padx=PAD, pady=6)
        close = tk.Label(head, text="\u00d7", bg=PANEL, fg=MUTED, font=("Segoe UI", 12, "bold"), cursor="hand2")
        close.pack(side="right", padx=(4, 10))
        close.bind("<Button-1>", lambda e: self.root.destroy())
        close.bind("<Enter>", lambda e: close.config(fg=RED))
        close.bind("<Leave>", lambda e: close.config(fg=MUTED))
        for wdg in (head, head.winfo_children()[0]):
            wdg.bind("<Button-1>", self._drag_start)
        self.root.bind("<B1-Motion>", self._drag_move)
        self._drag = None

        # ---- live section ----
        c = tk.Frame(body, bg=BG)
        c.pack(fill="x", padx=PAD, pady=(8, 0))
        self.state_lbl = tk.Label(c, text="checking…", bg=BG, fg=MUTED, font=("Segoe UI", 10), anchor="w")
        self.state_lbl.pack(fill="x")
        row = tk.Frame(c, bg=BG); row.pack(fill="x", pady=(4, 0))
        self.tok_lbl = self._big(row, BLUE, "t/s · decode")
        self.pre_lbl = self._big(row, CYAN, "t/s · prefill")
        self.read_lbl = tk.Label(c, text="", bg=BG, fg=MUTED, font=("Segoe UI", 9), anchor="w")
        self.read_lbl.pack(fill="x", pady=(6, 2))
        self.read_bar = Bar(c, W - 2 * PAD, 6); self.read_bar.cv.pack(fill="x")
        self.gen_lbl = tk.Label(c, text="", bg=BG, fg=MUTED, font=("Segoe UI", 9), anchor="w")
        self.gen_lbl.pack(fill="x", pady=(4, 0))
        self.queue_lbl = tk.Label(c, text="", bg=BG, fg=AMBER, font=("Segoe UI", 9), anchor="w")
        self.queue_lbl.pack(fill="x")

        tk.Frame(body, bg=BORDER, height=1).pack(fill="x", pady=8)

        # ---- hardware section ----
        h = tk.Frame(body, bg=BG)
        h.pack(fill="x", padx=PAD)
        self.gpu_name = tk.Label(h, text="GPU", bg=BG, fg=TEXT, font=("Segoe UI", 10, "bold"), anchor="w")
        self.gpu_name.pack(fill="x")
        self.gpu_bar, self.gpu_val = self._bar_row(h, "GPU", GREEN)
        self.vram_lbl = tk.Label(h, text="", bg=BG, fg=MUTED, font=("Segoe UI", 9), anchor="w")
        self.vram_lbl.pack(fill="x", pady=(1, 4))
        self.cpu_bar, self.cpu_val = self._bar_row(h, "CPU", BLUE)
        self.ram_bar, self.ram_val = self._bar_row(h, "RAM", PURPLE)
        self.cpu_lbl = tk.Label(h, text="", bg=BG, fg=FAINT, font=("Segoe UI", 9), anchor="w")
        self.cpu_lbl.pack(fill="x", pady=(1, 4))
        self.minor_lbl = tk.Label(h, text="", bg=BG, fg=MUTED, font=("Segoe UI", 9), anchor="w")
        self.minor_lbl.pack(fill="x")
        self.disk_lbl = tk.Label(h, text="", bg=BG, fg=MUTED, font=("Segoe UI", 9), anchor="w")
        self.disk_lbl.pack(fill="x", pady=(1, 0))
        # the all-time usage figures (data sent/received, disk read/write) - the stored history, not live rates
        self.data_lbl = tk.Label(h, text="", bg=BG, fg=TEXT, font=("Segoe UI", 9), anchor="w")
        self.data_lbl.pack(fill="x", pady=(6, 0))
        self.data_scope_lbl = tk.Label(h, text="", bg=BG, fg=FAINT, font=("Segoe UI", 8), anchor="w")
        self.data_scope_lbl.pack(fill="x")
        # the live transfer rate (combined across local / LAN / other - it is only a speed figure)
        self.speed_lbl = tk.Label(h, text="", bg=BG, fg=TEXT, font=("Segoe UI", 9), anchor="w")
        self.speed_lbl.pack(fill="x", pady=(4, 0))

        sparks = tk.Frame(body, bg=BG)
        sparks.pack(fill="x", padx=PAD, pady=(8, 2))
        self.sparks = {}
        spark_names = {"gpu_util": "GPU util", "cpu": "CPU", "prefill_tok_s_mean": "prefill"}
        for i, (key, color) in enumerate((("gpu_util", GREEN), ("cpu", BLUE),
                                          ("prefill_tok_s_mean", CYAN))):
            cell = tk.Frame(sparks, bg=BG)
            cell.grid(row=i // 2, column=i % 2, sticky="w", padx=(0, 12), pady=(0, 4))
            tk.Label(cell, text=spark_names[key], bg=BG, fg=FAINT,
                     font=("Segoe UI", 8)).pack(anchor="w")
            sp = Spark(cell); sp.cv.pack()
            self.sparks[key] = (sp, color)

        # ---- per-disk graphs, the way Task Manager lists its disks: one filled sparkline row per
        # physical disk with its number, letter, media type, current % of disk time and the drive's
        # live read / write speed ----
        self.disk_frame = tk.Frame(body, bg=BG)
        self.disk_frame.pack(fill="x", padx=PAD, pady=(4, PAD))
        self.disk_rows = {}
        self._disk_keys = None

        self.root.after(self.rate_ms, self.tick)
        self.root.after(1000, self._totals_tick)      # the first figures about a second after the window opens
        self._fit()
        self.root.mainloop()

    def _fit(self):
        """Size the window to exactly the content's height. A fixed height cropped the spark grid at the
        bottom, and rows come and go (the queue line, the reading progress), so re-fit whenever it changes."""
        self.root.update_idletasks()
        h = self.root.winfo_reqheight()
        if h and h != self._h:
            self._h = h
            x, y = self.root.winfo_x(), self.root.winfo_y()
            self.root.geometry(f"{W}x{h}+{x}+{y}")

    # ---- widget helpers ----
    def _big(self, parent, color, caption):
        cell = tk.Frame(parent, bg=BG)
        cell.pack(side="left", fill="x", expand=True)
        v = tk.Label(cell, text="—", bg=BG, fg=color, font=("Segoe UI", 17, "bold"), anchor="w")
        v.pack(anchor="w")
        tk.Label(cell, text=caption, bg=BG, fg=FAINT, font=("Segoe UI", 8), anchor="w").pack(anchor="w")
        return v

    def _bar_row(self, parent, label, color):
        row = tk.Frame(parent, bg=BG); row.pack(fill="x", pady=1)
        tk.Label(row, text=label, bg=BG, fg=MUTED, font=("Segoe UI", 9), width=4, anchor="w").pack(side="left")
        bar = Bar(row, 148); bar.cv.pack(side="left", padx=(2, 6))
        val = tk.Label(row, text="—", bg=BG, fg=MUTED, font=("Segoe UI", 9), width=13, anchor="e")
        val.pack(side="left")
        return bar, val

    def _drag_start(self, e):
        self._drag = (e.x_root - self.root.winfo_x(), e.y_root - self.root.winfo_y())

    def _disk_row(self, parent):
        """One disk row: the filled sparkline on the left; on the right the name + media type with
        the % of disk time at the far right, and under them the drive's live read / write speed."""
        row = tk.Frame(parent, bg=BG)
        sp = Spark(row, w=96, h=22); sp.cv.pack(side="left")
        right = tk.Frame(row, bg=BG)
        right.pack(side="left", fill="x", expand=True, padx=(8, 0))
        line1 = tk.Frame(right, bg=BG); line1.pack(fill="x")
        pct = tk.Label(line1, text="", bg=BG, fg=MUTED, font=("Segoe UI", 9), anchor="e")
        pct.pack(side="right")
        name = tk.Label(line1, text="", bg=BG, fg=TEXT, font=("Segoe UI", 9), anchor="w")
        name.pack(side="left")
        typ = tk.Label(line1, text="", bg=BG, fg=FAINT, font=("Segoe UI", 8), anchor="w")
        typ.pack(side="left", padx=(6, 0))
        rw = tk.Label(right, text="", bg=BG, fg=MUTED, font=("Segoe UI", 8), anchor="w")
        rw.pack(fill="x")
        return row, sp, name, typ, pct, rw

    def _render_disks(self, disks):
        """One Task-Manager-style row per physical disk. Rows are rebuilt only when the disk set
        changes (a drive plugged in or out); otherwise just the figures and sparklines refresh."""
        keys = tuple(d.get("instance") for d in (disks or []))
        if keys != self._disk_keys:
            for wdg in self.disk_frame.winfo_children():
                wdg.destroy()
            self.disk_rows, self._disk_keys = {}, keys
            for d in (disks or []):
                row, sp, name, typ, pct, rw = self._disk_row(self.disk_frame)
                row.pack(fill="x", pady=(0, 3))
                self.disk_rows[d.get("instance")] = (sp, name, typ, pct, rw)
        for d in (disks or []):
            cell = self.disk_rows.get(d.get("instance"))
            if not cell:
                continue
            sp, name, typ, pct, rw = cell
            letter = (" (%s:)" % d["letter"]) if d.get("letter") else ""
            name.config(text="Disk %s%s" % ("?" if d.get("num") is None else d["num"], letter))
            typ.config(text=d.get("type") or "")
            p = d.get("pct")
            pct.config(text=("\u2014" if p is None else "%d%%" % max(0, min(100, int(round(p))))))
            rw.config(text="R %s/s   W %s/s" % (fmt_rate(d.get("r")), fmt_rate(d.get("w"))))
            sp.draw(d.get("hist") or [], TEAL, fill=TEAL_FILL, fixed_max=100)

    def _drag_move(self, e):
        if self._drag:
            self.root.geometry(f"+{e.x_root - self._drag[0]}+{e.y_root - self._drag[1]}")

    # ---- data ----
    def tick(self):
        try:
            with urllib.request.urlopen(self.url, timeout=2.5) as r:
                j = json.loads(r.read().decode("utf-8"))
            if j.get("online"):
                self.data, self.host = j, None
            else:
                # no model loaded: the usage server still forwards the Strata desktop app's hardware
                # readings (if the app runs), so the Hardware section can stay alive standalone
                self.data, self.host = None, j.get("host")
            self.disks = j.get("disks") or []
            self.fetch_failed = False
        except Exception:                                      # the usage server itself is not answering
            self.data = None
            self.host = None
            self.disks = []
            self.fetch_failed = True
        self.render()
        self._fit()
        self.root.after(self.rate_ms, self.tick)

    def _totals_tick(self):
        """The all-time data figures (data sent/received, disk read/write, local vs LAN vs other) and
        the current transfer rate: a small separate poll every second - the rate needs to be fresh,
        and this never delays the live tick.  A failed poll keeps the last figures on screen."""
        try:
            with urllib.request.urlopen(self.totals_url, timeout=2.5) as r:
                j = json.loads(r.read().decode("utf-8"))
            if not j.get("empty"):
                self.totals = j
        except Exception:                                      # noqa: BLE001 - keep the last figures
            pass
        self._render_totals()
        self._fit()
        self.root.after(1000, self._totals_tick)

    def _render_totals(self):
        t = self.totals
        # model requests OR any recorded bytes: in standalone mode the dashboard records system
        # minutes with zero requests, and their byte figures still belong on screen
        if not t or not (t.get("n") or t.get("net_in") or t.get("net_out") or t.get("disk_read") or t.get("disk_write")):
            self.data_lbl.config(text="")
            self.data_scope_lbl.config(text="")
            self.speed_lbl.config(text="")
            return
        self.data_lbl.config(text="Data  ↑" + fmt_bytes(t.get("net_out")) + "  ↓" + fmt_bytes(t.get("net_in")) +
                             "  ·  disk R " + fmt_bytes(t.get("disk_read")) + " W " + fmt_bytes(t.get("disk_write")))
        self.data_scope_lbl.config(text=(("whole PC · every app") if
                                   (t.get("net_local") or 0) + (t.get("net_lan") or 0) + (t.get("net_other") or 0) <= 0 else
                                   "local " + fmt_bytes(t.get("net_local")) + "  ·  LAN " +
                                   fmt_bytes(t.get("net_lan")) + "  ·  other " + fmt_bytes(t.get("net_other"))))
        sp = t.get("speed") or {}
        if sp.get("in") is None:
            self.speed_lbl.config(text="Net speed  —")
        else:
            self.speed_lbl.config(text="Net speed  ↓" + fmt_bytes(sp.get("in")) + "/s  ·  ↑" +
                                   fmt_bytes(sp.get("out")) + "/s")

    def render(self):
        self._render_disks(self.disks)
        if self.data:
            m = self.data.get("metrics") or {}
            lv = m.get("live") or {}
            tot = m.get("totals") or {}
            state = lv.get("state") or "?"
            model = (self.data.get("model") or (m.get("engine") or {}).get("model") or "Strata")
            if len(model) > 30: model = model[:29] + "…"
            dot = {"generating": GREEN, "reading": BLUE, "idle": MUTED, "unloaded": RED}.get(state, MUTED)
            self.state_lbl.config(text=f"\u25cf {state} · {model}", fg=TEXT)

            # live: decode speed, prefill speed (engine's live rate, else the run's average - the dashboard's rule)
            self.tok_lbl.config(text=str(lv["tok_s"]) if lv.get("tok_s") is not None else "—")
            read_tok = (tot.get("prompt_tokens") or 0) - (tot.get("reused") or 0)
            avg_prefill = read_tok / (tot["prompt_ms"] / 1000) if tot.get("prompt_ms") and read_tok > 0 else None
            prefill = lv.get("prefill_tok_s_mean")
            if prefill is None: prefill = avg_prefill
            cap = ("reading now" if state == "reading" else "this request") if lv.get("prefill_tok_s_mean") is not None else "run average"
            self.pre_lbl.config(text=("—" if prefill is None else
                                      (str(int(round(prefill))) if prefill >= 100 else f"{prefill:.1f}")),
                                fg=CYAN if prefill is not None else FAINT)
            if state == "reading" and lv.get("prompt_total"):
                self.read_lbl.config(text=f"reading prompt {fmt(lv.get('prompt_read'))} / {fmt(lv['prompt_total'])}")
                self.read_bar.set(100 * (lv.get("prompt_read") or 0) / lv["prompt_total"], BLUE)
            elif state == "generating":
                txt = f"{fmt(lv.get('generated'))} tokens"
                if lv.get("max_tokens"): txt += f" / {fmt(lv['max_tokens'])}"
                txt += f" · {fmt_dur(lv.get('elapsed_s'))}"
                if lv.get("reused"): txt += f" · {fmt(lv['reused'])} from cache"
                self.read_lbl.config(text=txt)
                self.read_bar.set(0, BLUE, show=False)
            else:
                self.read_lbl.config(text=""); self.read_bar.set(0, BLUE, show=False)
            self.queue_lbl.config(text=f"{lv['queued']} request(s) waiting" if lv.get("queued") else "")

            self._render_hw(m.get("hardware") or {}, m.get("hardware_static") or {}, m.get("history") or {})
            return

        if self.host:
            # standalone: no model loaded, but the Strata desktop app is running - its hardware
            # readings need no model, so the Hardware section stays live; the live section stays empty
            self.state_lbl.config(text="Strata app · no model loaded", fg=MUTED)
            for lbl in (self.tok_lbl, self.pre_lbl, self.read_lbl, self.gen_lbl, self.queue_lbl):
                lbl.config(text="")
            self.read_bar.set(0, BLUE, show=False)
            self._render_hw(self.host.get("hardware") or {}, self.host.get("hardware_static") or {},
                            self.host.get("history") or {})
            return

        self.state_lbl.config(text="Strata offline" if not self.fetch_failed else "Usage server offline",
                              fg=RED if self.fetch_failed else MUTED)
        for lbl in (self.tok_lbl, self.pre_lbl, self.read_lbl, self.gen_lbl, self.queue_lbl,
                    self.vram_lbl, self.cpu_lbl, self.minor_lbl, self.disk_lbl):
            lbl.config(text="")
        self.read_bar.set(0, BLUE, show=False); self.gpu_bar.set(0, GREEN)
        self.gpu_val.config(text="—"); self.cpu_bar.set(0, BLUE); self.cpu_val.config(text="—")
        self.ram_bar.set(0, PURPLE); self.ram_val.config(text="—")
        for sp, color in self.sparks.values():
            sp.draw([], color)

    def _render_hw(self, hw, hs, hist):
        """The Hardware section + sparklines, from the engine /metrics shape - the same shape the
        desktop host's readings are mapped into when no model is loaded."""
        self.gpu_name.config(text=hs.get("gpu_name") or "GPU")
        self.gpu_bar.set(hw.get("gpu_util"), GREEN)
        self.gpu_val.config(text=f"{hw['gpu_util']}%" if hw.get("gpu_util") is not None else "—")
        self.vram_lbl.config(text="VRAM " + gb(hw.get("gpu_mem_used")) + " / " + gb(hw.get("gpu_mem_total")))
        self.cpu_bar.set(hw.get("cpu"), BLUE)
        self.cpu_val.config(text=f"{hw['cpu']}%" if hw.get("cpu") is not None else "—")
        ram_used, ram_total = hw.get("ram_used"), hw.get("ram_total")
        self.ram_bar.set(100 * ram_used / ram_total if ram_used is not None and ram_total else None, PURPLE)
        self.ram_val.config(text=(gb(ram_used) + " / " + gb(ram_total)) if ram_used is not None else "—")
        self.cpu_lbl.config(text=hs.get("cpu_name") or "")
        bits = []
        if hw.get("gpu_temp") is not None: bits.append(f"{hw['gpu_temp']}°C")
        if hw.get("gpu_power") is not None:
            bits.append(f"{hw['gpu_power']:.1f} W" + (f" / {hw['gpu_power_limit']} W" if hw.get("gpu_power_limit") else ""))
        if hw.get("gpu_pcie_gen"):
            bits.append(f"Gen{hw['gpu_pcie_gen']}" + (f" ×{hw['gpu_pcie_width']}" if hw.get("gpu_pcie_width") else ""))
        self.minor_lbl.config(text=" · ".join(bits) if bits else "—")
        self.disk_lbl.config(text="Disk " + fmt_disk(hw.get("disk_read_mb")) + " read" +
                             (" · " + fmt_disk(hw.get("disk_write_mb")) + " write" if hw.get("disk_write_mb") is not None else ""))

        for key, (sp, color) in self.sparks.items():
            if key != "prefill_tok_s_mean":
                sp.draw(hist.get(key), color)
        self.sparks["prefill_tok_s_mean"][0].draw(hist.get("prefill_tok_s_mean"), CYAN)


def main() -> int:
    ap = argparse.ArgumentParser(description="Strata always-on-top live overlay")
    ap.add_argument("--port", type=int, default=8737, help="the usage dashboard server's port")
    ap.add_argument("--rate", type=float, default=1.0, help="refresh seconds (1-30)")
    args = ap.parse_args()
    Overlay(args.port, max(1.0, min(30.0, args.rate)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
