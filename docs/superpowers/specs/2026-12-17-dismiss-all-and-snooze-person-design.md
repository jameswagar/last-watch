# Dismiss all and Snooze a person

## Why

Dismiss works on one post. When someone has a run of posts the owner has already seen, clearing them one by one
is tedious. Sometimes the owner wants a person out of the feed for a while without losing anything they post.

## What the owner sees

Each person's section header gets two controls next to the network folds.

**Dismiss all** dismisses every post of theirs on the page that is not already dismissed and matches the network
filter. It includes posts folded away or behind "Show more". It is the same dismissal as the per-post button: it holds on
every device and expires on the same schedule. The notice reads "Dismissed 4 of Ada Example's posts. Undo". Undo
restores exactly those posts. Nothing changes for posts that arrive later.

**Snooze** opens three choices: 1 week, 2 weeks, 1 month. While a person is snoozed, every post of theirs is
hidden from the dashboard. They are also kept out of highlights, catch-up and the email. When the snooze ends,
everything comes back, including what they posted during it. The notice reads "Snoozed Ada Example until Jan 3. Undo".
A "Snoozed (n)" checkbox next to "Dismissed" shows only snoozed people. Each one carries "Snoozed until Jan 3" and an
Unsnooze button.

Expiry is checked by the page clock as well as the daily run, so a snooze that ends mid-day lifts on the next page
load. Highlights from that person return at the next refresh.

## Rules

- A snooze is keyed by the person id the dashboard already groups by (the normalized contact name), never by post.
- Snoozing again replaces the end date. Unsnooze deletes the record.
- Snooze lengths are exactly 7, 14 or 30 days, counted from the moment of the press on the listener's clock.
- An ended snooze is deleted at the next run.
- Writes take the refresh lock, like Dismiss: during a refresh the page says "A refresh is running. Try again in a few minutes."

## Approaches

1. **Stored by Matching in the history database, like Dismiss (chosen).** It holds on every device, and the daily run
   honours it for highlights and the email.
2. **Saved in the browser, like the per-post "Snooze 24 hours".** This is less work, but it holds in one browser only,
   and the email would still carry the person. Rejected because it defeats the purpose.

For Dismiss all, the endpoint accepts a list of posts in one request and saves them in one transaction. This avoids
looping over single-post requests, because a failure halfway would leave half the posts dismissed.

## Interfaces

- `dismissals.dismiss_many(db, posts, now)` and `restore_many(db, posts)`: `posts` is a list of (platform, url, name).
  All are saved or none.
- `POST /matching/dismiss` additionally accepts `posts`, a JSON list of `[platform, url, name]` (at most 200, body
  at most 64 KiB). This replaces the single `platform`/`url`/`name` fields, which keep working.
- New `snoozes.py`: `snooze(db, person, name, days, now) -> until`, `unsnooze(db, person)`, `active(db, now) -> {person: until}`,
  `prune(db, now)`.
- `GET /matching/snooze` answers `{token, snoozed: [[person, until], ...]}`, counting active snoozes only.
  `POST /matching/snooze` takes `token`, `action` (snooze|unsnooze), `person`, `name` and `days`. It answers
  `{ok, until}`. Owner, origin and token rules are the same as for Dismiss.
- The dashboard section carries `data-person` and `data-person-name`. When the run saw an active snooze it also
  carries `data-snoozed-until`.

## Left to the builder

The control layout inside the header, the date format in notices (short month and day in the viewer's locale), and test structure.
