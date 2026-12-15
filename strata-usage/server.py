r"""Strata Usage dashboard server (stdlib only, binds 127.0.0.1).

Serves the dark-mode dashboard (index.html) and the APIs it reads:

  /api/ping      liveness, and how a second launch detects an already-running instance
  /api/heartbeat a dashboard tab pings it every 5 s - the server uses it to know whether the webui
                 is open in a browser when the Strata Live panel is closed
  /api/overview  every recorded stat: all-time totals, today / this week / this month / this year,
                 per-model usage, daily / weekly / monthly series, sessions, estimated electricity cost
  /api/live      the running Strata server's /metrics, proxied (live state, tok/s, hardware, engine)
  /api/totals    the all-time data figures (data sent/received, disk read/write) plus the current
                 combined transfer rate - the overlay's feed
  /api/drives    every drive on this PC (fixed AND removable): capacity / free, live read+write
                 speed per drive, bytes since the dashboard started, AND the recorded history -
                 all-time read/write per drive plus the last 30 days per day (drive_minutes table)
  /api/requests  the most recent recorded requests
  /api/chats     the app's chat list (titles and counts only, never message contents)
  /api/settings  the cost settings (price per kWh, power estimates) in .strata/usage/settings.json

The usage history is written by this dashboard itself: the request recorder polls the Strata server's
GET /metrics?requests=all while it is up (the finished requests the server keeps in memory) and stores
the ones it has not seen into the same database - keyed by request id, so a row is never written
twice, and no Strata file is modified. Cost is an estimate computed here from each request's
prompt/decode time and the configurable power settings - Strata runs the model on this PC, so the
"cost" of a request is the electricity it used, not a cloud fee.

Whole-PC measurement (always on, model loaded or not): Windows performance counters (PDH, via ctypes -
still stdlib only) measure the whole PC's network and disk rates once per second - the disk rate
per PHYSICAL DRIVE (every PhysicalDisk instance, not only _Total) alongside the PC-wide total; one
aggregate row
per active minute is recorded into the SAME requests table (id "sys-<minute>", model "(system)",
finish "system" - bytes only, excluded from request counts / model lists / session figures). These
system minutes carry the real data sent / received and disk read / write totals - the Strata server
itself records no byte figures, so without them the data cards would stay empty - and they are also
what the live Net speed shows, refreshed every second. The Hardware panel falls back to the Strata
desktop app's own readings (/api/monitor) while no model is loaded; model-related panels stay blank
with a clear note and fill in again the moment the inference server is reachable.

Start it with Start_Strata_UI.bat (or: py -3 webui\server.py). Close its console window to stop it.
"""
from __future__ import annotations

import argparse
import atexit
import json
import os
import re
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from collections import deque
from datetime import date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

WEBUI_DIR = Path(__file__).resolve().parent
STRATA_ROOT = WEBUI_DIR.parent
DATA_DIR = STRATA_ROOT / ".strata" / "data"
INSTANCES_DIR = DATA_DIR / "native-instances"
CHATS_DIR = DATA_DIR / "chats"
STATE_JSON = DATA_DIR / "state.json"
USAGE_DIR = STRATA_ROOT / ".strata" / "usage"
USAGE_DB = Path(os.environ.get("STRATA_USAGE_DB") or str(USAGE_DIR / "usage.db"))
SETTINGS_JSON = USAGE_DIR / "settings.json"
RUNTIME_DIRS = [STRATA_ROOT / "Strata" / "runtime",
                Path(os.environ.get("USERPROFILE", str(Path.home()))) / "AppData" / "Local" / "Strata" / "runtime"]

DEFAULT_SETTINGS = {"price_per_kwh": 15.0, "currency": "\u20b1", "power_inference_w": 120.0, "idle_power_w": 50.0}

# "n" counts model requests only: rows the dashboard itself recorded in standalone mode (finish =
# "system") carry bytes but are not requests, so every request count here stays meaningful. The byte
# sums below deliberately include those system rows - they are real data movement too.
_AGG_BASE = ("SELECT SUM(CASE WHEN COALESCE(finish,'') <> 'system' THEN 1 ELSE 0 END) AS n, "
             "COALESCE(SUM(prompt_tokens),0) AS prompt, "
             "COALESCE(SUM(output_tokens),0) AS output, COALESCE(SUM(reused),0) AS reused, "
             "COALESCE(SUM(prompt_ms),0) AS prompt_ms, COALESCE(SUM(decode_ms),0) AS decode_ms, "
             "COALESCE(SUM(drafts_offered),0) AS drafts_offered, COALESCE(SUM(drafts_accepted),0) AS drafts_accepted, "
             "COALESCE(AVG(decode_tok_s),0) AS avg_tok_s, ")
# data sent / received and disk read / write (added with the network + disk I/O figures).  net_scope is
# where the client came from: "local" (this machine), "lan" (a private network address), "other" (beyond
# the local network) - the local/lan/other columns below split the same bytes by that origin.
_AGG_NEW = ("COALESCE(SUM(net_in_bytes),0) AS net_in, COALESCE(SUM(net_out_bytes),0) AS net_out, "
            "COALESCE(SUM(disk_read_bytes),0) AS disk_read, COALESCE(SUM(disk_write_bytes),0) AS disk_write, "
            "COALESCE(SUM(CASE WHEN net_scope='local' THEN COALESCE(net_in_bytes,0)+COALESCE(net_out_bytes,0)"
            " ELSE 0 END),0) AS net_local, "
            "COALESCE(SUM(CASE WHEN net_scope='lan' THEN COALESCE(net_in_bytes,0)+COALESCE(net_out_bytes,0)"
            " ELSE 0 END),0) AS net_lan, "
            "COALESCE(SUM(CASE WHEN net_scope='other' THEN COALESCE(net_in_bytes,0)+COALESCE(net_out_bytes,0)"
            " ELSE 0 END),0) AS net_other ")
_AGG_ZERO = ("0 AS net_in, 0 AS net_out, 0 AS disk_read, 0 AS disk_write, "
             "0 AS net_local, 0 AS net_lan, 0 AS net_other ")


def _has_io(cols: set) -> bool:
    """True once the usage database carries the network/disk columns (the Strata server migrates them at
    its next start; until then the dashboard reports zeros instead of failing)."""
    return {"net_in_bytes", "net_out_bytes", "net_scope", "disk_read_bytes", "disk_write_bytes"} <= cols


def _agg_sql(has_io: bool) -> str:
    return _AGG_BASE + (_AGG_NEW if has_io else _AGG_ZERO)


def _open_bucket_locked():
    """The minute still open's bytes as (net_in, net_out, disk_read, disk_write) floats, or None.
    The caller must hold _SYS_LOCK; together with the database read that follows, this makes every
    total see the flushed rows AND the open minute atomically - a minute flush can never slip in
    between the two reads, so totals neither lag the live rate by up to a minute nor double-count."""
    b = _SYS_MINUTE
    if b["start"] is None:
        return None
    return (b["in"], b["out"], b["disk_r"], b["disk_w"])


def _add_open_bytes(agg: dict, ob) -> dict:
    """Add the open minute's bytes (see _open_bucket_locked) onto one aggregate dict."""
    if ob is None:
        return agg
    agg["net_in"] = (agg.get("net_in") or 0) + ob[0]
    agg["net_out"] = (agg.get("net_out") or 0) + ob[1]
    agg["disk_read"] = (agg.get("disk_read") or 0) + ob[2]
    agg["disk_write"] = (agg.get("disk_write") or 0) + ob[3]
    return agg


# ------------------------------------------------------------------ settings --------------------------------------------------

def load_settings() -> dict:
    out = dict(DEFAULT_SETTINGS)
    try:
        doc = json.loads(SETTINGS_JSON.read_text(encoding="utf-8"))
        for k in DEFAULT_SETTINGS:
            v = doc.get(k)
            if k == "currency" and isinstance(v, str) and v.strip():
                out[k] = v.strip()[:4]
            elif isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0:
                out[k] = float(v)
    except Exception:                                                    # noqa: BLE001 - defaults when unreadable
        pass
    return out


def save_settings(doc: dict) -> dict:
    out = load_settings()
    for k in ("price_per_kwh", "power_inference_w", "idle_power_w"):
        v = doc.get(k)
        if isinstance(v, (int, float)) and not isinstance(v, bool) and 0 <= v <= 100000:
            out[k] = float(v)
    v = doc.get("currency")
    if isinstance(v, str) and v.strip():
        out["currency"] = v.strip()[:4]
    USAGE_DIR.mkdir(parents=True, exist_ok=True)
    SETTINGS_JSON.write_text(json.dumps(out, indent=1), encoding="utf-8")
    return out


def cost_of(active_ms: float, st: dict) -> float:
    """Estimated electricity cost of `active_ms` of inference at the configured power draw."""
    if not active_ms:
        return 0.0
    hours = active_ms / 3_600_000.0
    return hours * st["power_inference_w"] / 1000.0 * st["price_per_kwh"]


# ------------------------------------------------------------------ usage db --------------------------------------------------

def _db():
    if not USAGE_DB.exists():
        return None
    conn = sqlite3.connect("file:" + USAGE_DB.as_posix() + "?mode=ro", uri=True, timeout=5)
    conn.row_factory = sqlite3.Row
    return conn


def _agg_where(conn, where: str = "", args: tuple = (), has_io: bool = False):
    sql = _agg_sql(has_io) + "FROM requests" + ((" WHERE " + where) if where else "")
    return dict(conn.execute(sql, args).fetchone())


def _periods(now: datetime | None = None):
    d = now or datetime.now()
    today = d.replace(hour=0, minute=0, second=0, microsecond=0)
    return {"today": today,
            "week": today - timedelta(days=today.weekday()),        # Monday, the local week's start
            "month": today.replace(day=1),
            "year": today.replace(month=1, day=1)}


def _model_names() -> dict:
    names = {}
    if INSTANCES_DIR.is_dir():
        for f in sorted(INSTANCES_DIR.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True):
            try:
                j = json.loads(f.read_text(encoding="utf-8"))
            except Exception:                                        # noqa: BLE001
                continue
            mn = j.get("model_name")
            if mn and mn not in names:
                names[mn] = j.get("shape_title") or mn
    return names


_BUCKET_DEFAULT = {"prompt": 0, "output": 0, "n": 0, "reused": 0,
                   "net_in": 0, "net_out": 0, "disk_read": 0, "disk_write": 0}


def overview() -> dict:
    st = load_settings()
    now = datetime.now()
    out = {"generated_at": time.time(), "settings": st, "db": str(USAGE_DB), "db_exists": USAGE_DB.exists(),
           "speed": net_speed()}
    conn = _db()
    if conn is None:
        out.update(empty=True)
        return out
    try:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(requests)")}
        has_io = _has_io(cols)
        first = conn.execute("SELECT MIN(ts) AS a, MAX(ts) AS b, "
                             "SUM(CASE WHEN COALESCE(finish,'') <> 'system' THEN 1 ELSE 0 END) AS n, "
                             "SUM(CASE WHEN finish = 'system' THEN 1 ELSE 0 END) AS sys_n "
                             "FROM requests").fetchone()
        out["first_ts"], out["last_ts"] = first["a"], first["b"]
        out["recorded"], out["sys_recorded"] = first["n"], first["sys_n"]
        with _SYS_LOCK:                       # flushed rows + the open minute, read atomically
            ob = _open_bucket_locked()
            alltime = _add_open_bytes(_agg_where(conn, has_io=has_io), ob)
            periods = _periods(now)
            out["periods"] = {}
            for name, start in periods.items():
                p = _agg_where(conn, "ts >= ?", (start.timestamp(),), has_io=has_io)
                out["periods"][name] = _add_open_bytes(p, ob)
        alltime["avg_tok_s"] = round(alltime["avg_tok_s"] or 0, 1)
        alltime["active_hours"] = round((alltime["prompt_ms"] + alltime["decode_ms"]) / 3_600_000.0, 3)
        alltime["cost"] = cost_of(alltime["prompt_ms"] + alltime["decode_ms"], st)
        out["all"] = alltime
        for p in out["periods"].values():
            p["avg_tok_s"] = round(p["avg_tok_s"] or 0, 1)
            p["active_hours"] = round((p["prompt_ms"] + p["decode_ms"]) / 3_600_000.0, 3)
            p["cost"] = cost_of(p["prompt_ms"] + p["decode_ms"], st)

        names = _model_names()
        models = []
        for r in conn.execute("SELECT model, COUNT(*) AS n, COALESCE(SUM(prompt_tokens),0) AS prompt, "
                              "COALESCE(SUM(output_tokens),0) AS output, COALESCE(SUM(reused),0) AS reused, "
                              "COALESCE(SUM(prompt_ms),0) AS prompt_ms, COALESCE(SUM(decode_ms),0) AS decode_ms, "
                              "MAX(ts) AS last_ts FROM requests WHERE COALESCE(finish,'') <> 'system' "
                              "GROUP BY model "
                              "ORDER BY prompt + output DESC"):
            m = dict(r)
            m["name"] = names.get(m["model"], m["model"] or "unknown")
            m["total"] = m["prompt"] + m["output"]
            m["cost"] = cost_of(m["prompt_ms"] + m["decode_ms"], st)
            models.append(m)
        out["models"] = models

        # one pass of the raw rows for the daily / weekly / monthly / yearly series (the usage db stays small)
        io_sel = (", net_in_bytes, net_out_bytes, disk_read_bytes, disk_write_bytes" if has_io else "")
        rows = [dict(r) for r in conn.execute(
            "SELECT ts, prompt_tokens, output_tokens, reused, finish" + io_sel + " FROM requests ORDER BY ts")]
        daily, weekly, monthly, yearly = {}, {}, {}, {}
        for r in rows:
            d = datetime.fromtimestamp(r["ts"])
            day = d.date()
            for bucket, key in ((daily, day),
                                (weekly, day - timedelta(days=day.weekday())),
                                (monthly, day.replace(day=1)),
                                (yearly, datetime(d.year, 1, 1).date())):
                b = bucket.setdefault(key.isoformat(), dict(_BUCKET_DEFAULT))
                b["prompt"] += r["prompt_tokens"] or 0
                b["output"] += r["output_tokens"] or 0
                b["reused"] += r["reused"] or 0
                if has_io:
                    b["net_in"] += r["net_in_bytes"] or 0
                    b["net_out"] += r["net_out_bytes"] or 0
                    b["disk_read"] += r["disk_read_bytes"] or 0
                    b["disk_write"] += r["disk_write_bytes"] or 0
                if (r.get("finish") or "") != "system":   # system minutes add bytes, not requests
                    b["n"] += 1

        def series(bucket, count, step):
            """`count` buckets ending at the current one (day / Monday-start week / month), gaps filled with zeros."""
            now_d = datetime.now().date()
            keys = []
            if step == "day":
                keys = [now_d - timedelta(days=count - 1 - i) for i in range(count)]
            elif step == "week":
                monday = now_d - timedelta(days=now_d.weekday())
                keys = [monday - timedelta(weeks=count - 1 - i) for i in range(count)]
            else:
                y, m0 = divmod(now_d.year * 12 + now_d.month - 1 - (count - 1), 12)
                y, m = y, m0 + 1
                for _ in range(count):
                    keys.append(datetime(y, m, 1).date())
                    y, m = (y + 1, 1) if m == 12 else (y, m + 1)
            rows = []
            for key in keys:
                b = bucket.get(key.isoformat(), _BUCKET_DEFAULT)
                rows.append({"key": key.isoformat(), **b})
            return rows

        out["daily"] = series(daily, 30, "day")
        out["weekly"] = series(weekly, 8, "week")
        out["monthly"] = series(monthly, 12, "month")
        # yearly: every year from the first recorded request up to this one (at least this year), gaps zero-filled
        first_year = datetime.fromtimestamp(first["a"]).year if first["a"] else now.year
        out["yearly"] = []
        for y in range(first_year, now.year + 1):
            k = datetime(y, 1, 1).date().isoformat()
            out["yearly"].append({"key": k, **yearly.get(k, _BUCKET_DEFAULT)})

        sessions = []
        for r in conn.execute("SELECT * FROM sessions ORDER BY started_at DESC LIMIT 25"):
            s = dict(r)
            end = s["ended_at"] or time.time()
            got = conn.execute("SELECT COUNT(*) AS n, COALESCE(SUM(prompt_tokens),0) AS prompt, "
                               "COALESCE(SUM(output_tokens),0) AS output, "
                               "COALESCE(SUM(prompt_ms),0) AS prompt_ms, COALESCE(SUM(decode_ms),0) AS decode_ms "
                               "FROM requests WHERE ts >= ? AND ts < ? AND COALESCE(finish,'') <> 'system'",
                               (s["started_at"], end)).fetchone()
            s["n"], s["prompt"], s["output"] = got["n"], got["prompt"], got["output"]
            s["open"] = s["ended_at"] is None
            s["hours"] = round((end - s["started_at"]) / 3600.0, 2)
            s["cost_requests"] = cost_of(got["prompt_ms"] + got["decode_ms"], st)
            s["cost_idle"] = s["hours"] * st["idle_power_w"] / 1000.0 * st["price_per_kwh"]
            sessions.append(s)
        out["sessions"] = sessions
        return out
    finally:
        conn.close()


def recent_requests(limit: int = 40) -> list:
    st = load_settings()
    conn = _db()
    if conn is None:
        return []
    try:
        rows = [dict(r) for r in conn.execute(
            "SELECT * FROM requests WHERE COALESCE(finish,'') <> 'system' ORDER BY ts DESC LIMIT ?",
            (max(1, min(limit, 200)),))]
        for r in rows:
            r["cost"] = cost_of((r.get("prompt_ms") or 0) + (r.get("decode_ms") or 0), st)
        return rows
    finally:
        conn.close()


def usage_totals() -> dict:
    """The all-time data figures only (no series, no sessions) plus the current combined transfer
    rate - the floating overlay polls this every second instead of the whole /api/overview."""
    conn = _db()
    if conn is None:
        return {"empty": True, "speed": net_speed()}
    try:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(requests)")}
        with _SYS_LOCK:                       # flushed rows + the open minute, read atomically
            ob = _open_bucket_locked()
            a = _add_open_bytes(_agg_where(conn, has_io=_has_io(cols)), ob)
        out = {k: a[k] for k in ("n", "net_in", "net_out", "disk_read", "disk_write",
                                 "net_local", "net_lan", "net_other")}
        out["speed"] = net_speed()
        return out
    finally:
        conn.close()


# ------------------------------------------------------------------ net speed --------------------------------------------------
# The combined transfer rate (all scopes merged - local + LAN + other - it is only a speed figure).
# Its primary source is the whole-PC PDH sampler below (once a second, always on); this stored-byte
# fallback stays as a safety net: a background sampler reads the all-time sums every couple of
# seconds and keeps a short history, so /api/totals and /api/overview can answer "how fast is
# traffic moving right now" without the caller having to diff two polls itself.

_SPEED_INTERVAL = 2.0          # seconds between samples
_SPEED_WINDOW = 30.0           # seconds of history the rate is measured over
_SPEED_STALE = 90.0            # a figure older than this counts as "no speed available"
_SPEED_SAMPLES = deque(maxlen=64)
_SPEED_STATE = {"in": None, "out": None, "window_s": 0.0, "at": 0.0}
_SPEED_LOCK = threading.Lock()


def _net_totals_now():
    """The all-time (received, sent) byte sums from the usage db, or None when it is not readable."""
    conn = _db()
    if conn is None:
        return None
    try:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(requests)")}
        if not {"net_in_bytes", "net_out_bytes"} <= cols:
            return None
        row = conn.execute("SELECT COALESCE(SUM(net_in_bytes),0), COALESCE(SUM(net_out_bytes),0) "
                           "FROM requests WHERE COALESCE(finish,'') <> 'system'").fetchone()
        return float(row[0] or 0), float(row[1] or 0)
    except Exception:                                                    # noqa: BLE001
        return None
    finally:
        conn.close()


def _speed_from(samples, window: float = _SPEED_WINDOW):
    """The rate over the last `window` seconds of (time, received, sent) samples: {"in", "out",
    "window_s"} in bytes per second, or None when there is not at least a second of history."""
    if not samples:
        return None
    t1, i1, o1 = samples[-1]
    base = next((s for s in samples if s[0] >= t1 - window), samples[0])
    dt = t1 - base[0]
    if dt < 1.0:
        return None
    return {"in": max(0.0, i1 - base[1]) / dt, "out": max(0.0, o1 - base[2]) / dt, "window_s": dt}


def _speed_sampler():
    """One daemon thread: sample the stored byte sums, keep a short history, recompute the rate."""
    while True:
        tot = _net_totals_now()
        if tot is None:
            time.sleep(_SPEED_INTERVAL)
            continue
        now = time.time()
        with _SPEED_LOCK:
            if _SPEED_SAMPLES and (tot[0] < _SPEED_SAMPLES[-1][1] or tot[1] < _SPEED_SAMPLES[-1][2]):
                _SPEED_SAMPLES.clear()          # the database was replaced: start the history over
            _SPEED_SAMPLES.append((now, tot[0], tot[1]))
            sp = _speed_from(_SPEED_SAMPLES)
            if sp is not None:
                _SPEED_STATE.update({**sp, "at": now})
        time.sleep(_SPEED_INTERVAL)


def net_speed():
    """The current combined transfer rate in bytes per second ({"in", "out", "window_s"}), or None
    when no figure is available yet (no samples, a stale sampler, or no usable database).

    Two sources, one figure: the whole-PC PDH rate (every NIC, every application) is sampled once a
    second all the time - model loaded or not - and is what the figure shows; only when those
    counters are unavailable does the stored byte sums' rate take over, so the Net speed card and
    the overlay keep showing real traffic either way."""
    with _SYS_LOCK:
        sys_fresh = _SYS["active"] and time.time() - _SYS["at"] <= _SPEED_STALE
        sys_samples = list(_SYS_SAMPLES) if sys_fresh else None
    if sys_samples:
        sp = _speed_from(sys_samples, _SYS_SPEED_WINDOW)
        if sp is not None:
            return {"in": sp["in"], "out": sp["out"], "window_s": round(sp["window_s"], 1), "source": "system"}
    with _SPEED_LOCK:
        st = dict(_SPEED_STATE)
    if st["in"] is None or time.time() - st["at"] > _SPEED_STALE:
        return None
    return {"in": st["in"], "out": st["out"], "window_s": round(st["window_s"], 1), "source": "stored"}


# ------------------------------------------------------------------ whole-PC sampling ---------------------------------------------
# The dashboard measures the machine itself, all the time - model loaded or not - so the Net speed
# card, the data figures, the disk figures and the overlay all show real traffic:
#   - Windows performance counters (PDH, through ctypes - still stdlib only) give the whole PC's
#     network (every "Network Interface" instance, all applications), the disk total (PhysicalDisk
#     _Total) AND every physical drive on its own (every PhysicalDisk instance, fixed or removable)
#     rates once per second; a sampler integrates them into cumulative bytes and keeps the live
#     speed fresh (the same 1 s refresh the dashboard's Refresh selector drives);
#   - one aggregate row per ACTIVE minute is recorded into the SAME requests table the request
#     recorder writes: id "sys-<minute-start>", model "(system)", finish "system", bytes only. The
#     queries above exclude those rows from request counts, model lists and session figures, so every
#     model-oriented number keeps its meaning while the byte totals gain the real traffic. These
#     minutes are the ONLY source of byte figures: the deployed Strata server records none of its
#     own (its /metrics carries no net/disk bytes), so counting only request rows would leave the
#     data cards empty for every download the server serves;
#   - nothing is counted twice: the request recorder stores token / timing rows with zero bytes, and
#     the system minutes integrate the same NIC / disk counters once, whatever applications move them.

if os.name == "nt":
    import ctypes
    import ctypes.wintypes as _wt

    class _PdhCValue(ctypes.Structure):
        _fields_ = [("status", ctypes.c_ulong), ("value", ctypes.c_double)]

    _PDH_FMT_DOUBLE = 0x200          # PDHGetFormattedCounterValue's double flag (required: other
    _PERF_DETAIL_WIZARD = 260        # flag combos alone return PDH_INVALID_ARGUMENT)
    _PDH_MORE_DATA = 0x800007D2      # expected from the first, size-probing PdhEnumObjectItemsW pass

    class _Pdh:
        """Whole-PC network + disk rates from Windows performance counters.

        Counters: every "Network Interface" instance's Bytes Received/sec + Bytes Sent/sec (the whole
        PC, all applications - not only Strata; the object has no loopback instance to skip on Windows,
        but a "loopback" name would be dropped anyway), PhysicalDisk(_Total)'s Disk Read/Write
        Bytes/sec - and the SAME two counters for EVERY PhysicalDisk instance, so each physical
        drive (fixed or removable, whatever volume is mounted on it) is measured on its own. Any
        failure leaves ok=False and the caller simply keeps no system figures."""

        def __init__(self):
            self.ok = False
            self.err = None
            self._pdh = None
            self.query = None
            self.net = []            # [(handle_recv, handle_sent)] per NIC instance
            self.disk = None         # (handle_read, handle_write)
            self.disks = []          # [(instance_name, handle_read, handle_write)] per physical drive

        def open(self) -> "_Pdh":
            try:
                pdh = ctypes.WinDLL("Pdh")
                pdh.PdhOpenQueryW.argtypes = [_wt.LPCWSTR, ctypes.c_ulonglong, ctypes.POINTER(ctypes.c_void_p)]
                pdh.PdhAddEnglishCounterW.argtypes = [ctypes.c_void_p, _wt.LPCWSTR, ctypes.c_ulonglong,
                                                      ctypes.POINTER(ctypes.c_void_p)]
                pdh.PdhCollectQueryData.argtypes = [ctypes.c_void_p]
                pdh.PdhGetFormattedCounterValue.argtypes = [ctypes.c_void_p, _wt.DWORD,
                                                            ctypes.POINTER(_wt.DWORD), ctypes.c_void_p]
                pdh.PdhEnumObjectItemsW.argtypes = [_wt.LPCWSTR, _wt.LPCWSTR, _wt.LPCWSTR, ctypes.c_void_p,
                                                    ctypes.POINTER(_wt.DWORD), ctypes.c_void_p,
                                                    ctypes.POINTER(_wt.DWORD), _wt.DWORD, _wt.DWORD]
                pdh.PdhEnumObjectItemsW.restype = ctypes.c_ulong   # unsigned: PDH_MORE_DATA is 0x800007D2
                self._pdh = pdh
                q = ctypes.c_void_p()
                if pdh.PdhOpenQueryW(None, 0, ctypes.byref(q)) != 0:
                    self.err = "PdhOpenQueryW failed"
                    return self
                self.query = q
                for inst in self._enum("Network Interface"):
                    if "loopback" in inst.lower():
                        continue
                    hin = self._add(r"\Network Interface(%s)\Bytes Received/sec" % inst)
                    hout = self._add(r"\Network Interface(%s)\Bytes Sent/sec" % inst)
                    if hin and hout:
                        self.net.append((hin, hout))
                dr = self._add(r"\PhysicalDisk(_Total)\Disk Read Bytes/sec")
                dw = self._add(r"\PhysicalDisk(_Total)\Disk Write Bytes/sec")
                self.disk = (dr, dw) if (dr and dw) else None
                for inst in self._enum("PhysicalDisk"):
                    if inst == "_Total":
                        continue
                    hir = self._add(r"\PhysicalDisk(%s)\Disk Read Bytes/sec" % inst)
                    hiw = self._add(r"\PhysicalDisk(%s)\Disk Write Bytes/sec" % inst)
                    hpt = self._add("\\PhysicalDisk(%s)\\%% Disk Time" % inst)
                    if hir and hiw:
                        self.disks.append((inst, hir, hiw, hpt))
                self.ok = bool(self.net) and self.disk is not None
                if not self.ok:
                    self.err = "no usable counters"
            except Exception as e:                                            # noqa: BLE001
                self.err = "%s: %s" % (type(e).__name__, e)
            return self

        def _add(self, path):
            h = ctypes.c_void_p()
            if self._pdh.PdhAddEnglishCounterW(self.query, path, 0, ctypes.byref(h)) != 0:
                return None
            return h

        def _enum(self, object_name) -> list:
            """Instance names of a performance object (two-pass: size probe, then fill)."""
            pdh = self._pdh
            for _ in range(3):
                need_c, need_i = ctypes.c_ulong(0), ctypes.c_ulong(0)
                rc = pdh.PdhEnumObjectItemsW(None, None, object_name, None, ctypes.byref(need_c),
                                             None, ctypes.byref(need_i), _PERF_DETAIL_WIZARD, 0)
                if rc not in (0, _PDH_MORE_DATA):
                    return []
                buf_c = ctypes.create_unicode_buffer(max(1, need_c.value))
                buf_i = ctypes.create_unicode_buffer(max(1, need_i.value))
                rc = pdh.PdhEnumObjectItemsW(None, None, object_name, buf_c, ctypes.byref(need_c),
                                             buf_i, ctypes.byref(need_i), _PERF_DETAIL_WIZARD, 0)
                if rc == 0:
                    raw = ctypes.string_at(ctypes.addressof(buf_i), max(0, need_i.value) * 2)
                    return [s for s in raw.decode("utf-16-le", "replace").split("\0") if s]
            return []

        def sample(self):
            """{"in", "out", "disk_r", "disk_w"} in bytes per second plus "disks":
            {instance_name: {"r": B/s, "w": B/s}} for every physical drive the counters report,
            or None when the counters do not have a valid reading yet (the first collect after
            opening always fails this way)."""
            if not self.ok:
                return None
            try:
                if self._pdh.PdhCollectQueryData(self.query) != 0:
                    return None

                def rd(h):
                    cv = _PdhCValue()
                    if self._pdh.PdhGetFormattedCounterValue(h, _PDH_FMT_DOUBLE, None, ctypes.byref(cv)) != 0:
                        return None
                    return cv.value

                rx = sum(v for v in (rd(h) for h, _ in self.net) if v is not None)
                tx = sum(v for v in (rd(h) for _, h in self.net) if v is not None)
                dr, dw = rd(self.disk[0]), rd(self.disk[1])
                if dr is None or dw is None:
                    return None
                disks = {}
                for inst, hr, hw, hp in self.disks:
                    vr, vw = rd(hr), rd(hw)
                    if vr is not None and vw is not None:
                        vp = rd(hp) if hp else None
                        disks[inst] = {"r": float(vr), "w": float(vw),
                                       "pct": (None if vp is None else float(vp))}
                return {"in": float(rx), "out": float(tx), "disk_r": float(dr), "disk_w": float(dw),
                        "disks": disks}
            except Exception:                                                # noqa: BLE001
                return None


_SYS_INTERVAL = 1.0             # seconds between whole-PC samples: the 1 s refresh the UI offers
_SYS_SPEED_WINDOW = 5.0         # seconds of history the live rate is measured over - short enough
                                # to change visibly on every 1 s refresh, long enough to stay stable
_SYS_LOCK = threading.Lock()
_SYS = {"active": False, "ok": False, "err": None, "at": 0.0}
_SYS_PDH = None                 # _Pdh once opened (ok or not), retried every minute while failing
_SYS_PDH_AT = 0.0
_SYS_CUM = {"in": 0.0, "out": 0.0, "disk_r": 0.0, "disk_w": 0.0}     # integrated since this start
_SYS_SAMPLES = deque(maxlen=64)                                        # (t, cum_in, cum_out) for the speed
_SYS_LAST_T = None
_SYS_MINUTE = {"start": None, "in": 0.0, "out": 0.0, "disk_r": 0.0, "disk_w": 0.0}
_SYS_ROWS = 0                   # aggregate minutes recorded by this process (shown by /api/live)

# Per-physical-drive figures: the same sampler integrates every PhysicalDisk instance's counters, so
# each drive (fixed or removable) is measured on its own next to the PC-wide total. _DRIVE_CUM holds
# the bytes read/written since this dashboard started; _DRIVE_RATES the latest sample's B/s.
_DRIVE_CUM = {}                 # instance name -> {"r": bytes, "w": bytes}
_DRIVE_RATES = {}               # instance name -> {"r": B/s, "w": B/s}
_DRIVE_PCT_HIST = {}            # instance name -> deque of recent % Disk Time samples (1 s apart)
_DRV_MIN = {}                   # instance name -> {"r": bytes, "w": bytes} for the minute still open
_DRV_MIN_START = None           # when that open minute began (epoch, floored to the minute)
_DRIVE_META = []                # [{letter, label, fs, type, total, free}] per mounted drive
_DRIVE_META_AT = 0.0            # refreshed at most every 30 s so plugging a drive in gets picked up
_DRIVE_TYPES = {0: "unknown", 1: "no root", 2: "removable", 3: "fixed", 4: "network",
                 5: "CD-ROM", 6: "RAM disk"}
_DISK_TYPES = {}                # physical disk number -> "HDD" / "SSD" / "Removable" (Task Manager style)
_DISK_TYPES_AT = 0.0            # when the media-type map was last refreshed (10 min apart)


def _drive_meta():
    """Every mounted drive with its letter, volume label, file system, type (fixed / removable / ...)
    and capacity, via the Windows API - stdlib only. Refreshed every 30 s so a removable drive that
    is plugged in (or pulled out) appears / disappears on its own. Empty off Windows or on failure."""
    global _DRIVE_META, _DRIVE_META_AT
    if os.name != "nt":
        return []
    now = time.time()
    if _DRIVE_META and now - _DRIVE_META_AT < 30.0:
        return _DRIVE_META
    out = []
    try:
        import ctypes
        import ctypes.wintypes as _wt
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.GetLogicalDrives.restype = ctypes.c_uint32   # no W suffix: the export takes no arguments
        k32.GetDriveTypeW.argtypes = [_wt.LPCWSTR]
        k32.GetDriveTypeW.restype = ctypes.c_uint
        k32.GetVolumeInformationW.argtypes = [_wt.LPCWSTR, ctypes.c_void_p, _wt.DWORD,
                                              ctypes.POINTER(ctypes.c_ulong), ctypes.POINTER(ctypes.c_ulong),
                                              ctypes.POINTER(ctypes.c_ulong), ctypes.c_void_p, _wt.DWORD]
        k32.GetDiskFreeSpaceExW.argtypes = [_wt.LPCWSTR, ctypes.POINTER(ctypes.c_ulonglong),
                                            ctypes.POINTER(ctypes.c_ulonglong),
                                            ctypes.POINTER(ctypes.c_ulonglong)]
        mask = k32.GetLogicalDrives()
        for i in range(26):
            if not (mask >> i) & 1:
                continue
            letter = chr(65 + i)
            root = letter + ":\\"
            try:
                dtype = k32.GetDriveTypeW(root)
                label = ctypes.create_unicode_buffer(261)
                fs = ctypes.create_unicode_buffer(261)
                flags = ctypes.c_ulong(0)
                k32.GetVolumeInformationW(root, label, 261, None, None, ctypes.byref(flags), fs, 261)
                avail = ctypes.c_ulonglong(0)
                total = ctypes.c_ulonglong(0)
                free = ctypes.c_ulonglong(0)
                # measured order on this box: p1 = bytes available to caller, p2 = total bytes,
                # p3 = total free bytes (verified against Get-Volume on C: and E:)
                k32.GetDiskFreeSpaceExW(root, ctypes.byref(avail), ctypes.byref(total),
                                        ctypes.byref(free))
                out.append({"letter": letter, "label": label.value, "fs": fs.value,
                            "type": _DRIVE_TYPES.get(dtype, "type %d" % dtype),
                            "total": int(total.value), "free": int(free.value)})
            except Exception:                                            # noqa: BLE001
                continue                                                 # a drive that cannot be queried
    except Exception:                                                # noqa: BLE001
        return _DRIVE_META                                             # is simply left out
    _DRIVE_META, _DRIVE_META_AT = out, now
    return out


def _instance_letter(inst: str):
    """The drive letter inside a PhysicalDisk instance name ("1 E:" -> "E"), or None when the disk
    carries no mounted volume (its instance is then just the disk number)."""
    m = re.search(r"([A-Za-z]):", inst or "")
    return m.group(1).upper() if m else None


def _disk_num(inst: str):
    """The physical disk number inside a PhysicalDisk instance name ("2 E:" -> 2), or 999 when the
    name does not start with a number (sorting only)."""
    m = re.match(r"\s*(\d+)", inst or "")
    return int(m.group(1)) if m else 999


def _disk_view() -> list:
    """Task-Manager-style rows, one per physical disk: number, letter, media type (HDD / SSD /
    Removable), the current % Disk Time, the live read / write rates and the last minute of %
    samples - what the Strata Live overlay's disk graphs draw."""
    with _SYS_LOCK:
        rates = dict(_DRIVE_RATES)
        hist = {k: list(v) for k, v in _DRIVE_PCT_HIST.items()}
    out = []
    for inst in sorted(rates, key=lambda s: (_disk_num(s), s)):
        d = rates[inst]
        num = _disk_num(inst)
        out.append({"instance": inst, "num": (None if num == 999 else num),
                    "letter": _instance_letter(inst), "type": _DISK_TYPES.get(num),
                    "pct": d.get("pct"), "r": d.get("r"), "w": d.get("w"),
                    "hist": hist.get(inst, [])})
    return out


def _disk_types_once():
    """Map every physical disk number to the media type Task Manager shows (HDD / SSD / Removable):
    Get-PhysicalDisk's MediaType, joined to Win32_DiskDrive's Index (the same number the performance
    counter instances carry) by serial number, falling back to DeviceId == Index. USB sticks with no
    reported media type become "Removable". One PowerShell call, at most every 10 minutes; a failed
    query leaves the map as it was (the overlay then shows the disks without a type)."""
    global _DISK_TYPES, _DISK_TYPES_AT
    if os.name != "nt":
        return
    now = time.time()
    if _DISK_TYPES and now - _DISK_TYPES_AT < 600.0:
        return
    script = (
        "$pd = @(Get-PhysicalDisk); $wd = @(Get-CimInstance Win32_DiskDrive);"
        "foreach ($w in $wd) {"
        " $ws = ($w.SerialNumber -replace '\\s','');"
        " $m = $pd | Where-Object { $s2 = ($_.SerialNumber -replace '\\s',''); $s2 -and $ws -and $s2 -eq $ws }"
        " | Select-Object -First 1;"
        " if (-not $m) { $m = $pd | Where-Object { $_.DeviceId -eq $w.Index } | Select-Object -First 1 };"
        " if ($m) {"
        "  $med = [string]$m.MediaType; $bus = [string]$m.BusType;"
        "  $t = if ($bus -eq 'USB' -and ($med -eq '' -or $med -eq 'Unspecified')) { 'Removable' }"
        "       elseif ($med -eq 'SSD' -or $med -eq 'HDD') { $med } else { '' };"
        "  if ($t) { '{0}|{1}' -f $w.Index, $t } } }")
    try:
        cp = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                            capture_output=True, text=True, timeout=45,
                            creationflags=0x08000000 if os.name == "nt" else 0)   # CREATE_NO_WINDOW
    except Exception:                                                    # noqa: BLE001
        return
    out = {}
    for line in (cp.stdout or "").splitlines():
        parts = [p.strip() for p in line.strip().split("|")]
        if len(parts) == 2 and parts[0].isdigit() and parts[1] in ("HDD", "SSD", "Removable"):
            out[int(parts[0])] = parts[1]
    if out:
        _DISK_TYPES = out
    _DISK_TYPES_AT = now


def _disk_types_refresh():
    """Daemon thread: keep the disk media-type map fresh (the first pass runs right at startup)."""
    while True:
        try:
            _disk_types_once()
        except Exception:                                                # noqa: BLE001
            pass
        time.sleep(600.0)

# The schema control/serve/usage_log.py creates, copied so the dashboard can be the FIRST writer on a
# machine where Strata has never run (standalone recording then works from a fresh install); usage_log
# opens with CREATE TABLE IF NOT EXISTS + the same guarded ALTERs, so it accepts this unchanged.
_SYS_SCHEMA = """
CREATE TABLE IF NOT EXISTS requests (
    id              TEXT PRIMARY KEY,
    ts              REAL NOT NULL,
    model           TEXT,
    finish          TEXT,
    prompt_tokens   INTEGER DEFAULT 0,
    reused          INTEGER DEFAULT 0,
    output_tokens   INTEGER DEFAULT 0,
    prompt_ms       REAL DEFAULT 0,
    decode_ms       REAL DEFAULT 0,
    decode_tok_s    REAL,
    duration_s      REAL,
    hit_rate        REAL,
    drafts_offered  INTEGER DEFAULT 0,
    drafts_accepted INTEGER DEFAULT 0,
    disk_read_bytes  INTEGER DEFAULT 0,
    disk_write_bytes INTEGER DEFAULT 0,
    net_in_bytes     INTEGER DEFAULT 0,
    net_out_bytes    INTEGER DEFAULT 0,
    net_scope        TEXT
);
CREATE INDEX IF NOT EXISTS idx_requests_ts ON requests(ts);
CREATE INDEX IF NOT EXISTS idx_requests_model ON requests(model);
CREATE TABLE IF NOT EXISTS sessions (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at  REAL NOT NULL,
    ended_at    REAL,
    model       TEXT,
    instance_id TEXT,
    pid         INTEGER
);
CREATE TABLE IF NOT EXISTS drive_minutes (
    id          TEXT PRIMARY KEY,
    ts          REAL NOT NULL,
    letter      TEXT,
    instance    TEXT,
    read_bytes  INTEGER DEFAULT 0,
    write_bytes INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_drive_minutes_ts ON drive_minutes(ts);
"""
_SYS_MIGRATE = (("disk_read_bytes", "INTEGER DEFAULT 0"),
                ("disk_write_bytes", "INTEGER DEFAULT 0"),
                ("net_in_bytes", "INTEGER DEFAULT 0"),
                ("net_out_bytes", "INTEGER DEFAULT 0"),
                ("net_scope", "TEXT"))


def _sys_pdh():
    """The opened counter set, or None when unavailable (retried at most once a minute)."""
    global _SYS_PDH, _SYS_PDH_AT
    now = time.time()
    if _SYS_PDH is not None and (_SYS_PDH.ok or now - _SYS_PDH_AT < 60.0):
        return _SYS_PDH if _SYS_PDH.ok else None
    p = _Pdh()
    p.open()
    _SYS_PDH, _SYS_PDH_AT = p, now
    with _SYS_LOCK:
        _SYS["ok"], _SYS["err"] = p.ok, p.err
    return p if p.ok else None


def _writer_conn():
    """A writable connection to the usage database: WAL + fsync per commit (a power cut loses at most
    the record in flight, never the database), busy timeout for the Strata server's own writer, and
    the schema created / migrated on first use so this process can be the FIRST writer."""
    USAGE_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(USAGE_DB), timeout=10)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=FULL")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.executescript(_SYS_SCHEMA)
    have = {r[1] for r in conn.execute("PRAGMA table_info(requests)")}
    for col, decl in _SYS_MIGRATE:              # an older database gains the io columns here
        if col not in have:
            conn.execute("ALTER TABLE requests ADD COLUMN " + col + " " + decl)
    return conn


def _sys_record(start: float, bucket: dict, duration: float) -> bool:
    """One aggregate minute into the same requests table the request recorder writes. Idempotent per
    minute (INSERT OR IGNORE on the "sys-<minute>" id); silent on any database problem."""
    try:
        conn = _writer_conn()
        try:
            conn.execute("INSERT OR IGNORE INTO requests (id, ts, model, finish, prompt_tokens, reused,"
                         " output_tokens, prompt_ms, decode_ms, decode_tok_s, duration_s, hit_rate,"
                         " drafts_offered, drafts_accepted, disk_read_bytes, disk_write_bytes,"
                         " net_in_bytes, net_out_bytes, net_scope)"
                         " VALUES (?,?,?,'system',0,0,0,0,0,NULL,?,NULL,0,0,?,?,?,?,'system')",
                         ("sys-%d" % int(start), float(start), "(system)", float(duration),
                          int(round(bucket["disk_r"])), int(round(bucket["disk_w"])),
                          int(round(bucket["in"])), int(round(bucket["out"]))))
            conn.commit()
            return True
        finally:
            conn.close()
    except Exception:                                                    # noqa: BLE001
        return False


def _sys_flush_minute(start: float, bucket: dict, duration: float) -> bool:
    """Record a finished minute - a minute without a single byte is skipped (it says nothing)."""
    global _SYS_ROWS
    if bucket["in"] + bucket["out"] + bucket["disk_r"] + bucket["disk_w"] <= 0:
        return False
    if _sys_record(start, bucket, duration):
        _SYS_ROWS += 1
        return True
    return False


def _drv_flush_minute(start: float):
    """Record the finished minute for EVERY drive that moved bytes into the drive_minutes table -
    one idempotent row per drive-minute (id "drv-<letter or instance>-<minute>", INSERT OR IGNORE),
    so the per-drive all-time figures and the per-day chart survive restarts. Drives that were idle
    this minute get no row. Silent on any database problem."""
    if not _DRV_MIN:
        return
    try:
        conn = _writer_conn()
        try:
            for inst, b in _DRV_MIN.items():
                if b["r"] + b["w"] <= 0:
                    continue
                letter = _instance_letter(inst)
                conn.execute("INSERT OR IGNORE INTO drive_minutes"
                             " (id, ts, letter, instance, read_bytes, write_bytes)"
                             " VALUES (?,?,?,?,?,?)",
                             ("drv-%s-%d" % (letter or inst, int(start)), float(start),
                              letter, inst, int(round(b["r"])), int(round(b["w"]))))
            conn.commit()
        finally:
            conn.close()
    except Exception:                                                    # noqa: BLE001
        pass


def _sys_tick(now: float):
    """One whole-PC measurement tick: sample the counters, integrate into the cumulative bytes and
    the current minute's bucket, roll the minute over when it ends. Returns the rates, or None."""
    global _SYS_LAST_T, _DRV_MIN_START
    p = _sys_pdh()
    if p is None:
        return None
    rates = p.sample()
    if rates is None:
        return None
    dt = _SYS_INTERVAL if _SYS_LAST_T is None else max(0.0, min(10.0, now - _SYS_LAST_T))
    _SYS_LAST_T = now
    with _SYS_LOCK:
        for k in _SYS_CUM:
            _SYS_CUM[k] += rates[k] * dt
            _SYS_MINUTE[k] += rates[k] * dt
        for inst, d in (rates.get("disks") or {}).items():   # every physical drive on its own
            c = _DRIVE_CUM.setdefault(inst, {"r": 0.0, "w": 0.0})
            c["r"] += d["r"] * dt
            c["w"] += d["w"] * dt
            _DRIVE_RATES[inst] = {"r": d["r"], "w": d["w"], "pct": d.get("pct")}
            h = _DRIVE_PCT_HIST.setdefault(inst, deque(maxlen=60))
            if d.get("pct") is not None:
                h.append(d["pct"])
            b = _DRV_MIN.setdefault(inst, {"r": 0.0, "w": 0.0})
            b["r"] += d["r"] * dt
            b["w"] += d["w"] * dt
        m_start = int(now // 60) * 60
        if _SYS_MINUTE["start"] is None:
            _SYS_MINUTE["start"] = m_start
            _DRV_MIN_START = m_start
        elif m_start != _SYS_MINUTE["start"]:
            _sys_flush_minute(_SYS_MINUTE["start"], dict(_SYS_MINUTE), 60.0)
            _drv_flush_minute(_DRV_MIN_START)      # the per-drive minute ends with it
            _DRV_MIN.clear()
            _SYS_MINUTE.update({"start": m_start, "in": 0.0, "out": 0.0, "disk_r": 0.0, "disk_w": 0.0})
            _DRV_MIN_START = m_start
        _SYS_SAMPLES.append((now, _SYS_CUM["in"], _SYS_CUM["out"]))
        _SYS.update(active=True, at=now)
    return rates


def _sys_flush_open():
    """Record the minute still open when the dashboard stops, so its bytes are not lost."""
    with _SYS_LOCK:
        if _SYS["active"] and _SYS_MINUTE["start"] is not None:
            _sys_flush_minute(_SYS_MINUTE["start"], dict(_SYS_MINUTE),
                              max(1.0, time.time() - _SYS_MINUTE["start"]))
            _drv_flush_minute(_DRV_MIN_START)
            _DRV_MIN.clear()
            _SYS_MINUTE.update({"start": None, "in": 0.0, "out": 0.0, "disk_r": 0.0, "disk_w": 0.0})


def _sys_sampler():
    """Daemon thread: measures the whole PC once per second, always - whether or not the Strata
    inference server is up. Its samples feed the live Net speed and the cumulative byte totals that
    become the per-minute system rows; the request recorder stores token/timing rows with no bytes,
    so the two never count the same traffic twice."""
    while True:
        try:
            _sys_tick(time.time())
        except Exception:                                                # noqa: BLE001
            pass
        time.sleep(_SYS_INTERVAL)


atexit.register(_sys_flush_open)   # never lose the minute in flight when the dashboard closes


# ------------------------------------------------------------------ request recorder -------------------------------------------
# The Strata control server keeps the last 500 finished requests in memory and serves them at
# GET /metrics?requests=all, but nothing in the deployed Strata tree persists them (the old
# control/serve/usage_log.py patch is not part of it, and Strata's own files are never modified
# here). This recorder - part of the standalone dashboard - polls that endpoint while the server is
# reachable and writes every request it has not seen into the SAME usage database, keyed by the
# request id (INSERT OR IGNORE on the primary key): a row is never written twice, requests the
# server still remembers are restored even after the dashboard was closed, and this dashboard stays
# the single writer of model-request history. The per-request network/disk byte columns stay 0 -
# /metrics does not carry them; the whole-PC system minutes above are the byte totals' only source,
# whether or not the server is up.

_REC_INTERVAL = 4.0            # seconds between history polls while the server is reachable
_REC_LOCK = threading.Lock()
_REC = {"seen": None,          # request ids already stored (seeded from the database on first use)
        "db_n": None,          # row count at the last pass, to notice a replaced/shrunk database
        "rows": 0,             # rows this process stored
        "at": 0.0,             # when the last successful poll finished
        "error": None}
_REC_SEEN_MAX = 3000           # past this many ids, rebuild the set from the database


def _ready_info(url: str):
    """(instance_id, pid, model_id) of the runtime ready file that announced `url`, or three Nones."""
    want = (url or "").rstrip("/").lower()
    for d in RUNTIME_DIRS:
        if not d.is_dir():
            continue
        for f in sorted(d.glob("app-*.ready.json"), key=lambda p: p.stat().st_mtime, reverse=True):
            try:
                j = json.loads(f.read_text(encoding="utf-8"))
            except Exception:                                            # noqa: BLE001
                continue
            if (j.get("api_url") or "").rstrip("/").lower() == want:
                return j.get("instance_id"), j.get("pid"), j.get("model_id")
    return None, None, None


def _rec_session(conn, since: float, model, url: str):
    """One sessions row per server run: close the open session at this run's start (the previous
    server ended when this one took over) and open this one - the standalone equivalent of the
    session rows the old Strata-side recorder wrote."""
    open_row = conn.execute("SELECT started_at FROM sessions WHERE ended_at IS NULL "
                            "ORDER BY started_at DESC LIMIT 1").fetchone()
    if open_row is not None and open_row[0] >= since - 1.0:
        return                                          # already tracking this run
    if open_row is not None:
        conn.execute("UPDATE sessions SET ended_at=? WHERE ended_at IS NULL", (since,))
    if not conn.execute("SELECT 1 FROM sessions WHERE ABS(started_at - ?) < 1.0", (since,)).fetchone():
        inst_id, pid, model_id = _ready_info(url)
        conn.execute("INSERT INTO sessions (started_at, model, instance_id, pid) VALUES (?,?,?,?)",
                     (since, model or model_id, inst_id, pid))


def _rec_poll(url: str, key):
    """One history pass: store every finished request the server still remembers that is not in the
    database yet, and keep the sessions table in step with the server's runs. Never raises loudly -
    the sampler loop retries on the next pass."""
    m = _http_json(url.rstrip("/") + "/metrics?requests=all", key, timeout=4.0)
    hist = m.get("requests") or []
    model = (m.get("engine") or {}).get("model")
    conn = _writer_conn()
    try:
        n = conn.execute("SELECT COUNT(*) FROM requests").fetchone()[0]
        if _REC["seen"] is None or (_REC["db_n"] is not None and n < _REC["db_n"] - 64):
            # first pass of this process, or the database shrank (replaced / trimmed): the id set is
            # only what the database now holds - everything the server still remembers is stored again
            _REC["seen"] = {r[0] for r in conn.execute("SELECT id FROM requests")}
        _REC["db_n"] = n
        for rec in hist:                               # newest first
            rid = rec.get("id")
            if not rid or rid in _REC["seen"]:
                continue
            _REC["seen"].add(rid)
            cur = conn.execute("INSERT OR IGNORE INTO requests (id, ts, model, finish, prompt_tokens,"
                               " reused, output_tokens, prompt_ms, decode_ms, decode_tok_s, duration_s,"
                               " hit_rate, drafts_offered, drafts_accepted)"
                               " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                               (rid, float(rec.get("time") or 0), model, rec.get("finish"),
                                int(rec.get("prompt_tokens") or 0), int(rec.get("reused") or 0),
                                int(rec.get("output_tokens") or 0), float(rec.get("prompt_ms") or 0),
                                float(rec.get("decode_ms") or 0), rec.get("decode_tok_s"),
                                float(rec.get("duration_s") or 0), rec.get("hit_rate"),
                                int(rec.get("drafts_offered") or 0), int(rec.get("drafts_accepted") or 0)))
            if cur.rowcount:
                _REC["rows"] += 1
        since = (m.get("totals") or {}).get("since")
        if since:
            _rec_session(conn, float(since), model, url)
        conn.commit()
        if len(_REC["seen"]) > _REC_SEEN_MAX:         # bound the set: ids are never reused, so the
            _REC["seen"] = {r[0] for r in conn.execute(   # newest 2500 are all a re-run can meet
                "SELECT id FROM requests ORDER BY ts DESC LIMIT 2500")}
        with _REC_LOCK:
            _REC["at"] = time.time()
            _REC["error"] = None
    finally:
        conn.close()


def _rec_sampler():
    """Daemon thread: while the Strata inference server is reachable, keep its finished-request
    history stored in the usage database. Strata is only ever read from, never modified."""
    while True:
        try:
            live = _refresh_live()
            if live["ok"] and live.get("url"):
                _rec_poll(live["url"], live.get("key"))
        except Exception as e:                          # noqa: BLE001 - a failed poll retries next pass
            with _REC_LOCK:
                _REC["error"] = type(e).__name__
        time.sleep(_REC_INTERVAL)


# ------------------------------------------------------------------ chats --------------------------------------------------

def chats(limit: int = 50) -> list:
    try:
        idx = json.loads((CHATS_DIR / "index.json").read_text(encoding="utf-8"))
    except Exception:                                                    # noqa: BLE001
        return []
    items = sorted(idx.get("chats") or [], key=lambda c: c.get("updatedAt") or "", reverse=True)
    out = []
    for c in items[:limit]:
        row = {"id": c.get("id"), "title": c.get("title") or "(untitled)",
               "createdAt": c.get("createdAt"), "updatedAt": c.get("updatedAt")}
        try:
            j = json.loads((CHATS_DIR / (c["id"] + ".json")).read_text(encoding="utf-8"))
            msgs = (j.get("session") or {}).get("messages") or []
            row["messages"] = len(msgs)
            row["user"] = sum(1 for m in msgs if m.get("role") == "user")
            row["models"] = sorted({m.get("model") for m in msgs if m.get("model")})
        except Exception:                                                # noqa: BLE001
            row["messages"] = None
        out.append(row)
    return out


# ------------------------------------------------------------------ Strata discovery ------------------------------------------

_live_lock = threading.Lock()
_live = {"url": None, "key": None, "metrics": None, "checked": 0.0, "ok": False, "error": None,
         "auth_only": False}


def _http_json(url: str, key: str | None, timeout: float = 3.0):
    req = urllib.request.Request(url)
    if key:
        req.add_header("Authorization", "Bearer " + key)
        req.add_header("x-api-key", key)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def _ready_urls() -> list:
    urls, seen = [], set()
    for d in RUNTIME_DIRS:
        if not d.is_dir():
            continue
        for f in sorted(d.glob("app-*.ready.json"), key=lambda p: p.stat().st_mtime, reverse=True):
            if f.name in seen:
                continue
            seen.add(f.name)
            try:
                u = json.loads(f.read_text(encoding="utf-8")).get("api_url")
            except Exception:                                            # noqa: BLE001
                continue
            if u:
                urls.append(u)
    return urls


def _candidate_keys() -> list:
    keys = []
    if INSTANCES_DIR.is_dir():
        for f in sorted(INSTANCES_DIR.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True):
            try:
                k = json.loads(f.read_text(encoding="utf-8")).get("api_key")
            except Exception:                                            # noqa: BLE001
                continue
            if k:
                keys.append(k)
    try:
        k = (json.loads(STATE_JSON.read_text(encoding="utf-8")).get("serving") or {}).get("apiKey")
        if k:
            keys.append(k)
    except Exception:                                                    # noqa: BLE001
        pass
    out = []
    for k in keys:
        if k not in out:
            out.append(k)
    return out


def _refresh_live(force: bool = False) -> dict:
    with _live_lock:
        now = time.time()
        # the dashboard can refresh Live/Hardware every second (its Refresh selector); keep this cache
        # under the shortest rate so each poll gets a fresh /metrics snapshot. Strata's /metrics is an
        # in-memory view (its own telemetry thread samples the hardware), so this is cheap.
        if not force and _live["metrics"] is not None and now - _live["checked"] < 0.75:
            return _live
        _live["checked"] = now
        err = None
        found = False
        saw_auth = False
        for url in _ready_urls()[:3]:
            keys = ([_live["key"]] if _live["key"] else []) + _candidate_keys()
            for key in keys[:16]:
                try:
                    m = _http_json(url.rstrip("/") + "/metrics", key, timeout=2.5)
                    _live.update(url=url, key=key, metrics=m, ok=True, error=None)
                    found = True
                    break
                except urllib.error.HTTPError as e:
                    if e.code in (401, 403):
                        saw_auth = True                               # a stale key: try the next one
                        continue
                    err = "HTTP %d" % e.code
                    break
                except Exception as e:                                  # noqa: BLE001
                    err = type(e).__name__
                    break
            if found:
                break
        if not found:
            _live["metrics"], _live["ok"] = None, False
            # the server may still be UP with a key this dashboard does not have: for the standalone
            # sampler that means Strata is recording after all, so it must not measure alongside it
            _live["auth_only"] = saw_auth and err is None
            if err:
                _live["error"] = err
        else:
            _live["auth_only"] = False
        return _live


def live_view() -> dict:
    state = _refresh_live()
    m = state["metrics"]
    out = {"online": state["ok"], "url": state["url"], "error": state["error"], "checked": state["checked"]}
    with _SYS_LOCK:
        out["system"] = {"active": _SYS["active"], "ok": _SYS["ok"], "err": _SYS["err"], "rows": _SYS_ROWS}
    out["disks"] = _disk_view()              # per-physical-disk graphs: independent of the model state
    if not state["ok"] or not m:
        out["host"] = _host_view()          # hardware fallback while the model is not loaded
        return out
    totals = m.get("totals") or {}
    since = totals.get("since")
    out.update(model=(m.get("engine") or {}).get("model"),
               server_since=since,
               uptime_s=round(time.time() - since) if since else None,
               metrics={k: m.get(k) for k in ("engine", "live", "hardware", "hardware_static", "totals",
                                              "requests", "history", "conversation_cache", "time")})
    return out


# ------------------------------------------------------------------ per-drive view ---------------------------------------------

_DRV_HIST_LOCK = threading.Lock()
_DRV_HIST = {"at": 0.0, "all": {}, "daily": [], "weekly": [], "monthly": [], "yearly": [],
             "first": None}   # cached 10 s: drives_view is polled every refresh second, the table grows


def _drv_history(days: int = 30) -> dict:
    """The recorded per-drive history from the drive_minutes table: all-time read/write per drive
    (keyed by letter, or the instance name for a disk without a volume) plus four series - per day
    for the last `days` local days, per Monday-start week for the last 8 weeks, per month for the
    last 12 months and per year for every recorded year; the dashboard's grain dropdown picks one.
    Cached for 10 s so the dashboard's 1 s refresh does not re-scan."""
    with _DRV_HIST_LOCK:
        now = time.time()
        if _DRV_HIST["all"] and now - _DRV_HIST["at"] < 10.0:
            return dict(_DRV_HIST)
        all_t, first = {}, None
        daily, weekly, monthly, yearly = [], [], [], []
        try:
            conn = sqlite3.connect(str(USAGE_DB), timeout=10)
            conn.execute("PRAGMA busy_timeout=5000")
            try:
                for key, r, w in conn.execute(
                        "SELECT COALESCE(NULLIF(letter,''), instance),"
                        " COALESCE(SUM(read_bytes),0), COALESCE(SUM(write_bytes),0)"
                        " FROM drive_minutes GROUP BY COALESCE(NULLIF(letter,''), instance)"):
                    all_t[key] = {"r": int(r or 0), "w": int(w or 0)}
                row = conn.execute("SELECT MIN(ts) FROM drive_minutes").fetchone()
                first = row[0] if row else None
                # every (local day, drive) total in one pass; the four series bucket these days
                off = time.altzone if time.daylight and time.localtime().tm_isdst else time.timezone
                last_day = int((now + off) // 86400)
                rows = conn.execute(
                    "SELECT CAST((ts + ?) / 86400 AS INT) AS d,"
                    " COALESCE(NULLIF(letter,''), instance) AS k,"
                    " COALESCE(SUM(read_bytes),0), COALESCE(SUM(write_bytes),0)"
                    " FROM drive_minutes GROUP BY d, k", (off,)).fetchall()
                by_day = {}
                for d, k, r, w in rows:
                    by_day.setdefault(d, {})[k] = {"r": int(r or 0), "w": int(w or 0)}
                epoch = datetime(1970, 1, 1)

                def merge(agg, key, drives):
                    tgt = agg.setdefault(key, {})
                    for k, v in drives.items():
                        e = tgt.setdefault(k, {"r": 0, "w": 0})
                        e["r"] += v["r"]; e["w"] += v["w"]

                def day_iso(d):
                    return (epoch + timedelta(days=d)).date().isoformat()

                daily = [{"day": day_iso(d), "drives": by_day.get(d, {})}
                         for d in range(last_day - days + 1, last_day + 1)]
                # weeks start Monday: local day 0 (1970-01-01) was a Thursday, so (d + 3) % 7 is
                # the Monday=0 weekday of that local day
                monday = last_day - ((last_day + 3) % 7)
                wk = {}
                for d, drives in by_day.items():
                    merge(wk, d - ((d + 3) % 7), drives)
                weekly = [{"day": day_iso(monday - 7 * i), "drives": wk.get(monday - 7 * i, {})}
                          for i in range(7, -1, -1)]
                # months: the last 12 local months, the current one last
                today = (epoch + timedelta(days=last_day)).date()
                y, mo = today.year, today.month
                for _ in range(11):
                    y, mo = (y - 1, 12) if mo == 1 else (y, mo - 1)
                mon = {}
                for d, drives in by_day.items():
                    dt = (epoch + timedelta(days=d)).date()
                    merge(mon, (dt.year, dt.month), drives)
                months = []
                for _ in range(12):
                    months.append((y, mo))
                    y, mo = (y + 1, 1) if mo == 12 else (y, mo + 1)
                monthly = [{"day": date(yy, mm, 1).isoformat(), "drives": mon.get((yy, mm), {})}
                           for yy, mm in months]
                # years: every recorded year up to this one
                yr = {}
                for d, drives in by_day.items():
                    merge(yr, (epoch + timedelta(days=d)).year, drives)
                first_year = datetime.fromtimestamp(first).year if first else today.year
                yearly = [{"day": date(yy, 1, 1).isoformat(), "drives": yr.get(yy, {})}
                          for yy in range(first_year, today.year + 1)]
            finally:
                conn.close()
        except Exception:                                                    # noqa: BLE001
            pass
        _DRV_HIST.update(at=now, all=all_t, daily=daily, weekly=weekly, monthly=monthly,
                         yearly=yearly, first=first)
        return dict(_DRV_HIST)


def drives_view() -> dict:
    """Every drive on this PC - fixed AND removable - with its capacity, live read+write speed and
    the bytes read/written since this dashboard started. Drives come from the Windows API (letter,
    label, type, capacity); speeds and totals from the per-PhysicalDisk-instance PDH counters the
    sampler integrates. A drive whose counters are not up yet still shows its capacity with null
    speeds, and a disk without a mounted volume appears with no letter."""
    metas = _drive_meta()
    hist = _drv_history()
    with _SYS_LOCK:
        cum = {k: dict(v) for k, v in _DRIVE_CUM.items()}
        rates = dict(_DRIVE_RATES)
        open_min = {k: dict(v) for k, v in _DRV_MIN.items()}
        sys_ok = _SYS["ok"] and _SYS["active"]

    def _row(inst, letter, label, fs, dtype, total, free):
        r = rates.get(inst) or {}
        key = letter or inst                       # the history table keys drives the same way
        rec = hist["all"].get(key) or {"r": 0, "w": 0}
        ob = open_min.get(inst) or {"r": 0.0, "w": 0.0}   # the minute still open, not yet recorded
        return {"instance": inst, "letter": letter, "label": label, "fs": fs, "type": dtype,
                "total": total, "free": free,
                "read_s": r.get("r"), "write_s": r.get("w"),
                "cum_read": (cum.get(inst) or {}).get("r", 0.0),
                "cum_write": (cum.get(inst) or {}).get("w", 0.0),
                "all_read": rec["r"] + ob["r"], "all_write": rec["w"] + ob["w"]}

    out = []
    for m in metas:                                   # mounted drives, in letter order
        letter = m["letter"]
        inst = next((i for i in set(list(cum) + list(rates)) if _instance_letter(i) == letter), None)
        out.append(_row(inst, letter, m["label"], m["fs"], m["type"], m["total"], m["free"]))
    for inst in sorted(set(list(cum) + list(rates))):   # disks with no mounted volume
        if inst and not _instance_letter(inst):
            out.append(_row(inst, None, "", "", "disk", None, None))
    return {"drives": out, "daily": hist["daily"], "weekly": hist["weekly"],
            "monthly": hist["monthly"], "yearly": hist["yearly"],
            "first_recorded": hist["first"],
            "at": time.time(), "ok": sys_ok,
            "error": None if sys_ok else "counters not available yet"}


# ------------------------------------------------------------------ desktop host ----------------------------------------------
# The Strata desktop app's host server (strata-desktop.exe's node process) reports real hardware
# readings - GPU / CPU / RAM / disk - whether or not a model is loaded. When the inference server is
# unreachable, /api/live falls back to it so the Hardware panel keeps working; the panel is blank
# only when the Strata app itself is closed. The host's port is dynamic (the shell asks for 47831
# and takes a free port when it is busy, and writes nothing down), so it is discovered from the
# desktop log's "strata host · http://127.0.0.1:<port>" line, then the saved preference, then 47831
# and a small scan above it. A background thread keeps a fresh snapshot while the engine is down -
# polling /api/monitor is also what keeps the host's own hardware sampling alive.

_HOST_LOCK = threading.Lock()
_HOST = {"port": None, "ok": False, "at": 0.0, "snap": None, "static": None, "static_at": 0.0,
         "error": None}
_LOCAL_APPDATA = Path(os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local"))
_HOST_LOG_DIR = _LOCAL_APPDATA / "Strata" / "logs"
_HOST_PREFS = _LOCAL_APPDATA / "Strata" / "shell-prefs.json"


def _host_port_from_log():
    """The host URL the newest desktop log lines announce at startup, or None."""
    try:
        files = sorted(_HOST_LOG_DIR.glob("desktop-*.log"), key=lambda p: p.stat().st_mtime, reverse=True)[:3]
    except OSError:
        return None
    for f in files:
        try:
            size = f.stat().st_size
            with open(f, "rb") as fh:
                fh.seek(max(0, size - 262144))
                tail = fh.read().decode("utf-8", "replace")
        except OSError:
            continue
        m = re.findall(r"strata host\s*·\s*http://127\.0\.0\.1:(\d+)", tail)
        if m:
            return int(m[-1])
    return None


def _host_candidates() -> list:
    out = []
    p = _host_port_from_log()
    if p:
        out.append(p)
    try:
        p = int(json.loads(_HOST_PREFS.read_text(encoding="utf-8")).get("port") or 0)
        if p and p not in out:
            out.append(p)
    except Exception:                                                    # noqa: BLE001
        pass
    for cand in [47831] + list(range(47832, 47852)):
        if cand not in out:
            out.append(cand)
    return out


def _host_probe(port: int, timeout: float = 1.2):
    try:
        j = _http_json("http://127.0.0.1:%d/api/monitor" % port, None, timeout=timeout)
    except Exception:                                                    # noqa: BLE001
        return None
    return j if isinstance(j, dict) and "hardware" in j else None


def _host_update():
    """Find the desktop host (or re-check the cached one) and refresh its snapshot. The probes run
    OUTSIDE the lock: a discovery pass must never block /api/live's quick read of the cache."""
    now = time.time()
    with _HOST_LOCK:
        if _HOST["ok"] and now - _HOST["at"] < 4.0:
            return
        port, static, static_at = _HOST["port"], _HOST["static"], _HOST["static_at"]
    snap = _host_probe(port) if port else None
    if snap is None:
        for cand in _host_candidates()[:4]:          # bounded per pass: a closed app must not
            if cand == port:                         # stall the sampler for long
                continue
            snap = _host_probe(cand, timeout=0.8)
            if snap is not None:
                port = cand
                break
    now = time.time()
    if snap is None:
        with _HOST_LOCK:
            _HOST.update(ok=False, at=now, error="not found")
        return
    if static is None or now - static_at > 300:
        try:                                          # the static names change only on hardware
            hw = _http_json("http://127.0.0.1:%d/api/hardware" % port, None, timeout=3.0)
            gpus = hw.get("gpus") or []
            name = (hw.get("accelerator") or {}).get("label") or (gpus[0].get("name") if gpus else None)
            static = {"gpu_name": name, "cpu_name": (hw.get("cpu") or {}).get("model")}
            static_at = now
        except Exception:                            # noqa: BLE001
            pass
    with _HOST_LOCK:
        _HOST.update(port=port, ok=True, at=now, snap=snap, static=static, static_at=static_at,
                     error=None)


def _host_sampler():
    """Daemon thread: keeps the hardware fallback fresh while the inference server is unreachable."""
    while True:
        try:
            live = _refresh_live()
            if not live["ok"] and not live.get("auth_only"):
                _host_update()
        except Exception:                                # noqa: BLE001
            pass
        time.sleep(4.0)


def _host_view():
    """The desktop host's readings mapped into the engine /metrics shape the Hardware panel reads
    (hardware / hardware_static / history with exactly those keys), or None when it is not up."""
    with _HOST_LOCK:
        if not _HOST["ok"] or not _HOST["snap"]:
            return None
        snap = dict(_HOST["snap"])
        static = dict(_HOST["static"] or {})
        url = "http://127.0.0.1:%d" % _HOST["port"]

    hws = snap.get("hardware") or {}
    g0 = (hws.get("gpus") or [{}])[0]

    def gib(v):
        return v * 2 ** 30 if isinstance(v, (int, float)) else None

    def mbs(gbs):
        return gbs * 1024 if isinstance(gbs, (int, float)) else None

    hw = {"gpu_util": hws.get("gpuLoad"),
          "gpu_mem_used": gib(hws.get("vramUsedGb")),
          "gpu_mem_total": gib(hws.get("vramTotalGb")),
          "gpu_temp": hws.get("gpuTempC"),
          "gpu_power": hws.get("powerW"),
          "gpu_power_limit": hws.get("powerLimitW"),
          "gpu_pcie_gen": g0.get("pcieGen"),
          "gpu_pcie_width": g0.get("pcieWidth"),
          "gpu_pcie_rx_mb": hws.get("pcieRxMbs"),
          "cpu": hws.get("cpuLoad"),
          "ram_used": gib(hws.get("ramUsedGb")),
          "ram_total": gib(hws.get("ramTotalGb")),
          "disk_read_mb": mbs(hws.get("diskReadGbs")),
          "disk_write_mb": hws.get("diskWriteMbs")}
    hist_rows = snap.get("history") or []
    hist = {key: [e.get(src) for e in hist_rows if e.get(src) is not None]
            for key, src in (("gpu_util", "gpuLoad"), ("gpu_power", "powerW"), ("cpu", "cpuLoad"),
                             ("tok_s", "outputTps"), ("prefill_tok_s_mean", "promptTps"))}
    hist["disk_read_mb"] = [mbs(e.get("diskReadGbs")) for e in hist_rows]
    return {"url": url, "hardware": hw, "hardware_static": static, "history": hist}


# ------------------------------------------------------------------ overlay --------------------------------------------------

_PORT = 8737                                    # the port actually bound in main(); the overlay polls /api/live on it
_overlay_lock = threading.Lock()
_overlay_proc = None
_UI_URL = ""                                   # the dashboard's own url - the overlay-closed fallback opens it
_dashboard_seen = 0.0                         # the last /api/heartbeat from a dashboard tab
_DASHBOARD_FRESH_S = 15.0                    # a tab that pinged within this many seconds counts as open


def _overlay_running() -> bool:
    """True while the overlay process is alive (the x button kills it; the watcher reaps the handle)."""
    with _overlay_lock:
        return _overlay_proc is not None and _overlay_proc.poll() is None


def _note_heartbeat() -> None:
    global _dashboard_seen
    _dashboard_seen = time.time()


def _dashboard_open() -> bool:
    """True while a dashboard tab pings /api/heartbeat - the webui is open in a browser."""
    return (time.time() - _dashboard_seen) < _DASHBOARD_FRESH_S


def _overlay_show_existing(port: int) -> None:
    """Ask the already-running instance (a second launch only opens the browser) to show the panel."""
    try:
        req = urllib.request.Request("http://127.0.0.1:%d/api/overlay" % port,
                                     data=json.dumps({"action": "show"}).encode("utf-8"),
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=5) as r:
            r.read()
    except Exception:                                        # noqa: BLE001
        pass


def _overlay_start(rate: float) -> None:
    global _overlay_proc
    with _overlay_lock:
        if _overlay_proc is not None and _overlay_proc.poll() is None:
            return
        cmd = [sys.executable, str(WEBUI_DIR / "overlay.py"), "--port", str(_PORT),
               "--rate", str(round(rate, 1))]
        kwargs = {"creationflags": 0x08000000} if os.name == "nt" else {}   # CREATE_NO_WINDOW: no console window
        _overlay_proc = subprocess.Popen(cmd, cwd=str(WEBUI_DIR), **kwargs)


def _overlay_stop() -> None:
    global _overlay_proc
    with _overlay_lock:
        proc, _overlay_proc = _overlay_proc, None
    if proc is not None and proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()


atexit.register(_overlay_stop)


def _overlay_watch() -> None:
    """The x-button fallback: when the overlay process exits on its own - the user closed the floating
    panel, and _overlay_stop did not stop it - open the dashboard in the default browser, but only when
    no dashboard tab is open (an open tab pings /api/heartbeat every 5 s), so a webui that is already
    open never gets a second copy.  Stops from the dashboard's Overlay button or at shutdown take the
    _overlay_stop path, which clears the handle first, so they never reach this."""
    global _overlay_proc
    while True:
        time.sleep(1.0)
        try:
            with _overlay_lock:
                proc = _overlay_proc
                if proc is None or proc.poll() is None:
                    continue
                _overlay_proc = None
            if _UI_URL and not _dashboard_open():
                threading.Thread(target=webbrowser.open, args=(_UI_URL,), daemon=True,
                                 name="overlay-closed-open-ui").start()
        except Exception:                                    # noqa: BLE001
            pass


# ------------------------------------------------------------------ http --------------------------------------------------

class Handler(BaseHTTPRequestHandler):
    server_version = "StrataUsageUI/1.0"

    def log_message(self, *args):                                        # quiet: this runs next to the model
        pass

    def _send(self, code: int, body: bytes, ctype: str = "application/json; charset=utf-8"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code: int = 200):
        self._send(code, json.dumps(obj, ensure_ascii=False, default=str).encode("utf-8"))

    def do_GET(self):
        url = urlparse(self.path)
        path = url.path
        try:
            if path in ("/", "/index.html"):
                html = (WEBUI_DIR / "index.html").read_bytes()
                self._send(200, html, "text/html; charset=utf-8")
            elif path == "/api/ping":
                self._json({"ok": True, "app": "strata-usage-ui", "time": time.time()})
            elif path == "/api/heartbeat":
                _note_heartbeat()                           # the dashboard tab says "I am open"
                self._json({"ok": True})
            elif path == "/api/overview":
                _note_heartbeat()                           # only the dashboard page asks for this -
                self._json(overview())                      # an open tab is open even before it pings
            elif path == "/api/live":
                self._json(live_view())
            elif path == "/api/totals":
                self._json(usage_totals())
            elif path == "/api/drives":
                self._json(drives_view())
            elif path == "/api/overlay":
                _note_heartbeat()                           # the dashboard's Overlay-button poll - same proof
                self._json({"running": _overlay_running()})
            elif path == "/api/requests":
                q = parse_qs(url.query)
                self._json({"requests": recent_requests(int((q.get("limit") or ["40"])[0]))})
            elif path == "/api/chats":
                self._json({"chats": chats()})
            elif path == "/api/settings":
                self._json(load_settings())
            else:
                self._json({"error": "not found"}, 404)
        except Exception as e:                                           # noqa: BLE001 - the page shows the error
            self._json({"error": "%s: %s" % (type(e).__name__, e)}, 500)

    def do_POST(self):
        url = urlparse(self.path)
        try:
            length = int(self.headers.get("Content-Length") or 0)
            doc = json.loads(self.rfile.read(min(length, 65536)).decode("utf-8")) if length else {}
        except Exception:                                                # noqa: BLE001
            doc = {}
        if url.path == "/api/settings":
            self._json({"settings": save_settings(doc if isinstance(doc, dict) else {})})
        elif url.path == "/api/overlay":
            doc = doc if isinstance(doc, dict) else {}
            action = doc.get("action") or "toggle"
            try:
                rate = float(doc.get("rate") or 1)
            except (TypeError, ValueError):
                rate = 1.0
            rate = max(1.0, min(30.0, rate))
            if action == "show":
                _overlay_start(rate)
            elif action == "hide":
                _overlay_stop()
            else:                                             # toggle
                if _overlay_running():
                    _overlay_stop()
                else:
                    _overlay_start(rate)
            self._json({"running": _overlay_running(), "action": action})
        else:
            self._json({"error": "not found"}, 404)


def _already_running(port: int):
    try:
        with urllib.request.urlopen("http://127.0.0.1:%d/api/ping" % port, timeout=1) as r:
            return json.loads(r.read().decode("utf-8"))
    except Exception:                                                    # noqa: BLE001
        return None


def main() -> int:
    ap = argparse.ArgumentParser(description="Strata usage dashboard")
    ap.add_argument("--port", type=int, default=8737)
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--auto-overlay", action="store_true",
                    help="open the Strata Live floating panel together with the dashboard")
    args = ap.parse_args()

    for port in range(args.port, args.port + 20):
        ping = _already_running(port)
        if isinstance(ping, dict) and ping.get("app") == "strata-usage-ui":
            print("Strata Usage UI is already running: http://127.0.0.1:%d/" % port)
            if not args.no_browser:
                webbrowser.open("http://127.0.0.1:%d/" % port)
                _note_heartbeat()                            # a tab is on its way: the close-the-overlay
                                                             # fallback must not mistake it for "closed"
            if args.auto_overlay:
                _overlay_show_existing(port)
            return 0
        try:
            httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
            break
        except OSError:
            continue
    else:
        print("no free port found near %d" % args.port)
        return 1

    global _PORT, _UI_URL
    _PORT = httpd.server_address[1]                  # the overlay polls /api/live on exactly this port
    _UI_URL = "http://127.0.0.1:%d/" % httpd.server_address[1]
    threading.Thread(target=_speed_sampler, daemon=True, name="net-speed").start()
    threading.Thread(target=_sys_sampler, daemon=True, name="sys-sampler").start()
    threading.Thread(target=_rec_sampler, daemon=True, name="req-recorder").start()
    threading.Thread(target=_host_sampler, daemon=True, name="host-sampler").start()
    threading.Thread(target=_overlay_watch, daemon=True, name="overlay-watch").start()
    threading.Thread(target=_disk_types_refresh, daemon=True, name="disk-types").start()
    ThreadingHTTPServer.daemon_threads = True
    url = "http://127.0.0.1:%d/" % httpd.server_address[1]
    USAGE_DIR.mkdir(parents=True, exist_ok=True)
    try:
        (USAGE_DIR / "ui.port").write_text(str(httpd.server_address[1]), encoding="utf-8")
    except Exception:                                                    # noqa: BLE001
        pass
    print("Strata Usage UI: " + url)
    print("usage database:  " + str(USAGE_DB))
    print("(close this window to stop the dashboard)")
    if args.auto_overlay:
        _overlay_start(1.0)                           # the floating panel opens together with the dashboard
    if not args.no_browser:
        webbrowser.open(url)
        _note_heartbeat()                            # we opened it ourselves: the close-the-overlay
                                                     # fallback must not open a second copy right away
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
