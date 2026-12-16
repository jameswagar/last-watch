#!/usr/bin/env python3
"""Zeitgeist: notice when several different people you know post about the same current event.

Deterministic and model-free. A term (hashtag, shared link, proper-noun phrase, or significant word/bigram) is "hot"
when at least `min_people` DISTINCT people used it inside the window AND that beats its own baseline (how many
distinct people normally use it per window, from stored history). Hot terms whose posts overlap are merged into one
story. One person posting five times counts once, so a single loud friend can never make news.
Items: {person, name, platform, at, text, url}. Nothing is sent and nothing is fetched.
"""
import argparse, json, re, sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse

from network_names import network_name

STOP = set("""a about after again all also am an and any are as at be because been before being but by can could did do does don down
for from get got had has have he her here him his how i if in into is it its just like me more most my no not now of off on one only or
our out over so some than that the their them then there these they this to too up us was we were what when where which who why will
with would you your im ive dont cant didnt thats its youre amp today tonight tomorrow yesterday really very much good great love
happy thanks thank new day time people know think want need still back going make see look let come right well way even every""".split())
SEASONAL = set("""birthday christmas thanksgiving hanukkah easter halloween newyear holidays weekend monday tuesday wednesday thursday friday
saturday sunday morning night merry xmas eve holiday season family friends""".split())
GENERIC_HOSTS = {'facebook.com', 'm.facebook.com', 'fb.com', 'instagram.com', 'x.com', 'twitter.com', 'bsky.app', 'linkedin.com',
                 'youtube.com', 'youtu.be', 'google.com', 'maps.app.goo.gl', 'open.spotify.com'}
WORD = re.compile(r"[A-Za-z][A-Za-z'’\-]{2,}")


def terms(item):
    text = item.get('text') or ''
    out = set()
    for tag in re.findall(r'#(\w{3,})', text):
        out.add('#' + tag.lower())
    for url in re.findall(r'https?://\S+', text):
        u = urlparse(url.rstrip('.,)'))
        host = u.netloc.lower().removeprefix('www.')
        if host and host not in GENERIC_HOSTS:
            out.add('link:' + host + u.path.rstrip('/'))
    plain = re.sub(r'https?://\S+|[@#]\w+', ' ', text)
    words = [w.lower().strip("'’-").replace('’', "'") for w in WORD.findall(plain)]
    sig = [w for w in words if w not in STOP and w not in SEASONAL]
    out.update(sig)
    for a, b in zip(words, words[1:]):  # adjacent significant words, e.g. "government shutdown"
        if a not in STOP and b not in STOP and a not in SEASONAL and b not in SEASONAL:
            out.add(a + ' ' + b)
    for m in re.findall(r'(?:[A-Z][a-z]+(?: (?:of|the|de|van) )?(?: ?[A-Z][a-z]+)+)', plain):  # Proper Noun Phrases
        if not any(w in STOP or w in SEASONAL for w in m.lower().split()):
            out.add(m.lower())
    return out


def parse(ts):
    return datetime.fromisoformat(ts.replace('Z', '+00:00'))


def detect(items, now, window_hours=48, min_people=3, min_posts=3, baseline=None, baseline_factor=3.0, limit=5, warmup_days=7):
    """`baseline` maps term -> typical distinct people per window. Missing terms count as 0 (so a new word is news)."""
    baseline = dict(baseline or {})
    # Self-baseline: the most distinct people who used a term in any single EARLIER window of this history.
    cutoff = now - timedelta(hours=window_hours)
    earlier = defaultdict(lambda: defaultdict(set))
    for it in items:
        if it.get('at') and it.get('text') and it['platform'] != 'hub' and parse(it['at']) < cutoff:
            w = int((cutoff - parse(it['at'])).total_seconds() // (window_hours * 3600))
            for t in terms(it):
                earlier[t][w].add(it['person'])
    for t, ws in earlier.items():
        baseline[t] = max(baseline.get(t, 0), max(len(v) for v in ws.values()))
    # Cold start: without enough history every common word looks like news, so say nothing rather than guess.
    dated = [parse(i['at']) for i in items if i.get('at')]
    if not dated or (now - min(dated)) < timedelta(days=warmup_days):
        return {'generated_at': now.isoformat(), 'window_hours': window_hours, 'stories': [], 'warming_up': True}
    start = now - timedelta(hours=window_hours)
    recent = [i for i in items if i.get('at') and start <= parse(i['at']) <= now and i.get('text') and i['platform'] != 'hub']
    people = defaultdict(set); posts = defaultdict(set)
    for n, it in enumerate(recent):
        for t in terms(it):
            people[t].add(it['person']); posts[t].add(n)
    hot = [t for t, p in people.items() if len(p) >= min_people and len(posts[t]) >= min_posts - 0 and len(p) >= baseline_factor * baseline.get(t, 0) + 1]
    # Prefer specific terms: drop a unigram if a hot bigram/phrase already covers the same posts.
    hot.sort(key=lambda t: (-len(people[t]), -len(t.split()), t))
    stories = []
    for t in hot:
        ps = posts[t]
        for s in stories:
            if len(ps & s['posts']) / len(ps | s['posts']) >= 0.5:
                s['terms'].append(t); s['posts'] |= ps; break
        else:
            stories.append({'terms': [t], 'posts': set(ps)})
    out = []
    for s in stories:
        its = sorted((recent[n] for n in s['posts']), key=lambda i: (i['at'], i['person']))
        who = sorted({i['person'] for i in its})
        if len(who) < min_people:
            continue
        label = sorted(s['terms'], key=lambda t: (-len(t.split()), -len(t), t))[0]
        out.append({'topic': label, 'also': sorted(set(s['terms']) - {label})[:6], 'people': len(who), 'posts': len(its),
                    'first_at': its[0]['at'], 'last_at': its[-1]['at'],
                    'by': [{'name': i['name'], 'platform': i['platform'], 'at': i['at'], 'url': i['url'], 'snippet': ' '.join(i['text'].split())[:160]} for i in its]})
    out.sort(key=lambda s: (-s['people'], -s['posts'], s['topic']))
    return {'generated_at': now.isoformat(), 'window_hours': window_hours, 'stories': out[:limit]}


def update_baseline(baseline, items, now, days=14, window_hours=48, alpha=0.2):
    """Roll typical per-window distinct-people counts forward (exponential average) from older history."""
    start = now - timedelta(days=days)
    per = defaultdict(set)
    for it in items:
        if it.get('at') and it.get('text') and start <= parse(it['at']) < now - timedelta(hours=window_hours):
            for t in terms(it):
                per[t].add(it['person'])
    out = dict(baseline)
    for t, p in per.items():
        out[t] = round((1 - alpha) * out.get(t, 0) + alpha * len(p), 3)
    return out


def to_text(z):
    if z.get('warming_up'):
        return 'Zeitgeist is still learning what is normal for your circle (needs about a week of history).\n'
    if not z['stories']:
        return 'Nothing is trending among the people you know.\n'
    lines = [f"Last Watch zeitgeist, last {z['window_hours']}h", '']
    for n, s in enumerate(z['stories'], 1):
        lines.append(f"{n}. \"{s['topic']}\": {s['people']} people, {s['posts']} posts" + (f" (also: {', '.join(s['also'])})" if s['also'] else ''))
        lines += [f"   - {b['name']} [{network_name(b['platform'])}]: {b['snippet']}\n     {b['url']}" for b in s['by']] + ['']
    return '\n'.join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument('--items', type=Path, required=True); ap.add_argument('--as-of', required=True)
    ap.add_argument('--baseline', type=Path); ap.add_argument('--min-people', type=int, default=3); ap.add_argument('--json', action='store_true')
    a = ap.parse_args(argv)
    base = json.loads(a.baseline.read_text()) if a.baseline and a.baseline.exists() else {}
    z = detect(json.loads(a.items.read_text()), parse(a.as_of), min_people=a.min_people, baseline=base)
    sys.stdout.write(json.dumps(z, indent=1) + '\n' if a.json else to_text(z))
    return 0


if __name__ == '__main__':
    sys.exit(main())
