# Text size, heavier phone text, and one look across pages

## Why

On James's phone the posts read lighter than on his Mac: macOS thickens text when drawing it (most visibly light
text on dark), iOS does not. Small text is also hard to read there. And Matching (with its Settings tab) does not
wear the Classic or Newspaper look picked on the feed, so moving between pages feels like leaving the site.

## Goals

- **Text size on phones:** an **A− A+** pair steps the page through four sizes (100%, 112.5%, 125%, 137.5%).
  Everything re-wraps; nothing scrolls sideways. Shown and applied only on touch screens
  (`(hover: none) and (pointer: coarse)`), so desktop is untouched.
- **Heavier post text on phones:** on touch screens only, post text in Newspaper uses Apple's serif (`ui-serif`,
  New York) at weight 500, falling back to Georgia; in Classic, system text at weight 500. Desktop unchanged.
- **One look:** Matching, every tab including Settings, wears the edition picked on the feed (same colours, fonts,
  rules and buttons, light and dark) and carries the same Classic / Newspaper switch and A− A+ pair.

Non-goals: a magnifier or pinch-zoom replacement; new desktop styling; scripts on Matching.

## Approaches

1. **Preference cookies, read by Matching when it builds the page (chosen).** The feed's script writes
   `lw-edition` (`classic`|`paper`) and `lw-text` (`1`–`4`). Matching reads them from the request and renders the
   look directly; its own switch and A− A+ are plain links (`?edition=paper`, `?text=3`) that set the cookies and
   redirect back. Matching stays script-free.
2. Allow one hashed script on Matching that reads the feed's saved choice. Rejected: adds script to a page that
   handles decisions and settings, for a cosmetic reason.
3. Separate saved choices per page. Rejected: the point is consistency.

## Decisions

- One shared module (`reading_edition.py`) owns the styles, the switch, the A− A+ markup and the cookie names, and
  is used by both pages, so they cannot drift.
- The cookie is the single place the choice lives. The feed moves an existing saved edition from browser storage
  into the cookie once. An address naming an edition still wins and is remembered.
- Cookie values are checked against the allowed values before use; anything else means the default.
  Cookies: `Path=/; Max-Age=` one year; `SameSite=Lax; Secure`. They hold only these display choices.
- The Classic body font moves from `16px` to `1rem` on both pages so the text size steps reach it.
- On the Georgia fallback (non-Apple phones) the text stays at Georgia's regular weight; no outline
  is drawn, because a page cannot tell which of the two fonts was used and an outline over New York would be too heavy.

## Left to the builder

Exact spacing of the A− A+ pair, and which Newspaper rules Matching needs beyond the shared ones, judged from
screenshots of both editions in light and dark at phone and desktop widths.
