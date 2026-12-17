# Refresh Now Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A dashboard button that starts a posts-only, no-email refresh through the Matching listener and reloads the page when it finishes.

**Architecture:** `refresh.py` gains `--no-send-email` and a `finished` stamp. A new `scripts/refresh_now.py` holds the status and start logic; `matching_view.py` exposes it at `/matching/refresh` behind its existing owner/origin/token checks, starting the command given by `--refresh-command`. The dashboard script (in `outreach_queue.SCRIPT`, hash-pinned by the page CSP) draws the button and polls.

**Tech Stack:** Python stdlib, vanilla JS, headless Chrome tests over CDP (`tests/chrome_fixture.mjs`).

**Spec:** `docs/superpowers/specs/2026-12-17-refresh-now-design.md`

## Global Constraints

- The command comes only from `matching_view.py --refresh-command` (split with `shlex`); never from Settings or a request.
- No button at all when `--refresh-command` is not given.
- Copy: "Refresh now"; "Refreshing… started HH:MM, usually about N minutes"; "A refresh is running (started HH:MM)".
- Polling interval 15 seconds.
- `typical_minutes` = ceil(sum of `seconds` of the last report's steps other than `connections *`, `bluesky follows`, `crossref`, `email`, over 60); `null` without a report or such steps.
- Made-up data only in tests; no host names, addresses or personal names in the repo.

## Review Focus

- Double press or two devices at once: exactly one process starts; the second POST gets 409.
- Listener restarted mid-run: GET still says running (the lock), and the detached process is not killed.
- The browser launch before `refresh.py` takes its lock: GET says running from the press, not idle.
- A failed or skipped run: the page names the steps and does not reload.
- Matching unreachable: the button area says so instead of a dead button.

---

### Task 1: `refresh.py --no-send-email` and `finished`

**Files:** Modify `scripts/refresh.py`; Test `tests/test_refresh.py`

- [ ] Test `test_no_send_email_beats_settings`: Settings file with `send_email` on, `email_to` and `dashboard_url` set; `--dry-run --no-send-email` prints no `email:` step, and without the flag it does.
- [ ] Test `test_report_records_when_the_run_finished`: after `run(...)` with no steps, `refresh-report.json` has `finished` ≥ `started`.
- [ ] Add `ap.add_argument('--no-send-email', dest='send_email', action='store_false')`; add `report['finished']` before writing.
- [ ] Run `python3 -m unittest tests.test_refresh` → OK.

### Task 2: `scripts/refresh_now.py`

**Interfaces — Produces:**
- `status(data: Path, alive: bool, pressed: str | None) -> dict` with keys `running` (bool), `since` (ISO or None: the press while `alive`, else the lock's mtime), `last` (`{started, finished, ok, failed: [names], skipped: [names]}` or None), `typical_minutes` (int or None).
- `start(command: str, data: Path, cwd: Path) -> subprocess.Popen` — `shlex.split`, stdin DEVNULL, stdout+stderr appended to `data/'Pilot/refresh-now.log'` (0600), `start_new_session=True`.

- [ ] Tests in `tests/test_refresh_now.py`: empty data → `{running: False, since: None, last: None, typical_minutes: None}`; fresh lock → running, since = lock mtime; stale lock (older than `refresh.LOCK_SECONDS`) → not running; `alive=True` with no lock → running since the press; report with a non-passing step and a skip → `failed`/`skipped` names, `ok` False; the live-report step list above → `typical_minutes == 8`; `start` runs a command that writes a marker file and its output lands in the log with mode 0600.
- [ ] Implement; failed = steps where `refresh.passed` is False.
- [ ] Run the tests → OK.

### Task 3: listener endpoint

**Files:** Modify `scripts/matching_view.py`; Test `tests/test_matching_view.py`

**Interfaces — Consumes:** Task 2. `handler(graph, lock, owner, origin, self_names=frozenset(), refresh_command=None)`; `REFRESH = PATH + '/refresh'`, `REFRESH_PATHS = (REFRESH, '/refresh')`.

- [ ] Tests (class `RefreshNow`): GET without a command → `configured: false`; POST without a command → 404; POST with a bad token → 403; wrong Origin → 403; POST with a command writing a marker → 202 and the marker appears; a second POST while that process sleeps → 409; POST while a fresh lock exists → 409; GET after the press → `running: true`, `since` set.
- [ ] Implement: a `threading.Lock` around check-and-start; a daemon thread waits on the process; `--refresh-command` in `main()`.
- [ ] Run `python3 -m unittest tests.test_matching_view` → OK.

### Task 4: the button

**Files:** Modify `scripts/pilot.py` (a `<span id="refresh-now" role="status"></span>` after "Latest run"), `scripts/outreach_queue.py` (SCRIPT); Test `tests/test_refresh_browser.mjs`, `tests/dismiss_fixture.py` (optional third argument: refresh command)

- [ ] Browser test: fixture started with a command that sleeps 2 s and writes an ok report; the page shows "Refresh now"; click → text starts "Refreshing… started"; the page reloads (a `window` marker disappears). Second case: a command writing a failed report (`pilot` not ok) → text names `pilot` and no reload. Third: no command → no button.
- [ ] Implement in SCRIPT; times shown in the browser's local time as HH:MM.
- [ ] Run all Python tests and the Node tests → OK (`test_queue_browser` excepted, known fixture gap).

### Task 5: deploy and docs

- [ ] README: a "Refresh now" paragraph with a generic `--refresh-command` example.
- [ ] Host Mac (outside the repo): `~/.hermes/scripts/last_watch_refresh_now.py` (the daily wrapper plus `--skip-connections --no-send-email`); the Matching health wrapper passes `--refresh-command`; back up changed wrappers as `*.bak-20261217-refreshnow`; restart the listener; check GET `/matching/refresh` through Tailscale says `configured: true`.
