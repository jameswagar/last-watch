#!/usr/bin/env python3
"""Facebook story tray from the page's own GraphQL payloads. Pure parser: no network, nothing is opened.

Reading the tray never marks a story seen. Each bucket in `unified_stories_buckets` says who has an active
story, how many items, whether the viewer already saw it, and when it expires. Facebook stories last 24 hours,
so the posting time is estimated as `expiration - 24h` and labelled approximate.

usage: fb_tray.py parse <capture-dir> [--out tray.json]
"""
import argparse, glob, json, re, sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

STORY_TTL = timedelta(hours=24)


def documents(text):
    """A response body can hold several newline-delimited JSON documents (streamed @defer chunks)."""
    text = re.sub(r'^for \(;;\);', '', text.lstrip())
    for line in text.splitlines():
        line = line.strip()
        if line.startswith('{'):
            try:
                yield json.loads(line)
            except json.JSONDecodeError:
                continue


def walk(obj):
    if isinstance(obj, dict):
        yield obj
        for v in obj.values():
            yield from walk(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from walk(v)


def buckets(doc):
    for node in walk(doc):
        edges = node.get('unified_stories_buckets', {}).get('edges') if isinstance(node.get('unified_stories_buckets'), dict) else None
        for edge in edges or []:
            if isinstance(edge, dict) and isinstance(edge.get('node'), dict):
                yield edge['node']


def parse_bucket(node):
    owner = node.get('story_bucket_owner') or {}
    if not owner.get('id') or not owner.get('name'):
        return None
    stories = []
    for e in (node.get('unified_stories_with_notes') or {}).get('edges', []):
        n = e.get('node') or {}
        if n.get('id'):
            exp = n.get('expiration_time')
            stories.append({'id': n['id'], 'expires_at': datetime.fromtimestamp(exp, timezone.utc).isoformat() if isinstance(exp, (int, float)) else None})
    if not stories:  # older shape: ids only, no expiry
        stories = [{'id': n['id'], 'expires_at': None} for n in (node.get('unified_stories') or {}).get('nodes', []) if n.get('id')]
    for s in stories:
        s['approx_posted_at'] = (datetime.fromisoformat(s['expires_at']) - STORY_TTL).isoformat() if s['expires_at'] else None
    overlays = sorted({o.get('__typename', '') for o in (node.get('first_story_to_show') or {}).get('story_overlays', []) if isinstance(o, dict)} - {''})
    return {'owner_id': str(owner['id']), 'owner_name': owner['name'], 'is_friend': owner.get('is_viewer_friend') is True,
            'seen_by_viewer': node.get('is_bucket_seen_by_viewer') is True, 'live': node.get('is_bucket_live') is True,
            'kind': node.get('story_bucket_type'), 'close_friend': node.get('should_show_close_friend_badge') is True,
            'story_count': len(stories), 'stories': stories, 'overlays': overlays}


def parse_texts(texts):
    """Merge buckets across responses; the same owner appearing twice keeps the freshest/most complete entry."""
    best = {}
    for text in texts:
        for doc in documents(text):
            for node in buckets(doc):
                row = parse_bucket(node)
                if row and (row['owner_id'] not in best or row['story_count'] > best[row['owner_id']]['story_count']):
                    best[row['owner_id']] = row
    return sorted(best.values(), key=lambda r: r['owner_name'].casefold())


def main(argv=None):
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest='cmd', required=True)
    p = sub.add_parser('parse'); p.add_argument('dir', type=Path); p.add_argument('--out', type=Path)
    a = ap.parse_args(argv)
    texts = [json.load(open(f))['text'] for f in sorted(glob.glob(str(a.dir / '*.json')))]
    rows = parse_texts(texts)
    result = {'source': 'facebook_story_tray', 'opened_any_story': False, 'buckets': rows}
    if not rows:
        print('no story buckets found in this capture (page may not have loaded the tray)', file=sys.stderr)
        return 3
    if a.out:
        a.out.write_text(json.dumps(result, indent=1)); a.out.chmod(0o600)
    print(json.dumps({'buckets': len(rows), 'unseen': sum(not r['seen_by_viewer'] for r in rows), 'friends': sum(r['is_friend'] for r in rows)}))
    return 0


if __name__ == '__main__':
    sys.exit(main())
