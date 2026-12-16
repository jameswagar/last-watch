#!/usr/bin/env python3
"""Bluesky: who I follow, from the public AT Protocol AppView (no login, no scraping), into graph.db.

The signed-in browser is only used once to learn my own handle. Everything else is a documented public API,
so this part of Last Watch is deterministic: same account state in, same rows out.
"""
import argparse, json, sqlite3, sys, urllib.parse, urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import graph_store  # noqa: E402

API = 'https://public.api.bsky.app/xrpc/'


def get(method, **params):
    url = API + method + '?' + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={'User-Agent': 'last-watch/0.1', 'Accept': 'application/json'})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.load(resp)


def follows(actor):
    cursor, out = None, []
    while True:
        page = get('app.bsky.graph.getFollows', actor=actor, limit=100, **({'cursor': cursor} if cursor else {}))
        out += [(p.get('displayName') or p['handle'], p['did'], p['handle']) for p in page['follows']]
        cursor = page.get('cursor')
        if not cursor:
            return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--db', type=Path, required=True)
    ap.add_argument('--actor', required=True, help='my handle or DID')
    a = ap.parse_args()
    rows = follows(a.actor)
    db = graph_store.connect(a.db)
    db.execute('CREATE TABLE IF NOT EXISTS handle (platform TEXT, account TEXT, handle TEXT, PRIMARY KEY (platform, account))')
    stored = graph_store.ingest_connections(db, 'bluesky', 'following', [(n, did) for n, did, _ in rows])
    with db:
        db.executemany('INSERT OR REPLACE INTO handle VALUES (?,?,?)', [('bluesky', did, h) for _, did, h in rows])
    print(json.dumps({'following_total': len(rows), 'stored_with_full_names': stored}))


if __name__ == '__main__':
    main()
