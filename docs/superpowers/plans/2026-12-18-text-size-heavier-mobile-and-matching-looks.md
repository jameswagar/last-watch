# Text size, heavier phone text, and one look across pages — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A− A+ text size and heavier post text on touch screens, and Matching wearing the feed's Classic or Newspaper look.

**Architecture:** `reading_edition.py` owns everything shared: styles, the edition/text-size nav, cookie names and the
pure `prefs()` reader. The feed's script writes two cookies; Matching reads them server-side, so it stays script-free.

**Tech Stack:** Python stdlib, static HTML/CSS, one inline script (hash-pinned in the feed's CSP), headless Chrome tests.

**Spec:** `docs/superpowers/specs/2026-12-18-text-size-heavier-mobile-and-matching-looks-design.md`

## Global Constraints

- Touch screens only for text size and weight: `@media (hover: none) and (pointer: coarse)`. Desktop rendering unchanged.
- Sizes `1`–`4` map to root `font-size` 100%, 112.5%, 125%, 137.5%; default `1`.
- Cookies `lw-edition` (`classic`|`paper`, default `classic`) and `lw-text` (`1`–`4`): `Path=/; Max-Age=31536000; SameSite=Lax; Secure`.
- Values outside the allowed sets are ignored (default used), never echoed into the page.
- Matching sends no script; its CSP is unchanged.
- Fixtures use made-up names only (public repo).

## Review Focus

- A stale `last-watch-edition-v1` in browser storage and no cookie: the feed keeps showing that edition and writes the cookie.
- An address naming an edition (`?edition=paper`) on either page wins over the cookie and is remembered.
- A− at size 1 and A+ at size 4 do nothing and say so (`aria-disabled="true"`).
- Matching with a forged cookie (`lw-edition=<script>`, `lw-text=9`) renders the defaults.
- Newspaper on Matching keeps its "Matching" heading (the feed hides its own `h1` only because the masthead replaces it).

---

### Task 1: Shared preferences, styles and the feed's controls

**Files:**
- Modify: `scripts/reading_edition.py`, `scripts/pilot.py` (Classic body `font:16px` → `font:1rem`)
- Test: `tests/test_reading_edition.py`, `tests/test_edition_browser.mjs`

**Interfaces:**
- Produces: `EDITIONS = ('classic', 'paper')`, `SIZES = ('1', '2', '3', '4')`;
  `prefs(cookie_header: str | None, query: dict[str, list[str]]) -> tuple[str, str, list[str]]` returning
  `(edition, size, set_cookie_header_values)`; `nav(edition: str | None = None, size: str = '1', keep: str = '') -> str`
  (`None` = the feed, where the script marks the current edition; `keep` is a query prefix such as `view=settings`);
  `classes(edition, size) -> tuple[str, str]` = (`<html>` class, `<body>` class); `STYLE` (shared CSS).

- [ ] **Step 1: Failing tests** in `test_reading_edition.py`:
  `prefs('lw-edition=paper; lw-text=3', {})` → `('paper', '3', [])`;
  `prefs('lw-edition=<x>; lw-text=9', {})` → `('classic', '1', [])`;
  `prefs('lw-edition=classic', {'edition': ['paper'], 'text': ['2']})` → `('paper', '2', [two Set-Cookie values])`, each
  containing `Path=/`, `Max-Age=31536000`, `SameSite=Lax`, `Secure`;
  `nav('paper', '2', 'view=settings')` has `aria-current="page"` on the Newspaper link, A− `href="?view=settings&amp;text=1"`,
  A+ `href="?view=settings&amp;text=3"`; `nav('classic', '4')` marks A+ `aria-disabled="true"`;
  `STYLE` contains the touch media query, `font-size:137.5%`, `ui-serif` and `font-weight:500`.
  In `test_edition_browser.mjs`: storage-only `last-watch-edition-v1=paper` opens Newspaper and sets the cookie;
  A+ sets `lw-text=2` and `<html class="text-2">`.
- [ ] **Step 2: Run** `python3 -m unittest test_reading_edition` (from `tests/`) and `node tests/test_edition_browser.mjs` → FAIL.
- [ ] **Step 3: Implement** in `reading_edition.py`; the feed script reads/writes the cookies, migrates storage once, handles
  A− A+ clicks in place (prevent navigation), and keeps link hrefs current.
- [ ] **Step 4: Run** the same → PASS; full suite `python3 -m unittest discover -s tests` → OK.

### Task 2: Matching wears the look

**Files:**
- Modify: `scripts/matching_view.py` (`page(..., look=('classic', '1'), keep='')`, `show()` reads `prefs`, `respond(..., cookies=())`),
  `tests/dashboard_fixture.mjs` (proxy forwards `cookie` in, `set-cookie` out)
- Test: `tests/test_matching_view.py`, `tests/test_edition_browser.mjs`

**Interfaces:**
- Consumes: Task 1's `prefs`, `nav`, `classes`, `STYLE`.

- [ ] **Step 1: Failing tests:** `page(db, look=('paper', '3'), keep='view=suggested')` contains `<html lang="en" class="text-3">`,
  `<body class="paper-edition">`, the nav with Newspaper current, and `<h1>Matching</h1>` still shown; a handler GET with
  `Cookie: lw-edition=paper` renders `paper-edition`; GET `?view=names&edition=paper` answers with `Set-Cookie: lw-edition=paper…`;
  a forged cookie renders defaults. Browser: Newspaper picked on the feed → `/matching` has `paper-edition`; Classic picked on
  Matching → the feed opens Classic; A+ on the feed → Matching `<html class="text-2">`.
- [ ] **Step 2: Run** → FAIL.
- [ ] **Step 3: Implement.** Matching's body font moves to `1rem`; paper rules for inputs, fieldsets and cards are added to the
  shared `STYLE` where both pages benefit, Matching-only ones stay in Matching.
- [ ] **Step 4: Run** → PASS; full suite and all browser tests (`test_queue_browser` fails at line 11 before this work).

### Task 3: Look at it, document it

- [ ] Screenshots of the feed and each Matching tab, both editions, light and dark, at desktop and phone size with touch
  emulation; fix what looks off.
- [ ] README: one paragraph on text size, phone weight and the shared look.
- [ ] Ask James before restarting the Matching listener; then commit and push only with his approval.
