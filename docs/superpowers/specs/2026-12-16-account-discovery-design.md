# Account discovery and "not yet connected" flags

Date: 2026-12-16 · Status: draft, awaiting approval

## Intent

The people you actually interact with (email, messages, calendar) are the point of Last Watch. When someone
new enters that circle, you want to seek them out on social, and you want Last Watch to keep watching them.
Today Last Watch only learns an account when the exact same name appears among your connections on a network
(few links rest on stronger evidence), and nothing tells you that a new contact is someone you are
not yet connected with anywhere.

This feature:

1. keeps a rolling, configurable interaction window (default 260 weeks) fed by mail, messages and calendar;
2. flags people in that window you are **not yet connected with** on any network, newest contacts first;
3. **suggests** likely accounts for them on every network Last Watch reads, so you can follow/connect yourself;
4. on Confirm, links the account and adds the person to Watch, so Last Watch reads them from then on.

## Goals

- Interaction data (Beeper messages, three Gmail accounts, calendars) stays current; the window is
  `--window-weeks` (default 260), replacing today's `--years 5`.
- A person who first appears in the window is flagged within a week if you have no connection with them on any
  network Last Watch reads connection lists for.
- Suggestions on Facebook, Instagram, LinkedIn, X, Bluesky, Mastodon, YouTube and TikTok, each labeled with how
  it was found; Confirm/Reject in Matching; Confirm also adds the person to Watch.
- Deterministic, restartable weekly run with a per-network report.

## Non-goals

- Following, friending, messaging or liking anything. You connect yourself; Last Watch only points the way.
- Automatic confirmation.
- Name searches on LinkedIn or Facebook (approach C).
- Phone-app contact sync; THE REAL (a members' community whose people are already known).

## Anti-goals

- A LinkedIn, Facebook, TikTok, X or Instagram account gets restricted for automated activity.
- Strangers with the same name land on the dashboard.
- A flag list so long or noisy it gets ignored.

## Approaches considered

- **A. Clues only** (usernames and bio links from already-confirmed accounts). Lowest risk; finds almost nothing
  today because almost no accounts are confirmed.
- **B. Clues, then name search everywhere.** Finds the most; heavy searching on LinkedIn/Facebook risks
  restrictions.
- **C. Clues, then name search only where safe.** Chosen. Bluesky and Mastodon via public search APIs;
  TikTok, X, Instagram, YouTube via slow searches in the signed-in browser; LinkedIn and Facebook only via clues
  and the connection/friend lists Last Watch already reads.

Confirm behaviour: the chosen option is **Confirm also adds the person to Watch** (over keeping Watch separate), because
confirming is meant to mean "capture this person".

## Interaction window

`relationship_refresh.py` takes `--window-weeks N` (default 260); `--years` is removed. The ranking output gains
`first_contact` (date of the earliest direct interaction in the window) per person, alongside the existing
`last_contact`. The weekly audit already reads Beeper, the three Gmail accounts (header-only, cached) and the
calendars; its output is what both features below read.

## Connected or not

A person is **connected** when any of their linked accounts (tier `id`, `name_1to1` or `name_alias`) appears in a
connection list Last Watch reads: LinkedIn connections, X following, Bluesky follows, Facebook friends — plus two
new lists added by this work: **Instagram following** and **TikTok following**, read by the existing
connections step (`connections_collector.mjs`) the same way as X. YouTube subscriptions and Mastodon follows are
not read; those networks don't count toward "connected".

**Not yet connected** = in the window, not muted/Skip, and connected on no network. Shown:

- Dashboard: a "Not yet connected" section listing people whose `first_contact` is within the last 30 days
  (`--new-days`, default 30), each with any suggested accounts as links. Older not-yet-connected people are in
  Matching only.
- Matching: a "Not yet connected" tab with everyone in the window, newest `first_contact` first.
- Daily email: one line when people were newly flagged since the last email ("2 new contacts you're not
  connected with yet: Jane Doe, Sam Lee"), linking to the dashboard section.

The flag clears on the next run after you follow/connect and the connection list picks it up.

## Who is looked up for accounts

Everyone in the window who lacks a confirmed account on a network, excluding Skip/muted.
Order: not-yet-connected first, then newest `first_contact`, then ranking. At most 50 people per network per week;
the rest roll to the following week (so the backlog drains over a few months while new contacts are always first).
A person is skipped on a network when they already have a confirmed account there or every candidate found there
was rejected before.

## How accounts are found (per person, per network, in order; stop at the first hit)

1. **Bio link.** A confirmed account of the same person whose bio/website links to a profile on another network.
   Evidence: "linked from their Instagram bio".
2. **Same username.** A username from one of their confirmed accounts exists on the target network and that
   profile's display name normalizes (`graph_store.norm` plus the alias table) to the person's name. Evidence:
   "same username as their X".
3. **Name search** (Bluesky, Mastodon, TikTok, X, Instagram, YouTube). Suggest only when exactly one result's
   display name normalizes to the person's name; two or more is counted as ambiguous. Evidence: "name search only".

Also, an existing `name_1to1`/`name_alias` link (same name among your connections) is shown as a suggestion so it
can be confirmed into Watch.

| Network   | Bio/username lookups | Name search |
|-----------|----------------------|-------------|
| Bluesky   | public API (`getProfile`) | public API (`searchActors`) |
| Mastodon  | public account lookup on mastodon.social | instance account search |
| TikTok, X, Instagram, YouTube | signed-in browser profile page | signed-in browser search page |
| LinkedIn, Facebook | bio links only; no visits | none |

## Pacing and failure

- Browser lookups one at a time, at least 20 s apart with jitter; weekly cap 50 per network.
- A login wall, captcha, "unusual activity" page or HTTP 429 stops that network for the run and is reported with
  the reason; other networks continue; no retries within the run; exit non-zero if any network failed.
- Report per network: considered, lookups, suggestions, ambiguous, failed.

## Storage

New table in `graph.db`:

```
suggestion(platform, account, contact_norm, handle, display_name, bio, method, evidence, found_at,
           PRIMARY KEY (platform, account, contact_norm))
```

`bio` truncated to 280 characters. Decisions reuse `identity_override`. On Confirm: the override is written, the
account is added to `connection` with relation `discovered` (so `crossref` keeps the confirmed link; today it only
keeps confirmed accounts present in `connection`), and the person's review ID is set to `watch` in
`Pilot/watch-decisions.json`. A rejected suggestion is never re-proposed for that person. A `discovered`
connection does **not** count as "connected" (it means the account is known, not that you follow it).

## What you see in Matching

```
Not yet connected (7)                     Suggested accounts (12)
Jane Doe · first contact Dec 9 · email
   TikTok @janedoe · "Jane Doe" · "Potter in Seattle…" · same username as their Instagram   [Confirm] [Reject]
   Bluesky — nothing found
Sam Lee · first contact Nov 30 · messages
   X @samlee · "Sam Lee" · name search only                                                 [Confirm] [Reject]
```

Handles link to the profile so you can open it and follow.

## How confirmed accounts get read

- Bluesky and Mastodon: pilot already reads each linked account.
- X, LinkedIn, Instagram, Facebook: the watchlist step's profile visits (person is now on Watch); Instagram is
  added to the link query, which today covers facebook/bluesky/linkedin/x.
- TikTok: new profile reader in `browser_collector.mjs` (recent posts: date, caption, URL); TikTok added to the
  watchlist networks, pilot display sources and coverage. Not sent to Jev.
- YouTube: `public_sources.youtube()` generalized from one hardcoded channel to confirmed channels.

## Schedule (one skill)

Everything lives in the Last Watch project and is one Hermes skill, `last-watch`: new code is `last-watch
discover`, documented in `SKILL.md` and the README runbook. On the host Mac, a new weekly Hermes job "Last Watch weekly
discovery" runs a new adapter `~/.hermes/scripts/last_watch_discover.py` on Sunday 07:00, after the existing
weekly relationship audit (06:00) and contact rebuild (06:30) and while the dedicated browser is up. The Instagram
and TikTok following lists are read by the daily refresh's connections step. The not-yet-connected flags are
computed by pilot on every daily run from the latest audit and connection lists.

## Privacy

Name searches send the person's name to that network. No phone numbers or email addresses are sent anywhere.
README updated.

## Testing

- `--window-weeks` window math and `first_contact` in ranking output.
- Connected/not-connected: each list counts; `discovered` doesn't; muted/Skip excluded; new-days cut-off.
- Matching functions: bio-link parsing per network, username reuse, exact-one-result rule.
- Extractor tests on saved page fixtures (search pages, profiles, Instagram/TikTok following, TikTok posts).
- Storage: Confirm keeps the link through `crossref` and sets Watch; Reject suppresses re-suggestion; caps and
  roll-over order.
- Failure: a challenge page stops only that network; non-zero exit.
- Matching/dashboard/email rendering; CSRF on Confirm/Reject.

## Left to the builder

Search URLs and DOM selectors per network, jitter range, report format, module boundaries (one `discover.py`
orchestrator plus per-network `lookup(person, clues) -> [candidate]` functions).
