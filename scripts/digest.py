#!/usr/bin/env python3
"""Daily digest: the few posts worth a personal reply, ranked, with a tone and a suggested opener.

Pure and deterministic: the same items and the same `now` always produce the same digest. Nothing is sent.
Input items (already judged, see judge.py):
  {person, name, platform, at, text, url, label, tier, route, strength}
`strength` is relationship closeness 0..1 from the contact graph; `route` is where YOU would reply
(a Beeper chat, an email address) -- never the social network the post appeared on.
"""
import argparse, hashlib, json, re, sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import zeitgeist
from network_names import network_name

WEIGHT = {'loss': 100, 'health': 90, 'family': 80, 'work': 75, 'milestone': 60, 'pride': 55, 'move': 50, 'travel': 10}
TIER = {'surface': 1.0, 'review': 0.6}
HALF_LIFE_HOURS = 48.0
DEDUPE_WINDOW = timedelta(days=3)
SUPPORT = re.compile(r"\b(laid off|layoff|lost my job|let go|passed away|died|funeral|divorce|separated|diagnos|cancer|surgery|hospital|accident|miscarriage|rest in peace|rip)\b", re.I)
JOY = re.compile(r"\b(engaged|wedding|married|baby|born|new job|new role|new position|joining|starting as|promotion|promoted|graduat|award|published|retire|closed on|new home)\b", re.I)
OPENERS = {
    # Phrased as "I heard", never "I saw": the user may not have seen the post, and may be hearing it from this digest.
    'congratulate': {'work': 'Hey, I heard about the new role. Congratulations!', 'family': 'Hey, I heard your news. Congratulations!',
                     'milestone': 'Hey, I heard about this. Congratulations, that is a big one!', 'move': 'Hey, I heard you are on the move. How is the new place?',
                     'travel': 'Hey, I heard you are traveling. How is the trip?',
                     'pride': 'Hey, I heard the great news. You must be so proud!'},
    'support': {'loss': 'Hey, I heard about your loss and I am so sorry. Thinking of you.', 'health': 'Hey, I heard you are going through something and wanted to check in. How are you doing?',
                'work': 'Hey, I heard the news and wanted to check in. I am here if you want to talk or want help.', 'family': 'Hey, I heard the news and wanted to check in. Thinking of you.'},
}


def tone(item):
    text = item.get('text') or ''
    label = item['label']
    if label in ('loss', 'health') or SUPPORT.search(text):
        return 'support', not (label in ('loss', 'health'))
    if label == 'pride':
        return 'congratulate', False
    if JOY.search(text) or label in ('milestone',):
        return 'congratulate', False
    return 'congratulate', True  # label gives no clear tone: flag so the user checks the post first


def opener(kind, label):
    table = OPENERS['support' if kind == 'support' else 'congratulate']
    return table.get(label) or table.get('family' if kind == 'support' else 'milestone')


def score(item, now):
    age_h = max((now - datetime.fromisoformat(item['at'].replace('Z', '+00:00'))).total_seconds() / 3600, 0.0)
    decay = 0.5 ** (age_h / HALF_LIFE_HOURS)
    return round(WEIGHT.get(item['label'], 0) * TIER.get(item['tier'], 0) * decay * (1 + float(item.get('strength', 0))), 3)


def build(items, now, limit=10, hide_ids=()):
    now = now.astimezone(timezone.utc)
    picked = []
    for it in items:
        if it['tier'] not in TIER or it['label'] not in WEIGHT or not it.get('url') or not it.get('at'):
            continue
        if it['person'] in hide_ids or _key(it) in hide_ids:
            continue
        picked.append(it)
    ranked = sorted(picked, key=lambda i: (-score(i, now), i['at'], i['person'], i['url']))
    out, seen = [], {}
    for it in ranked:  # one entry per person+label per window, keeping the best-scored
        when = datetime.fromisoformat(it['at'].replace('Z', '+00:00'))
        prior = seen.get((it['person'], it['label']))
        if prior and abs(prior - when) <= DEDUPE_WINDOW:
            continue
        seen[(it['person'], it['label'])] = when
        kind, check = tone(it)
        out.append({'id': _key(it), 'person': it['person'], 'name': it['name'], 'platform': it['platform'], 'at': it['at'], 'label': it['label'],
                    'tone': kind, 'check_tone_first': check, 'score': score(it, now), 'url': it['url'], 'route': it.get('route'),
                    'snippet': ' '.join((it.get('text') or '').split())[:240], 'text': it.get('text') or '', 'opener': opener(kind, it['label']),
                    'name_match': bool(it.get('name_match'))})
    return {'generated_at': now.isoformat(), 'items': out[:limit], 'more': max(len(out) - limit, 0)}


def _key(item):
    return hashlib.sha256(f"{item['person']}|{item['url']}".encode()).hexdigest()[:12]


def to_text(digest):
    trending = digest.get('trending', [])
    if not digest['items'] and not trending:
        return 'Nothing important today.\n'
    lines = [f"Last Watch digest, {digest['generated_at'][:10]}", '']
    for n, d in enumerate(digest['items'], 1):
        flag = ' (check the post first)' if d['check_tone_first'] else ''
        lines += [f"{n}. {d['name']}: {d['label']} ({d['tone']}){flag}", f"   \"{d['snippet']}\"", f"   Post: {d['url']}  [{network_name(d['platform'])}]",
                  f"   Reply via: {d['route'] or 'no route known'}", f"   Opener: {d['opener']}", '']
    if digest['more']:
        lines.append(f"+ {digest['more']} more below the cutoff.")
    if trending:
        if lines[-1]:
            lines.append('')
        lines.append('Trending among people you know (not independently verified)')
        for story in trending:
            lines.append(f"- {story['topic']}: {story['people']} people")
            lines.extend(f"  - {post['name']} [{network_name(post['platform'])}]: {post['url']}" for post in story['by'])
    return '\n'.join(lines) + '\n'


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument('--items', type=Path, required=True)
    ap.add_argument('--contact-post-history', type=Path,
                    help='Zeitgeist JSON history, prefiltered to known contacts with stable person IDs; digest only')
    ap.add_argument('--as-of', required=True)
    ap.add_argument('--limit', type=int, default=10)
    ap.add_argument('--json', action='store_true')
    a = ap.parse_args(argv)
    now = zeitgeist.parse(a.as_of)
    digest = build(json.loads(a.items.read_text()), now, a.limit)
    if a.contact_post_history is not None:
        history = json.loads(a.contact_post_history.read_text())
        stories = zeitgeist.detect(history, now)['stories']
        if stories:
            digest['trending'] = stories
    sys.stdout.write(json.dumps(digest, indent=1) + '\n' if a.json else to_text(digest))
    return 0


if __name__ == '__main__':
    sys.exit(main())
