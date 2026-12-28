"""The dashboard's "People you message but don't watch": each candidate with their latest posts and three choices."""
from html import escape
from zoneinfo import ZoneInfo

import discovery
import last_watch as lw
import watch_candidates
from network_names import network_name

POSTS_SHOWN = 2
SNIPPET = 200
PEOPLE_SHOWN = 5  # the page's script moves the next person up as you decide


def latest_posts(feeds, previews):
    """{norm: newest posts first, at most POSTS_SHOWN}, from posts the feeds carried and the profile previews."""
    found = {}
    for norm, post in [(p['person'], p) for p in feeds] + [(row['norm'], p) for row in previews for p in row['posts']]:
        if lw.valid_web(post['url']) and post['text'].strip():
            found.setdefault(norm, {})[post['platform'], post['url']] = post
    return {norm: sorted(posts.values(), key=lambda p: (lw.stamp(p['at']), p['url']), reverse=True)[:POSTS_SHOWN]
            for norm, posts in found.items()}


def _link(url, text):
    return f'<a href="{escape(url, quote=True)}" target="_blank" rel="noopener noreferrer">{escape(text)}</a>'


def _post(post, zone):
    text = ' '.join(post['text'].split())
    if len(text) > SNIPPET:
        text = text[:SNIPPET].rsplit(' ', 1)[0] + '…'
    day = lw.stamp(post['at']).astimezone(ZoneInfo(zone)).date().isoformat()
    return f'<li>{day} · {_link(post["url"], network_name(post["platform"]))}: {escape(text)}</li>'


def section(candidates, posts, zone, later_days=watch_candidates.LATER_DAYS):
    """Most recently contacted first. Buttons stay disabled until the page's script reaches the Matching listener."""
    def row(i, c):
        name = c['name'].title() if c['name'].islower() else c['name']
        links = ' · '.join(_link(url, network_name(p)) for p, a in c['accounts'] if (url := discovery.profile_url(p, a)))
        latest = posts.get(c['norm'])
        shown = '<ul>' + ''.join(_post(p, zone) for p in latest) + '</ul>' if latest else '<p>No recent posts read yet.</p>'
        buttons = ' '.join(f'<button type="button" data-watch-decision="{value}" disabled>{label}</button>'
                           for value, label in (('watch', 'Watch'), ('later', 'Not now'), ('skip', 'Never')))
        return (f'<li data-watch-candidate="{escape(c["norm"], quote=True)}" data-name="{escape(name, quote=True)}"{" hidden" if i >= PEOPLE_SHOWN else ""}>'
                f'<details open><summary><strong>{escape(name)}</strong></summary>Last messaged {escape(c["last_contact"][:10])}' + (f' · {links}' if links else '')
                + f'{shown}</details><p>{buttons}</p></li>')
    ordered = sorted(sorted(candidates, key=lambda c: c['name']), key=lambda c: c['last_contact'], reverse=True)
    return (f'<section id="watch-candidates" data-shown="{PEOPLE_SHOWN}" data-later-days="{later_days}"><h2>People you message but don’t watch</h2>'
            f'<p>Watch reads their profiles on each refresh. Not now asks again in {later_days} days; Never does not ask again. '
            '<a href="/matching?view=watch">See everyone in Matching</a></p><ul>'
            + ''.join(row(i, c) for i, c in enumerate(ordered)) + '</ul></section>') if ordered else ''
