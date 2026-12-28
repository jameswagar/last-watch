"""Serve a test dashboard's Matching listener for test_dismiss_browser.mjs. Made-up data only.

usage: dismiss_fixture.py DATA_DIR ORIGIN [REFRESH_COMMAND] -> writes DATA_DIR/index.html, prints the listener port, serves until killed."""
import json, subprocess, sys
from datetime import date, timedelta
from http.server import ThreadingHTTPServer
from pathlib import Path

import test_zeitgeist  # noqa: F401  exposes scripts on the import path
import graph_store
import matching_view

NOW = '2026-12-14T12:00:00Z'
ROOT = Path(__file__).resolve().parents[1]

data, origin = Path(sys.argv[1]), sys.argv[2]
(data / 'Pilot').mkdir(mode=0o700)
(data / 'Review').mkdir(mode=0o700)
people = [{'id': 'carol', 'name': 'Carol Example', 'first_contact': '2026-12-13', 'last_contact': '2026-12-14'}]
people += [{'id': f'scroll-{n}', 'name': f'Scroll Fixture {n:02}', 'first_contact': '2026-09-01',
            'last_contact': '2026-09-02'} for n in range(30)]
linked = [f'Wanda Fixture {n}' for n in 'ABCDEFG']  # messaged and linked, never decided: the watch prompt on the page
people += [{'id': f'wanda-{n[-1]}', 'name': n, 'direct_months': 6, 'first_contact': '2025-01-01', 'last_contact': (date.today() - timedelta(days=i)).isoformat()}
           for i, n in enumerate(linked)]
(data / 'Settings').mkdir(mode=0o700)
(data / 'Settings/settings.json').write_text(json.dumps({'schema_version': 1, 'values': {'not_now_days': 10}}))
(data / 'Pilot/watch-decisions.json').write_text(json.dumps({'wanda-A': 'later:2026-12-04',  # ten days before NOW: due again
                                                             'wanda-Z': 'skip'}))
(data / 'Review/relationship-review.json').write_text(json.dumps({'people': people}))
with graph_store.connect(data / 'graph.db') as db:
    graph_store.ingest_contacts(db, [('a', 'Ada Example'), ('b', 'Bo Example'), *((n, n) for n in linked)], 'test')
    graph_store.ingest_connections(db, 'facebook', 'friend', [('Ada Example', 'https://facebook.com/ada'), ('Bo Example', 'https://facebook.com/bo')], NOW)
    graph_store.ingest_connections(db, 'linkedin', 'connection', [(n, n.lower().replace(' ', '-')) for n in linked], NOW)
    graph_store.crossref(db)
post = lambda who, n, text: dict(author=who.title() + ' Example', authorLink=f'https://www.facebook.com/{who}/', age='an hour ago', text=text,
                                 link=f'https://www.facebook.com/{who}/posts/{n}')
(data / 'feed.json').write_text(json.dumps({'source': 'facebook_friends_feed', 'collected_at': NOW,
                                            'posts': [post('ada', 1, 'I started a new job today!'), post('bo', 2, 'Lunch was good.'),
                                                      post('ada', 3, 'We moved to a new city.')]}))
(data / 'profiles.json').write_text(json.dumps({'coverage': [], 'posts': [], 'previews': [{'norm': 'wanda fixture a', 'posts': [
    {'platform': 'linkedin', 'url': 'https://www.linkedin.com/feed/update/urn:li:share:1', 'at': NOW, 'text': 'Speaking at a meetup'}]}]}))
subprocess.run([sys.executable, str(ROOT / 'last-watch'), 'pilot', '--graph', str(data / 'graph.db'), '--state', str(data / 'Pilot/history.sqlite3'),
                '--review', str(data / 'Review/relationship-review.json'),
                '--decisions', str(data / 'Pilot/watch-decisions.json'), '--as-of', NOW, '--dashboard', str(data / 'index.html'), '--facebook-capture', str(data / 'feed.json'), '--profile-data', str(data / 'profiles.json'), '--not-now-days', '10'],
               check=True, capture_output=True)
with ThreadingHTTPServer(('127.0.0.1', 0), matching_view.handler(data / 'graph.db', data / 'Pilot/refresh.lock', 'owner', origin,
                                                                    refresh_command=sys.argv[3] if len(sys.argv) > 3 else None)) as server:
    print(server.server_port, flush=True)
    server.serve_forever()
