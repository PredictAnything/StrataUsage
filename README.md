<div align="center">

# StrataUsage

**A usage dashboard + floating live panel for [Strata](https://github.com/Niko1221/Strata) — installed in one double-click, without touching a single Strata file.**

[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-blue.svg)](https://www.python.org/downloads/)
[![Platform: Windows](https://img.shields.io/badge/Platform-Windows%2010%2F11-0078d6.svg)](#)
[![Dependencies: none](https://img.shields.io/badge/Dependencies-zero%20(stdlib%20only)-orange.svg)](#)
[![Strata extension](https://img.shields.io/badge/Strata-extension-8a2be2.svg)](https://github.com/Niko1221/Strata)
[![Donate with PayPal](https://img.shields.io/badge/Donate-PayPal-00457C.svg?style=for-the-badge&logo=paypal&logoColor=white)](https://www.paypal.com/ncp/payment/8PTPK59VH9AUE)

[What you get](#what-you-get) • [Install in 60 seconds](#install-in-60-seconds) • [Features](#features) • [Screenshots](#screenshots) • [Support](#support-stratausage) • [How it works](#how-it-works) • [Troubleshooting](#troubleshooting)

</div>

---

![Strata Usage dashboard](docs/screenshots/dashboard-top.png)

## What you get

**StrataUsage** turns your Strata install into a fully instrumented machine: every token, every
request, every watt. It adds two things to an existing Strata setup —

1. **A web dashboard** (`http://127.0.0.1:8737/`) that records and charts *everything* your
   Strata models do: tokens in / out / cache-reused, requests, speeds, costs, GPU / CPU / RAM /
   disk, per-day and per-year usage, and a live recent-requests table.
2. **The "Strata Live" floating panel** — a small always-on-top window that shows decode /
   prefill speed, GPU, VRAM, CPU, RAM, temperature, power, disk and six live sparklines, so you
   can watch a generation run without opening anything.

Both come with a **one-file installer**: download this repo anywhere, double-click
**`Connect to Strata.bat`**, tell it where your Strata folder is — done. It installs everything
(for you included, if Python is missing), creates a **desktop shortcut with Strata's own icon**,
and that shortcut opens **Strata and the usage dashboard at the same time**.

Strata's own files are **never modified, patched or replaced**. StrataUsage is a pure add-on:
it reads what Strata already exposes and keeps its own database.

## Features

### 📊 Dashboard
- **Live summary cards** — total tokens, input / output / cache-reused, requests, cache-reuse
  hit rate, average speed (tok/s), estimated cost, inference time, data sent / received,
  all-traffic, net speed, disk read / write.
- **Range selector** — All time · Today · This week · This month · This year, plus per-period
  charts (tokens per day, week, month, **year**) and most-used-models ranking.
- **Card & bar toggles** — show only the cards you care about (speed, cost, time, requests…)
  and switch the token bars between input / output / reused / new.
- **Recent requests table** — model, tokens, cache reuse, speed, duration and cost for every
  finished request, straight from Strata's live history.
- **Live panel** — current run's decode & prefill tok/s, queue, generated tokens, elapsed time.
- **Hardware panel** — GPU / CPU / RAM / VRAM bars, temperature, power draw, PCIe, disk
  read/write, prefill & disk sparklines — live while a model is loaded, and via Strata's host
  app even when no model is.
- **Engine & server info** — engine build, host version, API endpoint, usage database size.
- **Selectable refresh rate** (1–30 s, default 1 s) and **cost settings** (price per kWh,
  power estimates) saved per machine.

### 🪟 Strata Live floating panel
- Always-on-top, frameless, draggable, dark — sits on the edge of your screen like a HUD.
- Decode & prefill tok/s as big numbers, reading-progress bar, generated / elapsed / reused,
  queue depth.
- GPU / CPU / RAM bars, VRAM, temperature, power, PCIe, disk read / write.
- Six live sparklines: GPU util, GPU power, CPU, tok/s, prefill, disk read.
- Open / close it from the dashboard header, or let it follow Strata automatically.

### 🧠 Smart recording
- **Request recorder** — polls Strata's own `/metrics` history every 4 s and persists every
  finished request into a local SQLite database. Restart Strata, reboot the PC — the history
  is kept and the dashboard backfills what the server still remembers.
- **Whole-PC usage while Strata is off** — when the inference server isn't running, the panel
  keeps measuring your *whole machine* (network + disk via Windows counters) and records it as
  `(system)` usage, clearly separated from model requests in every count.
- **Close-the-panel fallback** — close the floating panel with its ✕ and the dashboard opens in
  your browser automatically, but only if no dashboard tab is already open.

### 🔌 The installer
- **One double-click**: `Connect to Strata.bat` asks for your Strata folder, checks Python
  (and installs it for you via winget if missing), copies the files, creates the launcher and
  the desktop shortcut — then offers to start everything right away.
- **Desktop shortcut "Strata Usage"** with Strata's own icon: double-click and **Strata and the
  usage dashboard + floating panel open together**.
- **Zero dependencies** — pure Python standard library (http.server, sqlite3, tkinter). No pip
  installs, no node, no admin rights needed for a normal install.
- **Uninstall as cleanly as it installs** — `Uninstall Strata Usage.bat` removes exactly what it
  added and nothing else.

## Install in 60 seconds

**You need:** Windows 10/11 and [Strata](https://github.com/Niko1221/Strata) installed anywhere
on your PC. That's it — Python is handled by the installer.

1. **Download this repo** — green *Code* button → *Download ZIP*, extract it anywhere
   (or `git clone https://github.com/PredictAnything/StrataUsage`).
2. **Double-click `Connect to Strata.bat`** in the extracted folder.
3. **Paste your Strata folder** — the folder that contains `strata-desktop.exe` (you can drag
   the folder into the window). Press Enter.

The installer then checks Python (installing it for you if needed), copies the Strata Usage
files into your Strata folder, creates the desktop shortcut and asks if you want to start
everything now. Say **Y** and Strata + the dashboard + the floating panel all open together.

From then on, the desktop shortcut **"Strata Usage"** (Strata icon) is your one-click launcher
for the whole stack.

> **Where does it put things?** Only inside your Strata folder: a `webui` folder (the four
> Strata Usage files) and `Start Strata + Usage.bat`. Your usage history lives in
> `<Strata>\.strata\usage\usage.db`. Strata's own files are never touched.

## Screenshots

### The whole page at a glance
![Full dashboard](docs/screenshots/dashboard-full.png)

*Everything on one page, top to bottom: summary cards, period totals, charts, the recent-requests
table, per-drive disk history, the live run / hardware / engine row, server info and the full
history table.*

### Dashboard tour, panel by panel

**1 · Summary cards — what your models did**
![KPI tokens](docs/screenshots/shot-01-kpi-tokens.png)

*Total tokens, input / output tokens, requests, cache-reuse hit rate, average speed while
decoding, estimated cost at your electricity price, and total inference time — for the selected
range (All time / Today / This week / This month / This year).*

**2 · Summary cards — what your PC moved**
![KPI data](docs/screenshots/shot-02-kpi-data.png)

*Data sent / received and all traffic for the whole machine (every app, not just Strata), live
net speed, and disk read / write totals — measured with Windows counters even while Strata is
off, so the numbers never freeze.*

**3 · Totals per period**
![Periods](docs/screenshots/shot-03-periods.png)

*The same story per period — today, this week, this month, this year — with requests, cache
reuse, disk traffic and the estimated electricity cost of each period.*

**4 · Tokens per day & most-used models**
![Daily and models](docs/screenshots/shot-04-daily-models.png)

*A 30-day bar chart of tokens per day (stacked input + output), next to the ranking of the
models that did the most work, with their share of all tokens.*

**5 · Week / month / year**
![Week month year](docs/screenshots/shot-05-week-month-year.png)

*The same tokens-per-period chart at weekly, monthly and yearly grain — the yearly panel shows
every year on record, zero-filled, so growth over time is one glance away.*

**6 · Recent requests & per-drive disk history**
![Recent and drives](docs/screenshots/shot-06-recent-drives.png)

*The last finished requests — model, prompt / output tokens, cache reuse with hit rate, speed,
duration and cost — followed by every disk on the PC (fixed and removable) with its recorded
read / write history for the last 30 days.*

**7 · Tokens per week / month / day / year**
![Token charts](docs/screenshots/shot-07-token-charts.png)

*Four stacked charts (sent / received / disk read / disk read legends included) so you can see
exactly when the machine was working and how hard.*

**8 · Live · Hardware · Engine**
![Live hardware engine](docs/screenshots/shot-08-live-hw-engine.png)

*The live run state (idle / reading / generating with tok/s and prefill t/s), the hardware panel
— GPU, VRAM, CPU, RAM bars plus temperature, power, PCIe and disk — with six live sparklines,
and the engine card: model, context, KV cache, expert cache, drafting and vision flags.*

**9 · Server info**
![Server info](docs/screenshots/shot-09-server-info.png)

*Strata build and engine version, telemetry status, API endpoint and the size of your usage
database — the "is everything healthy" strip.*

**10 · Full history table**
![History table](docs/screenshots/shot-10-history-table.png)

*Every recorded request in one sortable-looking table: time, model, tokens, cache reuse, speed,
duration and cost — the raw ledger behind all the charts above.*

### The Strata Live floating panel
![Floating panel](docs/screenshots/floating-panel.png)

*Always on top, edge of your screen, mid-generation: decode **132 t/s** and prefill **1 182 t/s**
as big numbers, tokens generated / elapsed / from cache, then the hardware block — GPU 95 %,
VRAM 10.9 / 12 GiB, CPU, RAM, 73 °C, 156.9 W / 170 W, disk read / write — and six live sparklines
(GPU util, GPU power, CPU, tok/s, prefill, disk read). Drag it anywhere by its header; the ✕
closes it.*

## Support StrataUsage

<a href="https://www.paypal.com/ncp/payment/8PTPK59VH9AUE"><img src="https://img.shields.io/badge/Donate%20with%20PayPal-00457C?style=for-the-badge&logo=paypal&logoColor=white" alt="Donate with PayPal" height="48"></a>

**StrataUsage is free, stays free, and will stay free.** No ads, no telemetry, no account, no
locked features — the dashboard you see is the whole product. It is built, tested and maintained
in spare time on real hardware (an RTX 3060 that also has to render the screenshots on this page),
and every hour of it is an hour nobody paid for.

If this dashboard saved you a screenshot, a guess or a wasted generation, a small donation is the
cheapest way to say thanks — and it goes straight to:

- **electricity & hardware wear** — every feature is verified on a real GPU before it ships;
- **new features** — range charts, the floating panel, per-drive history all started as "one more
  thing would be nice";
- **keeping the installer honest** — new Strata versions, new Windows builds, real-user bug reports.

### What your donation does

| Amount | What it means |
|---|---|
| **$3** | A coffee. The build machine stays awake one more evening. |
| **$5** | "Lights on" — a month of electricity for testing on real hardware. |
| **$10** | Feature momentum — your feature request jumps the queue. |
| **$25+** | **Hall of fame** — your name (or link) in [SUPPORTERS.md](SUPPORTERS.md), forever. |

Donations are optional, one-click, and handled entirely by PayPal — this project never touches
your money or your data. But if you can, [press the button](https://www.paypal.com/ncp/payment/8PTPK59VH9AUE):
every donor is a reason this extension keeps existing.

<a href="https://www.paypal.com/ncp/payment/8PTPK59VH9AUE"><img src="https://img.shields.io/badge/♥%20Support%20on%20PayPal-00457C?style=for-the-badge&logo=paypal&logoColor=white" alt="Support on PayPal" height="40"></a>

## How it works

```
Strata (strata-desktop.exe)
   └─ control server  ── /metrics (live + finished-request history)
            │  read-only polling (every 4 s)
            ▼
   StrataUsage server (webui/server.py, 127.0.0.1:8737)
   ├─ request recorder  ──▶  <Strata>\.strata\usage\usage.db   (your history, SQLite)
   ├─ whole-PC sampler  ──▶  network + disk counters while Strata is off
   ├─ host sampler      ──▶  hardware via Strata's host app (no model needed)
   ├─ dashboard         ──▶  http://127.0.0.1:8737/  (this repo's index.html)
   └─ Strata Live panel ──▶  overlay.py (tkinter, always-on-top)
```

- **Read-only by design.** StrataUsage never writes into Strata, never patches its code and
  never needs its API key for anything other than reading the same metrics Strata shows itself.
- **Your data stays yours.** The SQLite database is created inside your own Strata folder and
  never leaves your PC. No telemetry, no cloud, no account.
- **Idempotent.** Requests are stored by id (`INSERT OR IGNORE`), so running StrataUsage twice,
  or Strata updating its own recorder later, can never double-count.

## Using the dashboard

| Control | What it does |
|---|---|
| **Range bar** | All time / Today / This week / This month / This year |
| **Cards** | Which summary cards are shown (all, or speed / cost / time / requests…) |
| **Bars** | Token-bar series: both, input only, output only, reused, new |
| **Overlay** | Show / hide the Strata Live floating panel |
| **Cost settings** | Price per kWh + power estimates for the est. cost figure |
| **Refresh** | 1 / 2 / 5 / 10 / 30 s polling |

Your choices are remembered in the browser (localStorage), per machine.

## Troubleshooting

| Symptom | Fix |
|---|---|
| `Connect to Strata.bat` says *strata-desktop.exe was not found* | Point it at the folder that **contains** `strata-desktop.exe` (drag the folder into the window). |
| *"Python was not found"* | The installer offers to install Python 3.13 via winget — say Y. Or install from [python.org](https://www.python.org/downloads/) with *Add py.exe to PATH* ticked, then run the bat again. |
| *Could not write into your Strata folder* | Your Strata folder needs admin rights: right-click `Connect to Strata.bat` → **Run as administrator**. |
| Dashboard opens but shows no requests | Strata must have been running when a request finished — the recorder polls Strata's live history. Make a request in Strata, wait a few seconds, refresh. |
| Port 8737 busy | The server automatically tries 8738…8756; the dashboard URL is printed in its window and stored in `<Strata>\.strata\usage\ui.port`. |
| Floating panel won't open | It needs Python with tkinter (the python.org installer includes it). Open the dashboard → **Overlay** button. |
| Want it gone | Run `Uninstall Strata Usage.bat` — it removes only what the installer added. |

## FAQ

**Does this work with any Strata version?**
It reads Strata's standard `/metrics` endpoint and host API. If a future Strata changes those,
the dashboard keeps working for everything Strata still exposes (and the whole-PC sampler keeps
recording regardless).

**Will a Strata update wipe it?**
No — StrataUsage lives in its own `webui` folder inside your Strata folder. Strata updates
replace *their* files, not yours. (If something ever does collide, the installer backs up a
foreign `webui` folder before installing.)

**Can I install it on several PCs?**
Yes — each install is independent and keeps its own history. The repo is portable: copy the
folder, run the bat.

**Is it safe?**
It's four Python files you can read top to bottom (`strata-usage/server.py`, `index.html`,
`overlay.py`, `launch.py`). It only talks to `127.0.0.1` and only writes inside your Strata
folder.

## Project layout

```
StrataUsage/
├── Connect to Strata.bat        ← the installer (double-click this)
├── Uninstall Strata Usage.bat   ← clean removal
├── README.md
├── LICENSE                      ← MIT
├── icon/
│   ├── strata-usage.ico         ← desktop-shortcut icon (Strata's mark)
│   └── strata-mark-*.svg
├── strata-usage/                ← the four files the installer copies
│   ├── server.py                ← dashboard server + recorders (stdlib only)
│   ├── index.html               ← the dashboard page
│   ├── overlay.py               ← the Strata Live floating panel
│   └── launch.py                ← headless start helper
└── docs/screenshots/            ← the pictures above
```

## Credits & license

Built as an extension for **[Strata](https://github.com/Niko1221/Strata)** — go install the
real thing, it's the engine this dashboard watches. Released under the
[MIT License](LICENSE) © 2026 Roy (PredictAnything). Use it, fork it, ship it.

<div align="center">

**One double-click. Zero dependencies. Strata's files untouched.**

If StrataUsage saves you a screenshot or two, give the repo a ⭐ —
and if it saves you real money or real time, [buy the maintainer a coffee on PayPal](https://www.paypal.com/ncp/payment/8PTPK59VH9AUE).

</div>