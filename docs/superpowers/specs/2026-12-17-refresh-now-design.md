# Refresh now

## Intent

The owner wants to see what people posted since the morning run without waiting for the next day. A button on the
dashboard starts a refresh of posts and reloads the page onto the result.

## Goals

- A **Refresh now** button beside "Latest run" at the top of the dashboard.
- Pressing it starts a posts-only refresh: no connection lists (they change slowly; the daily run reads them) and no
  email (the daily run stays the only one that emails).
- While it runs the button area reads "Refreshing… started 14:02, usually about 8 minutes". "Usually" is derived from
  the last run report's non-connection steps, and left out when there is no report.
- When the run finishes cleanly the page reloads itself. When it fails, the page says which steps failed or were
  skipped and keeps showing the previous run.
- Any refresh already running (the 08:00 one, or a press from another device) shows "A refresh is running (started
  08:00)" instead of a button, and the page reloads when it ends cleanly.

## Non-goals

- A full refresh from the button. Choosing which networks to read.
- Hermes job history for manual runs (see Approaches).

## Anti-goals

- A second refresh running beside another one.
- The web page choosing what command runs: the command comes only from the listener's own start-up flags, never from
  the Settings file or a request.
- Personal or host-specific values in the repository.

## Approaches

1. **Hermes runs a second, paused job on demand (`hermes cron run`).** Manual runs land in Hermes history. Rejected:
   `hermes cron run` un-pauses the job (cron/jobs.py `trigger_job`), so a manual-only job would start firing on its
   schedule.
2. **The Matching listener starts a configured command (chosen).** The listener already serves the dashboard's
   same-origin requests with the owner, origin and token checks Dismiss uses. It gains `--refresh-command`; without it
   there is no button. On the host Mac the command is a wrapper beside the daily one that adds `--skip-connections
   --no-send-email`. Manual runs are recorded where every run already is: `Pilot/refresh-report.json`, plus
   `Pilot/refresh-now.log` for their output.
3. **The listener runs `refresh.py` itself with built-in arguments.** Rejected: duplicates the deployment wrapper's
   paths and environment, and hardcodes the posts-only choice into the listener.

## Decided

- `refresh.py --no-send-email` turns email off even when Settings has it on (flag beats file).
- `refresh-report.json` gains `finished`.
- Listener endpoints at `/matching/refresh` (and `/refresh`, since tailscale serve strips the mount):
  - GET → `{configured, running, since, last, typical_minutes, token}`. Running means the refresh lock is fresh or
    the process this listener started is still alive (it covers the browser launch before `refresh.py` takes the lock).
  - POST with the page token → 202 and starts the command detached (own session, so a listener restart does not stop
    it); 409 if running; 404 if not configured; the usual 403s.
- The page polls every 15 seconds while a refresh runs.
- The watched run has ended when the report's `finished` is at or after the time the page started watching (the press,
  or the lock's time for a run already going). `started` would not do: `refresh.py` stamps it just before taking the lock.

## Left to the builder

Wording of the failure line, styling, and where the status logic lives (a small module the listener calls).
