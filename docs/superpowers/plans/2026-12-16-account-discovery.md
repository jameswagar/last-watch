# Account Discovery and "Not Yet Connected" Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Flag people you interact with (mail, messages, calendar, rolling 260 weeks) whom you are not connected with on any network, suggest their accounts on every network, and on Confirm link the account and add the person to Watch so Last Watch reads them.

**Architecture:** The weekly relationship audit gains a weeks-based window and `first_contact`. A pure `connected.py` decides who is not connected from `graph.db` connection lists. `discovery.py` holds the matching rules and the `suggestion` store; `discover.py` orchestrates per-network lookups (public APIs for Bluesky/Mastodon, a CDP browser script for TikTok/X/Instagram/YouTube) under caps and pacing. Matching shows suggestions and the not-connected list; pilot and the daily email show new flags. A weekly Hermes job runs `last-watch discover`.

**Tech Stack:** Python 3 stdlib (sqlite3, urllib, unittest), Node .mjs over CDP on port 9333, headless Chrome fixtures (`tests/chrome_fixture.mjs`).

**Spec:** `docs/superpowers/specs/2026-12-16-account-discovery-design.md`

## Global Constraints

- Window default `--window-weeks 260`; `--years` removed. New-contact cut-off `--new-days 30`.
- Weekly cap 50 people per network; browser lookups one at a time, ≥ 20 s apart plus 0–10 s jitter.
- Name search only on Bluesky, Mastodon, TikTok, X, Instagram, YouTube. LinkedIn/Facebook: bio links only, never visited or searched.
- Name-search suggestion only when exactly one result's display name normalizes (via `graph_store.norm` and `graph_store.alias_key`) to the person's name.
- Read-only: no follow, connect, message, like. No phone numbers or email addresses sent anywhere.
- `suggestion.bio` ≤ 280 characters. A `discovered` connection never counts as connected.
- TikTok never in `JEV_SOURCES`. THE REAL excluded from discovery.
- Stdlib only; no new dependencies.
- Not a git repo at the time and commits need the owner's approval: "Commit" steps are replaced by "Checkpoint: full suite green" (`cd tests && python3 -m unittest -q` plus the touched `.mjs` tests).
- Tests run from `tests/`: `cd tests && python3 -m unittest test_<name> -v`; Node: `node tests/test_<name>.mjs`.
- Any change to `~/.hermes` or the live listener happens only in Task 10 (approved by the owner on 2026-12-16).

## Review Focus

1. **Two review people with the same normalized name** (`identity_uncertain`): Confirm must not put the wrong person on Watch. Expected: discovery skips uncertain names; Confirm refuses to set Watch when the norm maps to more than one ranked review id and says so. Test in Task 4.
2. **Your own accounts** turning up as suggestions (your name searched, your handle reused). Expected: `--self-name` names are never looked up or suggested. Test in Task 6.
3. **Signed out or challenged mid-run** on one network. Expected: that network stops, is reported failed with the reason, the others finish, exit 1, and its untried people stay first in line next week. Test in Task 6.
4. **An account already confirmed for a different contact** found again for someone else. Expected: not suggested. Test in Task 4.
5. **Single-word, emoji or non-Latin display names.** Expected: names with fewer than two normalized tokens are never name-searched; a result whose name normalizes to empty never matches. Test in Task 4.

---

### Task 1: Weeks-based interaction window and `first_contact`

**Files:**
- Modify: `scripts/relationship_refresh.py` (`window`, `parse`, `compute`)
- Modify: `scripts/relationship_rank.py` (`rank`: track `earliest`; calendar rows gain `first_meeting`)
- Modify: `scripts/build_private_review.py` (`build_people`)
- Test: `tests/test_relationship_refresh.py`

**Interfaces:**
- Produces: `window(weeks: float, now=None) -> (start, end)`; ranked rows carry `'first': 'YYYY-MM-DD'`; calendar rows carry `'first_meeting'` (first small meeting, or first meeting if none small); review people carry `first_contact` (direct `first`, else calendar `first_meeting`) next to `last_contact`.

- [ ] **Step 1: Write the failing tests**

```python
def test_window_is_weeks(self):
    self.assertEqual(refresh.window(260, now=1_000_000_000), (1_000_000_000 - 260*7*86400, 1_000_000_000))

def test_people_carry_first_contact(self):
    # two-way events on 2026-01-05 and 2026-03-01 for one peer (reuse this file's dataset builder)
    people = review.build_people(direct, calendar, end)
    self.assertEqual(people[pid]['first_contact'], '2026-01-05')
    self.assertEqual(people[pid]['last_contact'], '2026-03-01')

def test_parse_rejects_years_and_defaults_to_260_weeks(self):
    self.assertEqual(refresh.parse(['--data', 'x', '--own', 'a@b']).window_weeks, 260)
    with self.assertRaises(SystemExit):
        refresh.parse(['--data', 'x', '--own', 'a@b', '--years', '5'])
```

- [ ] **Step 2: Run** `cd tests && python3 -m unittest test_relationship_refresh -v` — Expected: 3 failures (`window_weeks`, `first_contact` missing).
- [ ] **Step 3: Implement.** `window(weeks, now)` uses `weeks*7*86400`; `--window-weeks` type float default 260; `rank` keeps `g['earliest'] = min(...)` beside `latest`; `build_people` copies `first`/`first_meeting` into `first_contact`. Update the summary line in `summary_notes` to say "260-week window".
- [ ] **Step 4: Run** the same command plus `python3 -m unittest test_contacts_refresh -v` — Expected: all pass.
- [ ] **Step 5: Checkpoint:** full suite green.

---

### Task 2: Who is not yet connected (`connected.py`)

**Files:**
- Create: `scripts/connected.py`
- Test: `tests/test_connected.py`

**Interfaces:**
- Consumes: review doc (`people` with `id`, `name`, `first_contact`, `last_contact`, `identity_uncertain`), `watch-decisions.json` dict `{review_id: 'watch'|'later'|'skip'}`, `graph.db`.
- Produces:
  - `connected_norms(graph) -> set[str]`: contact norms with a link (tier in `AUTO_TIERS`) to an account present in `connection` with `relation != 'discovered'`.
  - `not_connected(graph, review, decisions, self_names=frozenset()) -> list[dict]`: `{'id','name','norm','first_contact','last_contact'}` for people with a `first_contact`, not `skip`, not in self names, not connected; sorted by `first_contact` desc, then name.
  - `is_new(person, today: date, new_days=30) -> bool`.

- [ ] **Step 1: Write the failing tests** (in-memory graph via `g.SCHEMA`, as `test_matching_view.py` does)

```python
def test_follow_on_any_network_counts_as_connected(self): ...      # x following link -> not listed
def test_discovered_account_alone_is_not_connected(self): ...      # relation 'discovered' -> still listed
def test_fuzzy_or_ambiguous_link_is_not_connected(self): ...       # tier name_fuzzy -> listed
def test_skip_and_self_are_excluded_newest_first(self):
    self.assertEqual([p['name'] for p in out], ['New Person', 'Older Person'])
def test_is_new_uses_cutoff(self):
    self.assertTrue(connected.is_new({'first_contact': '2026-11-17'}, date(2026, 12, 16), 30))
    self.assertFalse(connected.is_new({'first_contact': '2026-11-15'}, date(2026, 12, 16), 30))
```

- [ ] **Step 2: Run** `cd tests && python3 -m unittest test_connected -v` — Expected: ImportError.
- [ ] **Step 3: Implement** the three functions; one SQL join `link ⋈ connection ⋈ contact`.
- [ ] **Step 4: Run** — Expected: 5 pass.
- [ ] **Step 5: Checkpoint.**

---

### Task 3: Instagram and TikTok following lists

**Files:**
- Modify: `scripts/connections_collector.mjs` (accept `instagram`, `tiktok`; self handle detection; extractors)
- Modify: `scripts/refresh.py` (`CONNECTION_SITES` adds `'instagram': 'following', 'tiktok': 'following'`)
- Create: `tests/fixtures/instagram_following.html`, `tests/fixtures/tiktok_following.html`
- Test: `tests/test_connections_lists.mjs`, `tests/test_refresh.py`

**Interfaces:**
- Produces: the same output shape `{platform, relation, collected_at, expected, rows:[[name, account]]}`; accounts are lowercase usernames without `@`. Move each platform's row extractor into an exported string (`EXTRACT[platform]`) so the fixture test evaluates exactly what the collector runs.

- [ ] **Step 1: Write the failing tests**

```js
// test_connections_lists.mjs, withFixture per platform
assert.deepEqual(await ev(EXTRACT.instagram), [['Jane Doe', 'janedoe'], ['Sam Lee', 'sam.lee']]);
assert.deepEqual(await ev(EXTRACT.tiktok), [['Jane Doe', 'janedoe']]);   // row without display name falls back to handle
```

```python
def test_instagram_and_tiktok_following_are_read_daily(self):
    self.assertIn('connections instagram', self.names(refresh.plan(Args(), True)))
    self.assertIn('connections tiktok', self.names(refresh.plan(Args(), True)))
```

- [ ] **Step 2: Run** `node tests/test_connections_lists.mjs` and `cd tests && python3 -m unittest test_refresh -v` — Expected: fail.
- [ ] **Step 3: Implement.** Instagram: open `https://www.instagram.com/<self>/following/`, self from the profile nav link; scroll the dialog with `makeScroller` (`scrollBy` on the dialog's scrollable element). TikTok: `https://www.tiktok.com/@<self>`, open Following list, scroll. Login detection exits 3 like X. `MIN_KEEP` and the 7-day grace already apply through `refresh.py`.
- [ ] **Step 4: Run** both tests — pass. **Live check:** run each platform once with `--out` to the scratchpad; record row count vs. the profile's "Following" number.
- [ ] **Step 5: Checkpoint.**

---

### Task 4: Matching rules and the suggestion store (`discovery.py`)

**Files:**
- Create: `scripts/discovery.py`
- Modify: `scripts/graph_store.py` (SCHEMA adds `suggestion` and `lookup` tables)
- Test: `tests/test_discovery.py`

**Interfaces:**
- Schema:
  ```sql
  CREATE TABLE IF NOT EXISTS suggestion (platform TEXT NOT NULL, account TEXT NOT NULL, contact_norm TEXT NOT NULL,
    handle TEXT NOT NULL, display_name TEXT NOT NULL, bio TEXT NOT NULL, method TEXT NOT NULL CHECK(method IN
    ('bio_link','same_username','name_search','same_name_connection')), evidence TEXT NOT NULL, found_at TEXT NOT NULL,
    PRIMARY KEY (platform, account, contact_norm));
  CREATE TABLE IF NOT EXISTS lookup (platform TEXT NOT NULL, contact_norm TEXT NOT NULL, looked_at TEXT NOT NULL,
    outcome TEXT NOT NULL, PRIMARY KEY (platform, contact_norm));
  ```
- Produces:
  - `Candidate = namedtuple('Candidate', 'platform account handle display_name bio')`
  - `name_matches(person_name: str, display_name: str) -> bool` (equal norms, or equal `alias_key`)
  - `searchable(name: str) -> bool` (≥ 2 normalized tokens)
  - `pick_search_result(person_name, candidates) -> Candidate | None` (exactly one `name_matches`)
  - `bio_links(text: str) -> list[tuple[platform, account]]` for the 8 networks (URL patterns: `instagram.com/<u>`, `tiktok.com/@<u>`, `x.com|twitter.com/<u>`, `bsky.app/profile/<h>`, `linkedin.com/in/<slug>`, `facebook.com/<u>|profile.php?id=`, `youtube.com/@<h>`, Mastodon `https://<host>/@<u>` → `u@host`)
  - `suggest(db, contact_norm, candidate, method, evidence, now)` — no-op when the pair is rejected in `identity_override`, or the account is confirmed for another norm, or a suggestion already exists; bio truncated to 280.
  - `pending(db) -> list[row]` suggestions without an override, ordered by method strength (`bio_link`, `same_username`, `same_name_connection`, `name_search`) then `found_at`.
  - `confirm(db, decisions_path, contact_norm, platform, account, display) -> str` — writes override `confirm`, inserts `connection(platform,'discovered',account,display_name,norm,now)` if absent, runs `g.crossref(db)`, sets `decisions[review_id]='watch'` (atomic write). Returns the review id. Raises `ValueError('Two people share this name; add them to Watch from the review page.')` when the norm maps to more than one ranked review id (contacts with `source='ranked'` and no `:` in id).
  - `reject(db, contact_norm, platform, account)` — override `reject`.

- [ ] **Step 1: Write the failing tests**

```python
def test_exactly_one_matching_result(self):
    c = lambda n: discovery.Candidate('x', n.lower().replace(' ', ''), '@h', n, '')
    self.assertEqual(discovery.pick_search_result('Jane Doe', [c('Jane Doe'), c('Jane Dough')]).display_name, 'Jane Doe')
    self.assertIsNone(discovery.pick_search_result('Jane Doe', [c('Jane Doe'), c('Jane  DOE')]))
def test_alias_first_name_matches(self):
    self.assertTrue(discovery.name_matches('Michael Chen', 'Mike Chen'))
def test_single_word_and_empty_names_are_not_searchable(self):
    self.assertFalse(discovery.searchable('Cher')); self.assertFalse(discovery.name_matches('Jane Doe', '🌸'))
def test_bio_links_parse_every_network(self):
    self.assertEqual(discovery.bio_links('tiktok.com/@janedoe · https://mastodon.social/@jd'),
                     [('tiktok', 'janedoe'), ('mastodon', 'jd@mastodon.social')])
def test_confirm_keeps_link_through_crossref_and_sets_watch(self): ...
def test_reject_is_never_suggested_again(self): ...
def test_account_confirmed_for_someone_else_is_not_suggested(self): ...
def test_confirm_refuses_watch_when_two_people_share_the_name(self): ...
def test_bio_is_truncated_to_280(self): ...
```

- [ ] **Step 2: Run** `cd tests && python3 -m unittest test_discovery -v` — Expected: ImportError.
- [ ] **Step 3: Implement** in `scripts/discovery.py`; schema in `graph_store.SCHEMA`.
- [ ] **Step 4: Run** test_discovery, test_graph_store, test_matching_view — pass.
- [ ] **Step 5: Checkpoint.**

---

### Task 5: Per-network lookups

**Files:**
- Create: `scripts/discover_api.py` (Bluesky, Mastodon)
- Create: `scripts/discover_browser.mjs` (TikTok, X, Instagram, YouTube over CDP) and `scripts/discover_extract.js` (in-page extractors)
- Create: `tests/fixtures/search_{tiktok,x,instagram,youtube}.html`, `tests/fixtures/profile_{tiktok,x,instagram,youtube}.html`
- Test: `tests/test_discover_api.py`, `tests/test_discover_extract.mjs`

**Interfaces:**
- `discover_api.search(platform, name, fetch=read_json) -> list[Candidate]`; `discover_api.profile(platform, account, fetch=read_json) -> Candidate | None`. Bluesky: `https://public.api.bsky.app/xrpc/app.bsky.actor.searchActors?q=&limit=10` and `getProfile?actor=`. Mastodon: `https://mastodon.social/api/v2/search?type=accounts&q=&limit=10` and `/api/v1/accounts/lookup?acct=`.
- `discover_browser.mjs --port 9333 --platform tiktok|x|instagram|youtube --mode search|profile --query <name|handle>` prints one JSON line: `{"state":"ok","candidates":[{account,handle,display_name,bio}]}`, or `{"state":"blocked","reason":"login_required|challenge|rate_limited"}` with exit 3. It opens its own tab and closes it.
- `discover_extract.js` exports `{search(platform), profile(platform), blocked()}`, evaluated in page.
- Errors raised as `discovery.Blocked(reason)` (define in `discovery.py`) by both Python callers.

- [ ] **Step 1: Write the failing tests**

```python
def test_bluesky_search_maps_actors(self):
    fake = lambda url: {'actors': [{'did': 'did:plc:1', 'handle': 'jane.bsky.social', 'displayName': 'Jane Doe', 'description': 'hi'}]}
    self.assertEqual(api.search('bluesky', 'Jane Doe', fetch=fake)[0].account, 'did:plc:1')
def test_mastodon_401_is_blocked(self): ...      # fetch raises HTTPError 401 -> discovery.Blocked('login_required')
def test_429_is_blocked(self): ...                # -> Blocked('rate_limited')
```

```js
assert.deepEqual(await ev(`(${lib}).search('tiktok')`), [{account:'janedoe', handle:'@janedoe', display_name:'Jane Doe', bio:'Potter'}]);
assert.equal(await ev(`(${lib}).blocked()`), 'challenge');   // fixture with captcha container
```

- [ ] **Step 2: Run** both — fail.
- [ ] **Step 3: Implement.** **Live probe first:** call Mastodon `api/v2/search` unauthenticated once. If it refuses, Mastodon name search moves to `discover_browser.mjs` using the signed-in `mastodon.social` tab (`/search?q=`), and `discover_api` keeps only `profile` for Mastodon. Record the result in the README.
- [ ] **Step 4: Run** tests — pass. **Live check:** one profile lookup per browser network for a known public account; print the candidate.
- [ ] **Step 5: Checkpoint.**

---

### Task 6: Orchestrator `last-watch discover`

**Files:**
- Create: `scripts/discover.py`
- Modify: `last-watch` (COMMANDS adds `'discover': ('discover', 'Suggest accounts for people you talk to; read-only')`)
- Test: `tests/test_discover.py`

**Interfaces:**
- Consumes: Tasks 2, 4, 5.
- Produces:
  - `queue(graph, review, decisions, platform, self_names, cap=50) -> list[person]`: people from `review` with `first_contact` within the window, not skip, not self, not `identity_uncertain`, without a confirmed (`id`-tier) link on `platform`, not already fully rejected there. Order: not connected first, then `first_contact` desc, then oldest `lookup.looked_at` (never looked first), then review order. Truncate to `cap`.
  - `clues(graph, norm) -> {'usernames': set[str], 'bio_links': list}` from confirmed accounts and stored bios.
  - `lookup_person(platform, person, clues, search, profile) -> (Candidate, method, evidence) | None` — order bio link → same username (profile + `name_matches`) → name search (`searchable` and platform in name-search set). LinkedIn/Facebook use bio links only and never call `profile`/`search`.
  - Also emits `same_name_connection` suggestions for existing `name_1to1`/`name_alias` links of queued people (no lookup needed).
  - `run(args, now, sleep=time.sleep, browser=call_browser, api=discover_api) -> dict report` `{platform: {'considered','lookups','suggested','ambiguous','failed': reason|None}}`; writes `lookup` rows per person tried; pacing `sleep(20 + random.uniform(0, 10))` between browser lookups; `Blocked` stops that platform.
  - `main()` args: `--data`, `--port 9333`, `--cap 50`, `--window-weeks 260`, `--self-name` (repeat), `--platform` (repeat; default all), `--dry-run` (print queue sizes only). Takes `Pilot/refresh.lock` like `refresh.py`. Writes `Pilot/discover-report.json`. Exit 1 if any platform failed.

- [ ] **Step 1: Write the failing tests** (fake `search`/`profile`/`sleep`)

```python
def test_not_connected_then_newest_first_and_cap(self): ...
def test_self_and_uncertain_names_are_never_looked_up(self): ...
def test_linkedin_and_facebook_never_search_or_visit(self):  # fake browser records calls -> none for linkedin/facebook
def test_bio_link_beats_username_beats_search(self): ...
def test_blocked_stops_only_that_network_and_exits_1(self):
    self.assertEqual(report['tiktok']['failed'], 'challenge'); self.assertIsNone(report['bluesky']['failed'])
def test_untried_people_come_first_next_week(self): ...
def test_pacing_sleeps_at_least_20s_between_browser_lookups(self): ...
def test_two_matching_results_count_as_ambiguous(self): ...
```

- [ ] **Step 2: Run** `cd tests && python3 -m unittest test_discover -v` — fail.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** — pass. **Live check:** `./last-watch discover --data "$HOME/Library/Application Support/Last Watch" --dry-run` prints per-network queue sizes; then one real pass with `--platform bluesky --cap 5`.
- [ ] **Step 5: Checkpoint.**

---

### Task 7: Matching page: Suggested accounts and Not yet connected

**Files:**
- Modify: `scripts/matching_view.py` (`page`, `handler`, new `suggestions_section`, `not_connected_section`)
- Test: `tests/test_matching_view.py`

**Interfaces:**
- Consumes: `discovery.pending/confirm/reject`, `connected.not_connected`.
- Tabs: `suggested` "Suggested accounts (N)" first and default; `unconnected` "Not yet connected (N)". Card copy per spec: person · network · handle link ↗ · profile name · bio · evidence, buttons **Confirm and watch** / **Not them**.
- POST `action=suggest` with `platform, account, contact, decision in (confirm, reject)`; same token/Origin/lock rules; `max_num_fields` stays 10. Confirm's `ValueError` text shows as 409 like today.
- `handler` derives `review = graph.parent/'Review/relationship-review.json'`, `decisions = graph.parent/'Pilot/watch-decisions.json'`.
- Header copy changes from "Confirming an identity does not turn on watching." to "Confirming a suggested account also adds the person to Watch."

- [ ] **Step 1: Write the failing tests**

```python
def test_suggestion_confirm_over_http_sets_watch(self): ...    # live ThreadingHTTPServer like existing tests; 303 then decisions file has 'watch'
def test_suggestion_without_token_is_refused(self): ...         # 403
def test_not_connected_tab_lists_newest_first_with_suggestions(self): ...
def test_bio_is_escaped(self):
    self.assertNotIn('<script>', view.page(db, section='suggested', ...))
```

- [ ] **Step 2–4:** run `test_matching_view` (fail → implement → pass).
- [ ] **Step 5: Checkpoint.**

---

### Task 8: Dashboard section and email line

**Files:**
- Modify: `scripts/pilot.py` (`--review`, `--decisions`, `--new-days`; `flag` table in history db; result `not_connected`, `newly_flagged`; dashboard section)
- Modify: `scripts/daily_email.py` (`message`)
- Modify: `scripts/refresh.py` (pass the three new pilot args)
- Test: `tests/test_pilot.py`, `tests/test_daily_email.py`, `tests/test_refresh.py`

**Interfaces:**
- History db: `CREATE TABLE IF NOT EXISTS flag (person TEXT PRIMARY KEY, first_flagged TEXT NOT NULL)`; rows for people who become connected are deleted.
- Result keys: `not_connected: [{'id','name','first_contact','suggestions':[{'platform','handle','url'}]}]` (only `is_new` people), `newly_flagged: [name, ...]` (first flagged in this run).
- Dashboard: `<section id="not-connected"><h2>Not yet connected</h2>` above the feed, one line per person: name · first contact date · suggestion links · "review in Matching". Omitted when empty.
- Email: when `newly_flagged` is non-empty, a line after coverage: `N new contact(s) you're not connected with yet: A, B` (names joined by ", ").

- [ ] **Step 1: Write the failing tests**

```python
def test_new_unconnected_person_is_flagged_once(self):   # run pilot twice; newly_flagged == ['Jane Doe'] then []
def test_connected_person_drops_off(self): ...
def test_section_absent_when_nobody_new(self): ...
def test_email_lists_newly_flagged(self):
    self.assertIn("2 new contacts you're not connected with yet: Jane Doe, Sam Lee", body)
def test_refresh_passes_review_and_decisions_to_pilot(self): ...
```

- [ ] **Step 2–4:** run the three modules (fail → implement → pass). Re-run `node tests/test_queue_browser.mjs` on an offline render (CSP hashes unchanged: no new script).
- [ ] **Step 5: Checkpoint.**

---

### Task 9: Read confirmed accounts on every network (TikTok reader, YouTube channels, Instagram links)

**Files:**
- Modify: `scripts/watchlist.py` (`NETWORKS` adds `'tiktok'`; link query includes `instagram`, `tiktok`)
- Modify: `scripts/browser_collector.mjs` (`async tiktok(target)`), create `scripts/tiktok_post.js` + `tests/fixtures/tiktok_posts.html`
- Modify: `scripts/public_sources.py` (`youtube(channels)`), `scripts/pilot.py` (`DISPLAY_SOURCES` adds `tiktok`; YouTube reads confirmed channels plus the existing one)
- Test: `tests/test_tiktok_post.mjs`, `tests/test_watchlist_profiles.py`, `tests/test_public_sources.py`, `tests/test_pilot.py`

**Interfaces:**
- TikTok reader returns posts `{id, actor, at, text, url}` like Instagram's; ≤ 5 per profile, within `--days`.
- `public_sources.youtube(channels: list[str]) -> list` where each item is an `@handle`; the hardcoded approved channel becomes the default list entry passed by pilot.
- TikTok absent from `JEV_SOURCES` (assert in test).

- [ ] **Step 1: Write the failing tests**

```js
assert.deepEqual((await ev(`(${lib}).extract(document)`))[0], {id:'7301', actor:'janedoe', at:'2026-12-01T18:00:00.000Z', text:'Kiln day', url:'https://www.tiktok.com/@janedoe/video/7301'});
```

```python
def test_confirmed_instagram_and_tiktok_links_are_visited(self): ...
def test_youtube_reads_each_confirmed_channel(self): ...
def test_tiktok_is_never_judged(self): self.assertNotIn('tiktok', pilot.JEV_SOURCES)
```

- [ ] **Step 2–4:** fail → implement → pass. **Live check:** watchlist for one confirmed TikTok account (`--per-network 1`) to the scratchpad.
- [ ] **Step 5: Checkpoint.**

---

### Task 10: Docs and deployment (one skill)

**Files:**
- Modify: `README.md` (window, not-connected, discovery, privacy line "Name searches send the person's name to that network…", Mastodon probe result), `SKILL.md` (add `last-watch discover` step; keep "never follow on the user's behalf")
- Create: `~/.hermes/scripts/last_watch_discover.py` (adapter, same shape as `last_watch_audit.py`; only `--dry-run` accepted; passes `--data`, `--self-name` values from `last_watch_refresh.py`)
- Hermes: new job "Last Watch weekly discovery", `0 7 * * 0`, script `last_watch_discover.py`, prompt "Suggest social accounts for people you talk to, using the Last Watch skill; read-only."
- Restart the Matching listener (kill PID on 127.0.0.1:9169, then run `~/.hermes/scripts/last_watch_matching_health.py`).

- [ ] **Step 1:** Update README and SKILL.md; run `cd tests && python3 -m unittest -q` — green.
- [ ] **Step 2:** Write the adapter; run `python3 ~/.hermes/scripts/last_watch_discover.py --dry-run` — prints queue sizes, exit 0.
- [ ] **Step 3:** `hermes cron create` (same flags as the audit job); `hermes cron list` shows it with next run Sunday 07:00.
- [ ] **Step 4:** Restart Matching; fetch `/matching` through Tailscale; expect "Suggested accounts (N)" and "Not yet connected (N)".
- [ ] **Step 5:** `python3 ~/.hermes/scripts/last_watch_refresh.py --dry-run` lists `connections instagram` and `connections tiktok`, and pilot args include `--review`.
- [ ] **Step 6: Checkpoint:** full Python and Node suites green; report to the owner what was verified live and what was not.
