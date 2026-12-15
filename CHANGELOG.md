# Strata Usage dashboard & Strata Live overlay — changelog

The changelog starts here (2026-12-16); earlier changes are summarized below from the work records.

## 2026-12-16

- Usage dashboard — recorded per-drive history chart: added a grain dropdown next to the drive
  picker — **Daily · last 30 days** (exactly as before), **Weekly · last 8 weeks**,
  **Monthly · last 12 months**, **Yearly · all years**. The choice is remembered between visits
  (localStorage `strata_usage_drv_grain`) and the panel title follows the grain.
- Usage dashboard — **Lifetime counter, always on**: a strip above the KPI cards that is always
  visible no matter which range button is selected: total tokens, requests, whole-PC data
  sent/received, whole-PC disk read/write and estimated electricity since the first recording.
- Usage dashboard server: `/api/drives` now returns `weekly`, `monthly` and `yearly` series
  alongside `daily` (all bucketed from the recorded `drive_minutes` table in one pass).
- Strata Live overlay: every per-disk row now shows that drive's **live read and write speed**
  (e.g. `R 40.4K/s   W 24.2K/s`) under its name, beside the % of disk time.
- Added this changelog.

## 2026-12-15

- Strata Live overlay — bottom graph grid: dropped the "GPU power", "tok/s" and "disk read"
  sparklines (the three old graphs) and replaced them with **one Task-Manager-style row per
  physical disk**: a filled teal disk-activity (**active time %**) sparkline, "Disk N (letter)",
  the media type (HDD / SSD / Removable) and the current % of disk time — like the disk list in
  Task Manager. The disk media types come from a PowerShell `Get-PhysicalDisk` join, refreshed
  every 10 minutes.

## 2026-12-14 (earlier work, recorded in the work log)

- Per-drive disk monitoring: every drive on the PC (fixed AND removable) measured on its own —
  live read/write speed, capacity, used/free — and the recorded per-drive history kept in the
  usage database (`drive_minutes` table, one row per active drive per minute) with the
  "Recorded per-drive history" chart and an All-time column per drive.

## Earlier still (2026-12-12 / 2026-12-13, recorded in the work log)

- Whole-PC network + disk recording always on at 1 Hz with accurate byte totals and a short-speed
  window; data sent/received, disk read/write and combined net speed shown in the dashboard and
  the overlay; usage summary ranges (All time / Today / This week / This month / This year),
  yearly chart, cache-reuse column and selectable 1–30 s refresh.