# Last Watch

Last Watch is a private daily digest of life updates from the people you actually talk to.

It looks at who you exchange messages, email and meetings with, finds those people's accounts on
social networks, reads their recent posts in a browser you are already signed in to, and keeps the
ones that matter: a new job, a move, a new baby, a project launch. The result is one private web
page, grouped by person, plus an optional morning email. It gives you a reason to check in with
someone, and a link to the channel you already use with them.

It never posts, follows, likes or messages anyone. It runs on your own machine, and the only data
that leaves it is listed under [Privacy](#privacy).

## How it works

```
messages (Beeper) ─┐                                   ┌─ Facebook, Instagram, LinkedIn, X,
email (Gmail API) ─┼─> who you talk to ──> matched ───>┤  THE REAL (signed-in browser)
calendar (Google) ─┘   (ranked)            accounts    └─ Bluesky, Mastodon, YouTube (public)
                                                                │
                                         Matching page <────────┤ posts
                                       (confirm / reject)       v
                                                        dashboard + daily email
```

1. **Who you talk to.** A weekly audit reads message metadata from Beeper, email headers from Gmail,
   and calendar attendees from Google Calendar, and ranks people by two-way contact over a rolling
   window (260 weeks by default). Each person keeps a `first_contact` date. Only identifiers, names,
   timestamps and directions are stored, never message bodies.
2. **Their accounts.** Your connection lists (LinkedIn connections, X, Instagram and TikTok following,
   Bluesky follows, Facebook friends) are read and matched to those people. A link is automatic when the full name, or
   a known nickname, matches exactly one connection on that network; those posts are labeled
   **Matched by name only** until you confirm them on the **Matching** page. People you talk to are also
   searched for weekly, those not connected anywhere first (see **Not yet connected** below). The LinkedIn, X,
   Instagram and TikTok lists are long, so each is re-read weekly (**Re-read connection lists every** in Settings).
3. **Their posts.** A daily refresh samples the Facebook Friends feed, the Instagram Following feed,
   watched people's profiles on LinkedIn, X, Instagram, TikTok and Facebook, the THE REAL members' hub,
   and public Bluesky, Mastodon and YouTube feeds.
4. **What matters.** Each post is labeled by local rules (work, family, moves, personal news,
   projects). Optionally an outside model labels new posts too (see Privacy). Routine posts are
   folded away: each person shows three posts per network, with the rest behind **Show more**.
5. **Delivery.** One private dashboard, grouped by person, newest first, with a source-coverage list
   that says which feeds were fresh, thin, stale or failed. An optional email is sent as the last step
   of the refresh.
   **Dismiss** on any post hides it on every device and keeps it out of highlights and the email from
   the next run on. The **Dismissed** filter finds it again, with **Restore**. Dismissals are kept for
   `pilot --dismiss-days` (default 30), then forgotten. They are saved by the Matching listener
   (`/matching/dismiss`, same origin as the dashboard), so Dismiss is unavailable when Matching is down.
   **Dismiss all** in a person's header dismisses all their posts on the page at once (only the network
   filtered to, if any), with one Undo. **Snooze** in the same header hides a person for 1 week, 2 weeks
   or 1 month on every device and keeps them out of highlights and the email; when it ends, everything
   they posted comes back. The **Snoozed** filter finds snoozed people, with **Unsnooze**
   (`/matching/snooze`).
   Reached out, Snooze 24 hours and Not relevant on a single post are kept in the browser only.
   **Refresh now**, beside "Latest run", starts a refresh on demand and reloads the page when it ends
   cleanly; otherwise it names what failed, was skipped or could not be read, and says whether the page is new. Only one
   refresh runs at a time, so while any is running (the daily one included) the page says so instead.
   The button appears only when the Matching listener is started with `--refresh-command`, the
   command it runs, for example a posts-only refresh with no email:
   `--refresh-command "python3 scripts/refresh.py --data <data-dir> --launch-browser --skip-connections --no-send-email"`.
   The command comes only from that flag, never from the page or Settings. Its output goes to
   `Pilot/refresh-now.log`; it runs in its own session, so restarting Matching does not stop it.

## What you need

| | Needed for | Notes |
|---|---|---|
| **Python 3.10+** | everything | Standard library only; no `pip install`. Windows also needs the `tzdata` package. |
| **Node.js 22+** | browser collectors and tests | Uses Node's built-in WebSocket. |
| **Google Chrome** (or Chromium / Brave) | signed-in networks | A dedicated profile Last Watch starts with a local debug port (127.0.0.1:9333). Sign in to each network once in that window. |
| **Beeper** | messages | Beeper Desktop with its local API enabled (Settings → Developers), or the [Beeper CLI](https://github.com/beeper/cli). Last Watch reads its local index; it never sends. |
| Gmail API access | email contacts | A Google identity with Gmail read access (headers only). A local Godwit mail database works as a partial alternative. |
| Google Calendar access | meeting contacts | Uses the Hermes Google Workspace API wrapper (`LAST_WATCH_GOOGLE_API`) and a Python with Google client libraries. |
| `OPENCODE_GO_API_KEY` | optional model labels | Without it, posts are labeled by rules only. |
| AgentMail CLI | optional daily email | Sent through the Hermes AgentMail helper in `~/.hermes/scripts`. |
| A scheduler | daily and weekly runs | Hermes cron on the reference machine; any scheduler works. Use one writer per data directory. |
| A private web server | viewing from other devices | Optional. The reference setup serves `index.html` through Caddy behind `tailscale serve`, restricted to the owner's Tailscale login. |

Run `./last-watch doctor` to check Python, Node, the browser, Beeper, the debug browser and the
model key. It says exactly what is missing and never prints secrets.

## Try it without your own data

```
python3 scripts/last_watch.py run --config examples/config.demo.json --state ./demo-state --as-of 2026-12-13T00:00:00Z
```

Open `demo-state/index.html`. The demo uses synthetic people and posts only.

## Set it up for real

Keep your data directory private (`~/Library/Application Support/Last Watch` by default on macOS;
mode `0700`) and outside this repository.

1. **Check dependencies:** `./last-watch doctor`.
2. **Sign in:** start the dedicated browser with its own profile and a loopback debug port, then sign
   in to Facebook, Instagram, LinkedIn, X, TikTok, YouTube and any other network you want there. Your normal browser
   is never touched. (The daily refresh starts it the same way when given `--launch-browser`.)

   ```
   "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" --user-data-dir="<data-dir>/Browser" \
     --remote-debugging-address=127.0.0.1 --remote-debugging-port=9333 --disable-sync --no-first-run
   ```
3. **Build the people list** from messages, mail and calendar (weekly):

   ```
   python3 scripts/relationship_refresh.py --data <data-dir> --own you@example.com --self-name "Your Name" \
     --beeper-index <BeeperTexts/index.db> --no-godwit --gmail <identity-home> you@example.com \
     --calendar <identity-home> --calendar-python <python-with-google-libs> [--window-weeks 260] [--dry-run]
   ```

   `--window-weeks` (default 260) is the rolling interaction window: only contact inside it counts.
   `--self-name` (repeatable) keeps you off your own list.
   `--dry-run` prints how many people would be kept, dropped or added and writes nothing. A real run
   backs up first, refuses a result more than 10% smaller than the last one, and keeps your decisions
   and name corrections. `scripts/contacts_refresh.py` is a lighter weekly rebuild of the Beeper name list.
4. **Choose who to watch:** open the private review page (`Review/onboarding-review.html`) and mark
   people **Watch**, **Maybe later** or **Skip**.
5. **Refresh daily:**

   ```
   ./last-watch refresh --self-name "Your Name" --bluesky-actor <your-did> --judge-new \
     [--youtube --youtube-channel '@handle=Person Name'] \
     [--send-email --email-to you@example.com --dashboard-url https://<your-dashboard>/]
   ```

   `--youtube-channel` (repeatable) watches a person's YouTube channel, given as `@handle` or a `UC…`
   channel ID; channels you confirm in Matching are read too. `--send-email` needs both
   `--email-to` and `--dashboard-url`; the refresh refuses to start without them.

   The refresh runs one fixed sequence, and a person could do each step by hand: read connection lists
   → read Bluesky follows → match to contacts → sample watched profiles → collect feeds and build the
   dashboard → send the email. A step that can't run (browser closed, signed out, a collector failed)
   is reported, never silently skipped. The connection step reads LinkedIn, X, Instagram and TikTok
   lists. An empty list is accepted only when the profile itself shows 0, and a list that comes back
   short is not stored. A failed read leans on the stored list for up to 7 days before counting as a
   failure. Exit status is 0 only when every planned step succeeded. `--dry-run` prints the plan.
6. **Find accounts for people you aren't connected with** (weekly, after the daily refresh):

   ```
   ./last-watch discover --self-name "Your Name" [--launch-browser] [--cap 50] [--window-weeks 260] [--platform x] [--dry-run]
   ```

   Per network it looks up everyone in the window who isn't on Skip, isn't you, and has no confirmed
   account on that network. People not connected anywhere go first, then the newest first contact
   first; at most 50 per network per week, and nobody is rechecked within 28 days. For each person it
   tries bio links, then the same username, then (on Bluesky, Mastodon, X, Instagram and
   YouTube only; TikTok is never name-searched) a name search; LinkedIn and Facebook are never searched or visited. Browser lookups
   run one at a time, at least 20 seconds apart plus jitter. A login wall, captcha or rate limit stops
   that network for the run; the others finish, the exit status is 1 and the reason is in
   `Pilot/discover-report.json`. It refuses to start while a refresh is running and holds the data
   lock only around its writes. `--launch-browser` reuses the dedicated browser when available, otherwise starts it;
   if startup fails the run exits 1 before collection and leaves the previous report unchanged.
   `--dry-run` prints queue sizes and makes no network calls or browser launches.
7. **Review matches:** run `python3 scripts/matching_view.py --data <data-dir> --owner <login> --origin <url> --self-name "Your Name"`
   and open it (`--self-name` keeps you out of Not yet connected). Confirm or reject name-only matches, and fix misspelled names; every rebuild keeps your
   decisions. The **Suggested accounts** tab lists what `discover` found, with **Confirm and watch**
   and **Not them**. Confirming a suggestion links the account and adds that person to Watch, so
   their posts are read from then on; it refuses if two people in the review share that name.
   Confirming a name-only match never turns on watching by itself. Confirmed accounts are read
   directly (TikTok profiles, confirmed YouTube channels, Instagram profiles); a channel that can't
   be read is reported without losing the others.

## Settings

Every tunable value lives in one owner-only file, `<data>/Settings/settings.json`. That covers your names and
addresses, the contact and post windows, the dismiss period, the email recipient and dashboard link, which networks
are read, watched YouTube channels, discovery pacing and the data sources. Edit it in **Matching → Settings**:
**Review changes** shows a before/after of what changed, and only **Save** writes it. Every value is checked first, so
a bad value is refused with the reason next to the field. The last 50 changes are kept, and **Undo last change**
restores the previous values. Changes apply from the next run of each job; saving starts nothing. The schedule is not
a setting: it stays with whatever runs the jobs (for example Hermes cron).

`./last-watch settings` prints the values in effect, and `./last-watch settings --check` exits 1 if the file is invalid
(the runbook route when the page is down). Precedence: a command-line flag wins for that one run, then the file,
then the built-in default. An invalid file stops every run before it does anything, naming the setting; nothing falls
back to defaults quietly.

## Not yet connected

A person counts as **connected** when a linked account of theirs appears in a connection list Last
Watch reads: LinkedIn connections, X, Instagram or TikTok following, Bluesky follows, or Facebook
friends. YouTube and Mastodon don't count, and neither does an account you confirmed but don't
follow. Everyone else you talk to is **not yet connected**.

The dashboard lists those whose first contact was within `--new-days` (default 30, and the daily
refresh passes 30) in a **Not yet
connected** section, the Matching page has a **Not yet connected** tab with the full list, and the
daily email carries one line naming the newly flagged people. `pilot` needs `--review` and `--decisions` to flag
them; the daily refresh passes both.

## People you message but don't watch

The dashboard also lists people you have written back and forth with lately who are linked to a network but not
watched, five at a time, most recently contacted first. Each has their one or two latest posts and **Watch**, **Not now**
and **Never** buttons; nothing is watched until you press Watch. Not now asks
again after 45 days (**Ask again after Not now** in Settings); Never does not ask again. The posts come from the feeds and from a small look at up
to 10 of these people's profiles per run, each profile at most once a week.

## Highlights

Jev scores each eligible post once. While Jev is unavailable, Apple Intelligence scores instead, and Jev redoes up to 40
of those scores per run once it answers again. The foot of the dashboard says how many posts each one scored. Among
similar news, people you have messaged for more months and more recently rank higher.

## Privacy

- **Stays local:** the people list, contact identifiers, connection lists, collected posts, decisions
  and the dashboard. Message bodies are never written to disk.
- **Leaves the machine only if you ask:**
  - With `--judge-new`, the text of each new eligible post (no names or contact details, at most 4,000
    characters, until Jev has scored it) goes to the Jev labeling model at opencode.ai. THE REAL and YouTube posts
    are never sent.
  - With `--send-email`, the digest is emailed through AgentMail.
  - `discover` sends names and known usernames to the networks it looks them up on (Bluesky,
    Mastodon, X, Instagram, YouTube by name; TikTok only by username or bio link), including profile lookups for accounts found in bios.
    Mastodon lookups go to mastodon.social and work without signing in. Phone numbers and email
    addresses are never sent.
- **Read-only everywhere:** the collectors scroll and read like a person would. They never click
  follow, connect, like or message, and the dashboard's reach-out links only open your own mail or
  Beeper chat.
- **Identity:** a model never decides who someone is. Name-only matches are labeled as such until you
  confirm them.

## Commands

| Command | What it does |
|---|---|
| `./last-watch doctor` | Check dependencies |
| `./last-watch refresh` | The daily run (see step 5) |
| `./last-watch watchlist` | Sample watched people's profiles on each network |
| `./last-watch pilot` | Collect feeds and build the dashboard |
| `./last-watch settings` | Print the settings in effect; `--check` validates the file |
| `./last-watch graph` | Store connection lists and match them to contacts |
| `./last-watch bluesky` | Read who you follow on Bluesky (public API) |
| `./last-watch digest` | Build the digest of important posts, with a suggested opener |
| `./last-watch judge` | Label posts with the Jev model (cached; rules fallback) |
| `./last-watch discover` | Weekly, read-only: suggest accounts for people you aren't connected with |
| `./last-watch review` | Build the private onboarding review page |
| `./last-watch run` | Config-driven run for the demo and simple setups |

`SKILL.md` is the entry point when an agent (Hermes, OpenClaw) runs Last Watch as a skill.

## Details worth knowing

- **Coverage is a sample, not a census.** Feeds are bounded scrolls and profiles show their latest
  posts. A source that reads less than half its usual number of posts is marked **thin sample**.
  Older highlights stay on the dashboard for 120 days.
- **Read checks.** A profile read that looks wrong (a long line repeated twice in a row, or nothing read
  from a profile that had posts last time) is listed under **Read checks** on the dashboard and in the
  email until that profile is read again. Nothing is changed or dropped because of it.
- **Post context.** Reshares, quotes, tagged people, photos and LinkedIn article previews are kept beside
  the post text and shown under it. An article preview shows its title and a link to the article, labelled
  with the site it goes to. In-page extractors live in `scripts/*_post.js` and are tested against synthetic pages.
- **Looks and text size.** The dashboard and Matching (with Settings) share two looks, **Classic** and
  **Newspaper**, picked from the links at the top of either page and remembered in a cookie (`lw-edition`) so
  every page wears the same one. On touch screens an **A− A+** pair steps the text through four sizes (`lw-text`),
  and post text is set a little heavier. Matching runs no script; it reads the cookies when it builds the page.
- **Times.** Dashboard dates use Pacific time by default (`--display-timezone` to change); stored
  times are UTC.
- **Config-driven mode.** `last_watch.py run --config` reads Beeper (Desktop API or CLI), an mbox mail
  export, Bluesky by author DID, or a JSON export from another collector. Start from
  `examples/config.template.json`; keep tokens in your secret store, not in the config.
- **Account lookups.** `scripts/discover_api.py` searches Bluesky and Mastodon by name and loads a
  profile by account over public APIs. Mastodon's `api/v2/search` answered an unauthenticated request
  (HTTP 200, 2026-12-16), so Mastodon name search stays on the API. `scripts/discover_browser.mjs`
  reads TikTok, X, Instagram and YouTube in the Last Watch browser (one lookup per run, read-only).
  TikTok's name search returned its own "Something went wrong" page in that browser on every attempt, so
  `discover` never name-searches TikTok; profile lookup on all four networks works.

## Development

```
cd tests && python3 -m unittest -q        # Python suite
node tests/test_x_post.mjs                # each tests/*.mjs file runs on its own (headless Chrome)
```

Every behavior change comes with a test. Browser extractors are tested against synthetic fixtures in
`tests/fixtures/` that use made-up names only.

Nothing personal lives in this repository: your name, addresses, channels and dashboard link are
passed as flags by whatever schedules the runs (for example a small wrapper script kept outside the repo).

## License

MIT. See [LICENSE](LICENSE).
