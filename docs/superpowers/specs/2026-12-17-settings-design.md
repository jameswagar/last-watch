# Settings

## Why
Last Watch's numbers and personal values are spread across four Hermes wrapper scripts and code defaults. Changing
one (the 260-week contact window, the email address, a YouTube channel) means editing a script on the host. A
Settings tab puts every value in one place you can see and change from the dashboard, and the runs read it from there.

## Goals
- One settings file is the single source of truth for the deployment. Every run reads it at start.
- A **Settings** tab in Matching shows every value with its meaning and default. You can edit all of them, your email
  address and name included.
- Every save is checked first. A bad value is refused with a reason and never reaches a run.
- Each change is confirmed before it's saved, and kept in a history you can undo.
- A change applies from the next run of each job. Nothing reruns because you saved.

## Non-goals
- **The schedule.** Times and days stay in Hermes for now (decided 2026-12-16).
- **Ports and the data folder.** The settings file lives in the data folder, so the folder can't be a setting. Ports
  are wiring between processes, not preferences.
- **Secrets.** Tokens stay in the secret store. The file holds no credentials.

## Anti-goals
- A setting that silently does nothing, or that a run quietly ignores when it's invalid.
- A save that breaks the 8:00 run.
- A second place where the same value is also set and drifts out of step.

## Approaches
- **A. Settings file + tab in Matching (chosen).** Matching already has owner-only sign-in, CSRF protection and
  form handling. The runs read one JSON file. Command-line flags still win over the file for one-off manual runs, so a
  person can still follow the runbook by hand.
- **B. Store settings in `graph.db`.** One fewer file, but it mixes preferences with collected data, makes backups and
  hand edits harder, and the wrapper scripts can't read it without the app's code. Rejected.
- **C. Edit the wrapper scripts from the UI.** Keeps today's layout, but it means a web form rewriting Python files.
  Rejected.

## What's in Settings
Grouped as on the page. Defaults are today's values. Fields marked † come from the current wrapper scripts and are
filled in once, during the switch.

| Group | Setting | Type and check | Default | Used by |
|---|---|---|---|---|
| You | Your names† | list of names, at least 1 | — | refresh, audit, discover, Matching |
| You | Your email addresses† | list of email addresses, at least 1 | — | audit (`--own`) |
| People | Contact window | weeks, 4–1040 | 260 | audit, discover |
| People | "New contact" period | days, 1–365 | 30 | refresh → pilot |
| Dashboard | Post window | days, 7–730 | 120 | refresh |
| Dashboard | Dismissed posts kept | days, 1–365 | 30 | refresh → pilot |
| Dashboard | Time zone | IANA name that exists | America/Los_Angeles | refresh |
| Dashboard | Dashboard link† | https URL | — | email |
| Email | Send the daily email† | on/off | off | refresh |
| Email | Send to† | email address; required when sending is on | — | email |
| Networks | Facebook, Instagram, Hub, Mastodon, YouTube, Bluesky feed† | on/off each | on, on, off, off, off, off | refresh |
| Networks | Bluesky account† | handle or DID | — | refresh |
| Networks | Watched YouTube channels† | list of `@handle` or `UC…` id, each with a person's name | — | refresh → pilot |
| Networks | Profiles sampled per network per run | 1–20 | 3 | refresh |
| Networks | Score new posts with Jev† | on/off | off | refresh |
| Discovery | People looked up per network per week | 1–200 | 50 | discover |
| Discovery | Recheck someone after | days, 7–365 | 28 | discover |
| Discovery | Pause between browser lookups | seconds, 10–120 (plus up to 10 s jitter) | 20 | discover |
| Sources (advanced) | Beeper index† | existing file | — | refresh, audit, contacts |
| Sources (advanced) | Gmail identities† | list of (Hermes home folder, address); folder must exist | — | audit |
| Sources (advanced) | Calendar identities† | list of folders, each required or best-effort | — | audit |
| Sources (advanced) | Calendar Python† | existing executable | — | audit |
| Sources (advanced) | Read local Godwit mail† | on/off | on | audit |
| Sources (advanced) | Other Macs to read Beeper and mail from | list of ssh host names | none | audit |

The minimum on the lookup pause protects your accounts from looking automated. Discovery has a range so you can't set
a pace the networks would flag.

## How it works
- **File:** `<data>/Settings/settings.json`, owner-only (0600), written atomically, with `schema_version`. A missing
  file means code defaults; a run that needs a value with no default (for example "Send to" when sending is on) stops
  with a message naming the setting.
- **One owner:** `scripts/settings.py` defines every field once (name, type, default, range, help, group) and provides
  `load(data)`, `validate(raw) -> (values, errors)`, `save(data, values, now)`, `versions(data)` and `undo(data)`.
  Nothing else parses the file.
- **Runs:** each command declares which of its options map to which setting. After parsing, an option left unset
  takes the setting's value. An invalid file stops the run before it does anything, naming the bad field. There is
  no fallback to defaults.
- **Matching** reads the setting at each request, not once at startup. Your names, used for the Not-yet-connected
  list, change without a restart.
- **History:** each save also writes `Settings/history/<UTC time>.json` with the previous values. The last 50 are
  kept. **Undo last change** restores the newest one, and is itself saved like any other change.
- **The tab:** Matching → **Settings**. One form, grouped as above. Each field shows its help text and default.
  **Review changes** shows a before/after list of only what changed, with **Save** and **Back**. Invalid values come
  back on the form with the reason next to the field and nothing saved. A **Recent changes** list shows when each change
  was made and what it changed.
- **Command line:** `last-watch settings` prints the values in effect and checks them. `last-watch settings --check`
  exits non-zero if the file is invalid. This is the runbook route when the UI is down.

## The switch (deployment)
1. Write the settings file from the wrapper scripts' current values. Every † field is filled.
2. `last-watch settings --check`, then dry-run every job: refresh, audit, contacts, discover. Each should produce the
   same plan as before, apart from the moved flags.
3. Slim the wrapper scripts to the data folder and `--dry-run` only, keeping a backup of each.
4. Restart Matching. The next real runs (8:00 refresh, Sunday audit and discovery) are the live check.

## Left to the builder
Exact field keys, page layout and CSS within Matching's existing style, and how each command declares its mapping, as
long as each mapping is declared in that command's own parser setup.
