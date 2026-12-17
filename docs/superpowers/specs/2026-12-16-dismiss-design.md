# Dismiss posts

## Why
You read the dashboard on more than one device. The existing post buttons (Reached out, Snooze, Not relevant) are kept
in one browser only and never reach the morning email, so posts you are done with come back. Dismiss hides a post
everywhere and keeps it findable for a while in case you want to go back to it.

## Approaches
- **Browser only** (a fourth localStorage button). Smallest, but other devices and the email still show the post. Not chosen.
- **Saved on the host** (chosen). The Matching listener stores the dismissal; the daily run and the dashboard honour it.

## Behaviour
- Every post card on the dashboard gets **Dismiss**. Clicking it hides the card at once, and a notice offers **Undo**.
- The dismissal is stored in `Pilot/history.sqlite3`, table `dismissed (platform, url, name, at)`, keyed by the post
  (platform + URL). It hides that post only, never the person.
- From the next run on, a dismissed post is left out of highlights, catch-up and the email. The dashboard still carries
  it as a hidden card, so the page can show it again.
- A **Dismissed (N)** checkbox shows only dismissed posts, each with **Restore**. Restore removes the row; the post is
  back on the page at once and in highlights and the email from the next run.
- Dismissals are kept for `--dismiss-days` (default 30) and then removed for good by the daily run.
- Posts dismissed since the last run are hidden on page load: the page asks the listener for the current list.
- If the listener can't be reached, Dismiss and Restore are disabled and the page says so. Nothing fails quietly.
- A refresh in progress holds the lock. Dismissing during it is refused with a message to retry.

## Interface
- Listener, same origin as the dashboard (`/matching/dismiss`), Tailscale owner only:
  - `GET` returns `{"token": "...", "dismissed": [[platform, url], ...]}`.
  - `POST` form (`token`, `action` = `dismiss` | `restore`, `platform`, `url`, `name`) requires the dashboard's Origin
    and returns `{"ok": true}` or an error status with a short reason.
- Dashboard CSP adds `connect-src 'self'` and nothing else.
- `scripts/dismissals.py` owns the table: `dismiss`, `restore`, `listed`, `prune`.

## Not included
Bulk dismiss, dismissing a person, and syncing the existing browser-only buttons. These could come later.
