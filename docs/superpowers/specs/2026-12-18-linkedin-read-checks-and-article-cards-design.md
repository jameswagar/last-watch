# LinkedIn read checks and article cards

## Why

On 2026-12-17 an article title appeared twice in a LinkedIn post. The collector had read LinkedIn's
screen-reader copy of the title, and nothing warned anyone; James found it by eye. Two changes follow:

1. A collection run says when a read looks wrong, on the day it happens.
2. A LinkedIn article preview becomes a card (title, site, link) instead of lines pasted into the post's text.

## 1. Read checks

`watchlist.read_checks(covered, posts, previous)` returns plain-language warnings for one profile read:

- **Repeated line:** a post has a line of 20 characters or more twice in a row. Shorter repeats ("lol") are
  left alone because people do write them.
- **Nothing read:** the profile was readable but no post of any age came back, although the previous read of
  the same profile found posts.

The warnings are stored on the profile's coverage row (`warnings`), so they last until the next clean read of
that profile. The dashboard shows them on the profile's coverage line and in a "Read checks" list above Source
coverage. The daily email lists them under "Read checks". Nothing is changed or dropped because of a warning.

Not checked: posts with no text. A LinkedIn photo post with no caption is a real post with no text, so this
check would warn about normal posts.

## 2. Article cards

LinkedIn draws an article preview as a link through `https://www.linkedin.com/safety/go/?url=<article>`,
holding a picture, a title paragraph and a site paragraph. `linkedin_post.js` now:

- finds that card (a safety link containing paragraphs, outside any embedded shared post);
- reads the post's text with the card left out, and puts `{title, site, url}` in `context.article`, where
  `url` is the article address taken from the safety link (https only; otherwise the card has no link);
- keeps the post when it has no words of its own: its text is then the article title;
- returns `id_text`, the text as it read before this change (card included). The collector builds the fallback
  `#lw-` id from it, so a saved post keeps its id even when its own words are under 80 characters.

The dashboard shows the card as "Shared an article: **title**" with a link labelled with the article's own host
name, after tracking parameters are removed. This is the one captured link allowed to leave the post's network:
the label always shows where it goes, and the post text already linked the same site. The highlight judge is
given the post text plus the article title, so moving the title out of the text does not hide it from judging.

Saved posts that already have the card flattened into their text keep it until they are read again; there is
no address to rebuild a card from. Article cards inside a reshared post are left as they are.
