import sqlite3
import unittest
from contextlib import closing
from datetime import datetime, timezone
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path
import re
import tempfile
from threading import Thread
from urllib.parse import urlencode
import json
import test_zeitgeist
import discovery
import graph_store as g
import matching_view as view


class Matching(unittest.TestCase):
    def test_review_confirm_reject_and_undo_persist_through_rebuild(self):
        with closing(sqlite3.connect(':memory:')) as db:
            db.executescript(g.SCHEMA)
            g.ingest_contacts(db, [('1', 'Roderick Fennimore')], 'fixture')
            g.ingest_connections(db, 'linkedin', 'connection', [('Roderick Fenimore', 'roderick')])
            g.crossref(db)
            key = ('linkedin', 'roderick', 'roderick fennimore')
            candidate = discovery.Candidate('linkedin', 'roderick', 'roderick', 'Roderick Fenimore', '<Bio>')
            discovery.suggest(db, key[2], candidate, 'name_search', 'fixture', NOW)
            html = view.page(db)
            self.assertIn('Roderick Fenimore', html)
            self.assertIn('LinkedIn · Already connected', html)
            self.assertIn('Profile bio', html)
            self.assertIn('&lt;Bio&gt;', html)
            view.save(db, key, 'confirm', 'Roderick Fenimore')
            g.crossref(db)
            self.assertEqual(db.execute('select tier from link').fetchone(), ('id',))
            self.assertEqual(g.display_names(db), {'roderick fennimore':'Roderick Fenimore'})
            view.save(db, key, 'reject', '')
            self.assertFalse(db.execute('select tier from link').fetchall())
            view.save(db, key, 'undo', '')
            self.assertEqual(db.execute('select tier from link').fetchone(), ('name_fuzzy',))
            with self.assertRaises(ValueError):
                view.save(db, ('linkedin', 'bogus', key[2]), 'confirm', '')

    def test_name_matches_with_posts_join_the_review_queue(self):
        with closing(sqlite3.connect(':memory:')) as db:
            db.executescript(g.SCHEMA)
            g.ingest_contacts(db, [('1', 'Robin Vale'), ('2', 'Quiet Person')], 'fixture')
            g.ingest_connections(db, 'linkedin', 'connection', [('Robin Vale', 'robin'), ('Quiet Person', 'quiet')])
            g.crossref(db)
            self.assertNotIn('Robin Vale', view.page(db))
            active = {('linkedin', 'robin')}
            html = view.page(db, active=active)
            self.assertIn('Robin Vale', html)
            self.assertNotIn('Quiet Person', html)
            self.assertIn('Same full name', html)
            view.save(db, ('linkedin', 'robin', 'robin vale'), 'confirm', '', active=active)
            g.crossref(db)
            self.assertEqual(db.execute("select tier from link where account='robin'").fetchone(), ('id',))
            self.assertNotIn('Same full name', view.page(db, active=active))

    def test_active_accounts_read_history_with_facebook_keys(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'history.sqlite3'
            with closing(sqlite3.connect(path)) as h, h:
                h.execute('CREATE TABLE history (platform TEXT, url TEXT, actor TEXT, at TEXT, text TEXT)')
                h.execute("INSERT INTO history VALUES ('facebook','u','/ada.ex','t','x')")
            self.assertEqual(view.active_accounts(path), {('facebook', '/ada.ex')})
            self.assertEqual(view.active_accounts(Path(tmp) / 'missing.sqlite3'), set())
            self.assertTrue(view.is_active(('facebook', 'https://www.facebook.com/ada.ex'), {('facebook', '/ada.ex')}))

    def test_links_use_exact_profile(self):
        self.assertEqual(discovery.profile_url('thereal', '197'), 'https://hub.thereal.care/people/197')
        self.assertIsNone(discovery.profile_url('facebook', 'https://bad.example/'))

    def test_http_owner_origin_lock_and_durable_form_save(self):
        with tempfile.TemporaryDirectory() as tmp:
            graph, lock = Path(tmp)/'graph.db', Path(tmp)/'refresh.lock'
            with closing(g.connect(graph)) as db:
                g.ingest_contacts(db,[('1','Someone Example')],'fixture')
                g.ingest_connections(db,'x','following',[('Someone Exampl','someone')])
                g.crossref(db)
            history = Path(tmp) / 'Pilot/history.sqlite3'
            history.parent.mkdir()
            with closing(sqlite3.connect(history)) as db, db:
                db.execute('CREATE TABLE history (platform, url, actor, at, text)')
                db.executemany('INSERT INTO history VALUES (?, ?, ?, ?, ?)', [
                    ('x', 'old', 'someone', '2026-12-01', 'Old post'),
                    ('x', 'new', 'someone', '2026-12-02', '<Latest post>'),
                    ('x', 'other', 'someoneelse', '2026-12-03', 'Wrong profile'),
                ])
            origin = 'https://private.example'
            with ThreadingHTTPServer(('127.0.0.1',0),view.handler(graph,lock,'owner',origin)) as server:
                t = Thread(target=server.serve_forever,daemon=True)
                t.start()
                try:
                    def call(method,path,headers=None,body=None):
                        with closing(HTTPConnection('127.0.0.1',server.server_port,timeout=4)) as c:
                            c.request(method,path,headers=headers or {},body=body)
                            r = c.getresponse()
                            return r.status,r.read().decode()
                    auth = {'Tailscale-User-Login':'owner'}
                    self.assertEqual(call('GET','/matching')[0],403)
                    status,html = call('GET','/matching?view=pending',auth)
                    self.assertEqual(status,200)
                    self.assertIn('X · You follow this account', html)
                    self.assertIn('Recent post', html)
                    self.assertIn('&lt;Latest post&gt;', html)
                    self.assertNotIn('Wrong profile', html)
                    token = re.search('name="token" value="([^"]+)"',html)[1]
                    body = urlencode(dict(token=token,platform='x',account='someone',contact='someone example',decision='confirm'))
                    headers = {**auth,'Content-Type':'application/x-www-form-urlencoded'}
                    self.assertEqual(call('POST','/matching',headers,body)[0],403)
                    headers['Origin'] = origin
                    self.assertTrue(view.take_lock(lock))
                    self.assertEqual(call('POST','/matching',headers,body)[0],409)
                    view.drop_lock(lock)
                    self.assertEqual(call('POST','/matching',headers,body)[0],303)
                    self.assertIn('Someone Exampl',call('GET','/matching?view=confirm',auth)[1])
                    with closing(g.connect(graph)) as db:
                        g.crossref(db)
                        self.assertEqual(db.execute('select tier from link').fetchone(),('id',))
                finally:
                    server.shutdown()
                    t.join()


NOW = '2026-12-01T00:00:00+00:00'


def seeded(tmp):
    """graph.db with two ranked people, three suggestions (one hostile bio), and a review file."""
    graph = Path(tmp) / 'graph.db'
    (Path(tmp) / 'Review').mkdir()
    (Path(tmp) / 'Review/relationship-review.json').write_text(json.dumps({'people': [
        {'id': 'r1', 'name': 'Jane Doe', 'first_contact': '2026-12-09', 'last_contact': '2026-12-10'},
        {'id': 'r2', 'name': 'Sam Lee', 'first_contact': '2026-11-30', 'last_contact': '2026-12-01'},
        {'id': 'r3', 'name': 'Old Timer', 'first_contact': '2020-01-01', 'last_contact': '2020-02-01'}]}))
    with closing(g.connect(graph)) as db:
        g.ingest_contacts(db, [('r1', 'Jane Doe'), ('r2', 'Sam Lee'), ('r3', 'Old Timer')], 'ranked')
        for who, plat, acct, bio, method in (
                ('jane doe', 'tiktok', 'janedoe', 'Potter <script>alert(1)</script>', 'same_username'),
                ('sam lee', 'x', 'samlee', 'hello', 'name_search'),
                ('jane doe', 'mastodon', 'jane@example.social', '', 'bio_link')):
            discovery.suggest(db, who, discovery.Candidate(plat, acct, acct, who.title(), bio), method, 'because <b>', NOW)
        g.crossref(db)
    return graph


class UndoSuggested(unittest.TestCase):
    def test_undo_of_a_confirmed_suggestion_removes_the_discovered_connection(self):
        with tempfile.TemporaryDirectory() as tmp, closing(g.connect(seeded(tmp))) as db:
            discovery.confirm(db, Path(tmp) / 'Pilot/watch-decisions.json', 'jane doe', 'tiktok', 'janedoe')
            self.assertEqual(db.execute("SELECT COUNT(*) FROM connection WHERE relation='discovered'").fetchone(), (1,))
            view.save(db, ('tiktok', 'janedoe', 'jane doe'), 'undo', '')
            self.assertEqual(db.execute("SELECT COUNT(*) FROM connection WHERE relation='discovered'").fetchone(), (0,))
            self.assertEqual(db.execute("SELECT COUNT(*) FROM link WHERE account='janedoe'").fetchone(), (0,))
            self.assertIn(('tiktok', 'janedoe'), [(s['platform'], s['account']) for s in discovery.pending(db)])  # back to suggested


class Discovery(unittest.TestCase):
    def test_bio_is_escaped(self):
        with tempfile.TemporaryDirectory() as tmp, closing(g.connect(seeded(tmp))) as db:
            html = view.page(db, section='suggested')
            self.assertNotIn('<script>', html)
            self.assertNotIn('<b>', html)
            self.assertIn('&lt;script&gt;', html)

    def test_suggested_tab_cards_and_counts(self):
        with tempfile.TemporaryDirectory() as tmp, closing(g.connect(seeded(tmp))) as db:
            html = view.page(db, 't', section='suggested')
            self.assertIn('Suggested accounts (3)', html)
            self.assertIn('https://www.tiktok.com/@janedoe', html)
            self.assertIn('https://example.social/@jane', html)
            self.assertIn('Confirm and watch', html)
            self.assertIn('Not them', html)
            self.assertIn('also adds the person to Watch', html)
            self.assertNotIn('does not turn on watching', html)
            self.assertLess(html.index('Suggested accounts'), html.index('Not yet connected'))
            self.assertLess(html.index('Not yet connected'), html.index('Needs review'))

    def test_suggested_tab_groups_cards_per_person_and_counts_unconnected(self):
        with tempfile.TemporaryDirectory() as tmp, closing(g.connect(seeded(tmp))) as db:
            people = view.unconnected_people(db, Path(tmp), frozenset())
            html = view.page(db, 't', section='suggested', people=people)
            self.assertIn('Not yet connected (3)', html)
            self.assertEqual(html.count('<h3>Jane Doe</h3>'), 1)
            self.assertEqual(html.count('<h3>Sam Lee</h3>'), 1)

    def test_nav_counts_unconnected_on_default_http_page(self):
        with tempfile.TemporaryDirectory() as tmp:
            seeded(tmp)

            def go(call, auth, origin):
                self.assertIn('Not yet connected (3)', call('GET', '/matching', auth)[1])
            self.run_server(tmp, go)

    def test_first_contact_and_email_name_in_matching(self):
        with tempfile.TemporaryDirectory() as tmp, closing(g.connect(seeded(tmp))) as db:
            root = Path(tmp)
            review = view.read_review(root)
            review['people'][0].update(first_contact_source='Email', email_name='Jane Example',
                                       first_contact_mailboxes=['work@example.org'])
            people = view.unconnected_people(db, root, frozenset(), review)
            for section in ('suggested', 'unconnected'):
                html = view.page(db, section=section, people=people, review=review)
                self.assertIn('<h3>Jane Example <small>(Jane Doe)</small></h3>', html)
                self.assertIn('First recorded contact 2026-12-09 via Email · work@example.org', html)
                self.assertIn('Jane Doe', html)
            review['people'][0].update(first_contact_source='iMessage', first_contact_mailboxes=[])
            html = view.page(db, section='suggested', review=review)
            self.assertIn('First recorded contact 2026-12-09 via iMessage</p>', html)
            review['people'][0]['first_contact_source'] = 'Beeper'
            html = view.page(db, section='suggested', review=review)
            self.assertIn('First recorded contact 2026-12-09 · Messaging service unavailable', html)

    def test_profile_urls(self):
        self.assertEqual(discovery.profile_url('tiktok', 'ada'), 'https://www.tiktok.com/@ada')
        self.assertEqual(discovery.profile_url('youtube', 'ada'), 'https://www.youtube.com/@ada')
        self.assertEqual(discovery.profile_url('youtube', 'UC' + 'a' * 20 + '_-'), 'https://www.youtube.com/channel/UC' + 'a' * 20 + '_-')
        self.assertEqual(discovery.profile_url('mastodon', 'ada@fosstodon.org'), 'https://fosstodon.org/@ada')
        self.assertIsNone(discovery.profile_url('mastodon', 'ada@evil.org/x'))
        self.assertEqual(discovery.profile_url('bluesky', 'did:plc:abc123'), 'https://bsky.app/profile/did:plc:abc123')
        self.assertEqual(discovery.profile_url('bluesky', 'ada.bsky.social'), 'https://bsky.app/profile/ada.bsky.social')
        self.assertIsNone(discovery.profile_url('tiktok', 'a b'))

    def test_not_connected_tab_lists_newest_first_with_suggestions(self):
        with tempfile.TemporaryDirectory() as tmp, closing(g.connect(seeded(tmp))) as db:
            people = view.unconnected_people(db, Path(tmp), frozenset())
            html = view.page(db, 't', section='unconnected', people=people)
            self.assertIn('Not yet connected (3)', html)
            self.assertLess(html.index('Jane Doe'), html.index('Sam Lee'))
            self.assertLess(html.index('Sam Lee'), html.index('Old Timer'))
            self.assertIn('2026-12-09', html)
            self.assertIn('Nothing found yet', html)
            self.assertIn('Confirm and watch', html)
            jane, sam, old = (html.index(f'<h3>{n}</h3>') for n in ('Jane Doe', 'Sam Lee', 'Old Timer'))
            self.assertTrue(jane < html.index('tiktok.com/@janedoe') < sam and jane < html.index('example.social/@jane') < sam)
            self.assertTrue(sam < html.index('x.com/samlee') < old)
            self.assertIn('Nothing found yet', html[old:])
            self.assertEqual(view.unconnected_people(db, Path(tmp), frozenset({'Sam Lee'}))[1]['name'], 'Old Timer')

    def test_missing_review_file_shows_notice(self):
        with tempfile.TemporaryDirectory() as tmp, closing(g.connect(Path(tmp) / 'graph.db')) as db:
            self.assertIsNone(view.unconnected_people(db, Path(tmp), frozenset()))
            self.assertIn('No people list yet', view.page(db, section='unconnected', people=None))

    def run_server(self, tmp, fn, self_names=frozenset()):
        graph, lock, origin = Path(tmp) / 'graph.db', Path(tmp) / 'Pilot/refresh.lock', 'https://private.example'
        (Path(tmp) / 'Pilot').mkdir(exist_ok=True)
        with ThreadingHTTPServer(('127.0.0.1', 0), view.handler(graph, lock, 'owner', origin, self_names)) as server:
            t = Thread(target=server.serve_forever, daemon=True)
            t.start()
            try:
                def call(method, path, headers=None, body=None, *, location=False):
                    with closing(HTTPConnection('127.0.0.1', server.server_port, timeout=4)) as c:
                        c.request(method, path, headers=headers or {}, body=body)
                        r = c.getresponse()
                        return r.status, r.getheader("Location") if location else r.read().decode()
                fn(call, {'Tailscale-User-Login': 'owner'}, origin)
            finally:
                server.shutdown()
                t.join()

    def test_dismiss_unconnected_person_returns_to_the_next_card(self):
        with tempfile.TemporaryDirectory() as tmp:
            seeded(tmp)

            def go(call, auth, origin):
                _, html = call('GET', '/matching?view=unconnected', auth)
                token = re.search('name="token" value="([^"]+)"', html)[1]
                self.assertIn('name="return_to" value="person-r2"', html)
                headers = {**auth, 'Content-Type': 'application/x-www-form-urlencoded', 'Origin': origin}
                body = urlencode(dict(token=token, action='dismiss_person', contact='jane doe',
                                      view='unconnected', return_to='person-r2'))
                status, location = call('POST', '/matching', headers, body, location=True)
                self.assertEqual(status, 303)
                self.assertEqual(location, '/matching?saved=1&view=unconnected#person-r2')
                _, after = call('GET', '/matching?view=unconnected', auth)
                self.assertIn('id="person-r2"', after)
                self.assertIn('name="return_to" value="person-r2"', after)  # last card falls back to previous
            self.run_server(tmp, go)

    def watch_seed(self, tmp):
        graph = seeded(tmp)
        review = Path(tmp) / 'Review/relationship-review.json'
        doc = json.loads(review.read_text())
        for person in doc['people']:
            person['direct_months'] = 6
            person['last_contact'] = datetime.now(timezone.utc).date().isoformat()
        review.write_text(json.dumps(doc))
        with closing(g.connect(graph)) as db:
            db.execute("INSERT INTO connection VALUES ('instagram','following','janedoe_ig','Jane Doe','jane doe','2026-12-01')")
            g.crossref(db)
        return graph

    def test_watch_candidates_tab_decides_only_when_you_choose(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.watch_seed(tmp)
            decisions = Path(tmp) / 'Pilot/watch-decisions.json'

            def go(call, auth, origin):
                _, html = call('GET', '/matching?view=watch', auth)
                self.assertIn('Watch candidates (1)', html)
                self.assertIn('Jane Doe', html)
                self.assertNotIn('Sam Lee', html)  # no linked network
                self.assertIn('https://www.instagram.com/janedoe_ig', html)
                self.assertFalse(decisions.exists())  # showing the list watches nobody
                token = re.search('name="token" value="([^"]+)"', html)[1]
                headers = {**auth, 'Content-Type': 'application/x-www-form-urlencoded', 'Origin': origin}
                bad = urlencode(dict(token=token, action='watch_decide', contact='nobody here', decision='watch', view='watch'))
                self.assertEqual(call('POST', '/matching', headers, bad)[0], 409)
                self.assertEqual(call('POST', '/matching', headers, urlencode(dict(token=token, action='watch_decide', contact='jane doe', decision='bogus', view='watch')))[0], 400)
                self.assertFalse(decisions.exists())
                ok = urlencode(dict(token=token, action='watch_decide', contact='jane doe', decision='watch', view='watch'))
                status, location = call('POST', '/matching', headers, ok, location=True)
                self.assertEqual((status, location), (303, '/matching?saved=1&view=watch'))
                self.assertEqual(json.loads(decisions.read_text()), {'r1': 'watch'})
                self.assertIn('Watch candidates (0)', call('GET', '/matching?view=watch', auth)[1])
            self.run_server(tmp, go)

    def test_dismiss_person_hides_all_suggestions_and_can_be_undone(self):
        with tempfile.TemporaryDirectory() as tmp:
            seeded(tmp)

            def go(call, auth, origin):
                _, html = call('GET', '/matching', auth)
                self.assertIn('Dismiss person', html)
                token = re.search('name="token" value="([^"]+)"', html)[1]
                headers = {**auth, 'Content-Type': 'application/x-www-form-urlencoded', 'Origin': origin}
                for action, count in [('dismiss_person', 1), ('restore_person', 3)]:
                    body = urlencode(dict(token=token, action=action, contact='jane doe', view='suggested'))
                    self.assertEqual(call('POST', '/matching', headers, body)[0], 303)
                    self.assertIn(f'Suggested accounts ({count})', call('GET', '/matching', auth)[1])
                    self.assertEqual('Jane Doe' in call('GET', '/matching?view=unconnected', auth)[1], count == 3)
                self.assertFalse((Path(tmp) / 'Pilot/watch-decisions.json').exists())
            self.run_server(tmp, go)

    def test_saved_service_exclusion_hides_legacy_audit_entries_immediately(self):
        import settings
        with tempfile.TemporaryDirectory() as tmp:
            seeded(tmp)
            root = Path(tmp)
            review = root / 'Review/relationship-review.json'
            doc = json.loads(review.read_text())
            doc['people'][0]['first_contact_source'] = 'sh-mattermost'
            review.write_text(json.dumps(doc))
            settings.save(root, {'beeper_exclusions': ['service:Mattermost']}, datetime.now(timezone.utc))

            def go(call, auth, origin):
                status, html = call('GET', '/matching?view=unconnected', auth)
                self.assertEqual(status, 200)
                self.assertIn('Not yet connected (2)', html)
                self.assertNotIn('Jane Doe', html)
                self.assertIn('Sam Lee', html)
                _, suggestions = call('GET', '/matching?view=suggested', auth)
                self.assertIn('Suggested accounts (1)', suggestions)
                self.assertEqual(json.loads(review.read_text()), doc)
            self.run_server(tmp, go)

    def test_calendar_only_contact_is_not_a_matching_candidate(self):
        with tempfile.TemporaryDirectory() as tmp:
            seeded(tmp)
            review = Path(tmp) / 'Review/relationship-review.json'
            doc = json.loads(review.read_text())
            person = doc['people'][0]
            del person['last_contact']
            person.update(meetings=2, direct_months=0)
            review.write_text(json.dumps(doc))

            def go(call, auth, origin):
                self.assertIn('Suggested accounts (1)', call('GET', '/matching', auth)[1])
                self.assertNotIn('Jane Doe', call('GET', '/matching?view=unconnected', auth)[1])
            self.run_server(tmp, go)

    def test_suggestion_confirm_over_http_sets_watch(self):
        with tempfile.TemporaryDirectory() as tmp:
            graph = seeded(tmp)

            def go(call, auth, origin):
                status, html = call('GET', '/matching', auth)
                self.assertEqual(status, 200)
                self.assertIn('aria-current="page">Suggested accounts', html)
                token = re.search('name="token" value="([^"]+)"', html)[1]
                body = urlencode(dict(token=token, action='suggest', platform='tiktok', account='janedoe',
                                      contact='jane doe', decision='confirm', display='Profile Name Jane', view='suggested'))
                headers = {**auth, 'Content-Type': 'application/x-www-form-urlencoded', 'Origin': origin}
                r = call('POST', '/matching', headers, body)
                self.assertEqual(r[0], 303)
                self.assertEqual(json.loads((Path(tmp) / 'Pilot/watch-decisions.json').read_text()), {'r1': 'watch'})
                with closing(g.connect(graph)) as db:
                    self.assertEqual(db.execute("select decision, display_name from identity_override where account='janedoe'").fetchone(), ('confirm', None))
                    self.assertEqual(g.display_names(db), {})   # the profile's name never renames the person
                self.assertEqual(call('GET', '/matching?view=unconnected', auth)[0], 200)
            self.run_server(tmp, go)

    def test_suggestion_reject_and_conflict_over_http(self):
        with tempfile.TemporaryDirectory() as tmp:
            graph = seeded(tmp)
            with closing(g.connect(graph)) as db, db:
                db.execute("INSERT INTO identity_override VALUES ('x','samlee','john roe','confirm','John Roe')")

            def go(call, auth, origin):
                token = re.search('name="token" value="([^"]+)"', call('GET', '/matching?view=unconnected', auth)[1])[1]
                headers = {**auth, 'Content-Type': 'application/x-www-form-urlencoded', 'Origin': origin}

                def post(**kw):
                    return call('POST', '/matching', headers, urlencode(dict(token=token, action='suggest', **kw)))
                self.assertEqual(post(platform='mastodon', account='jane@example.social', contact='jane doe', decision='reject')[0], 303)
                status, body = post(platform='x', account='samlee', contact='sam lee', decision='confirm')
                self.assertEqual(status, 409)
                self.assertIn('already confirmed for a different contact', body)
                self.assertEqual(post(platform='x', account='samlee', contact='sam lee', decision='bogus')[0], 400)
                self.assertFalse((Path(tmp) / 'Pilot/watch-decisions.json').exists())
            self.run_server(tmp, go)

    def test_suggestion_without_token_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            seeded(tmp)

            def go(call, auth, origin):
                headers = {**auth, 'Content-Type': 'application/x-www-form-urlencoded', 'Origin': origin}
                body = urlencode(dict(token='nope', action='suggest', platform='tiktok', account='janedoe',
                                      contact='jane doe', decision='confirm'))
                self.assertEqual(call('POST', '/matching', headers, body)[0], 403)
                self.assertFalse((Path(tmp) / 'Pilot/watch-decisions.json').exists())
            self.run_server(tmp, go)


class DismissEndpoint(unittest.TestCase):
    """The dashboard dismisses and restores posts through /matching/dismiss."""
    URL = 'https://x.com/ada/status/1'

    def test_owner_origin_token_lock_dismiss_and_restore(self):
        with tempfile.TemporaryDirectory() as tmp:
            graph, lock = Path(tmp)/'graph.db', Path(tmp)/'refresh.lock'
            (Path(tmp)/'Pilot').mkdir()
            with closing(g.connect(graph)):
                pass
            origin = 'https://private.example'
            with ThreadingHTTPServer(('127.0.0.1',0),view.handler(graph,lock,'owner',origin)) as server:
                t = Thread(target=server.serve_forever,daemon=True)
                t.start()
                try:
                    def call(method,headers=None,body=None):
                        with closing(HTTPConnection('127.0.0.1',server.server_port,timeout=4)) as c:
                            c.request(method,'/matching/dismiss',headers=headers or {},body=body)
                            r = c.getresponse()
                            kind, text = r.getheader('Content-Type'), r.read().decode()
                            return r.status, kind, json.loads(text) if kind == 'application/json' else text
                    auth = {'Tailscale-User-Login':'owner'}
                    self.assertEqual(call('GET')[0], 403)
                    status, kind, got = call('GET', auth)
                    self.assertEqual((status, kind, got['dismissed']), (200, 'application/json', []))   # no history database yet
                    token = got['token']
                    form = lambda **kw: urlencode({'token': token, 'action': 'dismiss', 'platform': 'x', 'url': self.URL, 'name': 'Ada Example', **kw})
                    headers = {**auth, 'Content-Type': 'application/x-www-form-urlencoded'}
                    self.assertEqual(call('POST', headers, form())[0], 403)                       # no Origin
                    headers['Origin'] = origin
                    self.assertEqual(call('POST', headers, form(token='wrong'))[:1], (403,))
                    self.assertEqual(call('POST', headers, form(url='javascript:alert(1)'))[0], 400)
                    self.assertEqual(call('POST', headers, form(action='delete'))[0], 400)
                    self.assertTrue(view.take_lock(lock))
                    status, _, got = call('POST', headers, form())
                    self.assertEqual((status, got['error']), (409, 'A refresh is running. Try again in a few minutes.'))
                    view.drop_lock(lock)
                    self.assertEqual(call('POST', headers, form())[::2], (200, {'ok': True}))
                    self.assertEqual(call('GET', auth)[2]['dismissed'], [['x', self.URL]])
                    with closing(HTTPConnection('127.0.0.1', server.server_port, timeout=4)) as c:   # as tailscale serve forwards it
                        c.request('GET', '/dismiss', headers=auth)
                        self.assertEqual(json.loads(c.getresponse().read())['dismissed'], [['x', self.URL]])
                    self.assertEqual(oct((Path(tmp)/'Pilot/history.sqlite3').stat().st_mode & 0o777), '0o600')
                    self.assertEqual(call('POST', headers, form(action='restore'))[0], 200)
                    self.assertEqual(call('GET', auth)[2]['dismissed'], [])
                finally:
                    server.shutdown()
                    t.join()


class PersonActions(unittest.TestCase):
    """Dismiss all (a batch of posts) and Snooze (a person) from the dashboard's person headers."""
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name)
        (self.data/'Pilot').mkdir()
        with closing(g.connect(self.data/'graph.db')):
            pass
        self.origin = 'https://private.example'
        self.lock = self.data/'Pilot/refresh.lock'
        server = ThreadingHTTPServer(('127.0.0.1',0),view.handler(self.data/'graph.db',self.lock,'owner',self.origin))
        Thread(target=server.serve_forever,daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.port = server.server_port
        self.token = self.call('GET', '/matching/snooze')[1]['token']

    def call(self, method, path, **form):
        headers = {'Tailscale-User-Login': 'owner'}
        body = None
        if method == 'POST':
            headers.update({'Origin': self.origin, 'Content-Type': 'application/x-www-form-urlencoded'})
            body = urlencode({'token': self.token, **form})
        with closing(HTTPConnection('127.0.0.1', self.port, timeout=4)) as c:
            c.request(method, path, headers=headers, body=body)
            r = c.getresponse()
            return r.status, json.loads(r.read())

    def test_dismiss_all_saves_every_post_in_one_request(self):
        posts = [['x', 'https://x.com/ada/status/1', 'Ada Example'], ['x', 'https://x.com/ada/status/2', 'Ada Example']]
        self.assertEqual(self.call('POST', '/matching/dismiss', action='dismiss', posts=json.dumps(posts)), (200, {'ok': True}))
        self.assertEqual(sorted(self.call('GET', '/matching/dismiss')[1]['dismissed']), [p[:2] for p in posts])
        bad = posts + [['x', 'javascript:alert(1)', 'Ada Example']]
        self.assertEqual(self.call('POST', '/matching/dismiss', action='restore', posts=json.dumps(bad))[0], 400)
        self.assertEqual(len(self.call('GET', '/matching/dismiss')[1]['dismissed']), 2, 'a bad batch changes nothing')
        self.assertEqual(self.call('POST', '/matching/dismiss', action='restore', posts=json.dumps(posts))[0], 200)
        self.assertEqual(self.call('GET', '/matching/dismiss')[1]['dismissed'], [])
        many = [['x', f'https://x.com/ada/status/{n}', 'Ada'] for n in range(201)]
        self.assertEqual(self.call('POST', '/matching/dismiss', action='dismiss', posts=json.dumps(many))[0], 400)

    def test_snooze_lists_until_unsnoozed(self):
        self.assertEqual(self.call('GET', '/matching/snooze')[1]['snoozed'], [])
        status, got = self.call('POST', '/matching/snooze', action='snooze', person='ada example', name='Ada Example', days='14')
        self.assertEqual(status, 200)
        until = datetime.fromisoformat(got['until'])
        self.assertAlmostEqual((until - datetime.now(timezone.utc)).total_seconds(), 14 * 86400, delta=60)
        self.assertEqual(self.call('GET', '/matching/snooze')[1]['snoozed'], [['ada example', got['until']]])
        with closing(HTTPConnection('127.0.0.1', self.port, timeout=4)) as c:   # as tailscale serve forwards it
            c.request('GET', '/snooze', headers={'Tailscale-User-Login': 'owner'})
            self.assertEqual(len(json.loads(c.getresponse().read())['snoozed']), 1)
        self.assertEqual(self.call('POST', '/matching/snooze', action='unsnooze', person='ada example')[0], 200)
        self.assertEqual(self.call('GET', '/matching/snooze')[1]['snoozed'], [])

    def test_snooze_refuses_bad_requests_and_waits_for_a_refresh(self):
        for form in (dict(action='snooze', person='ada example', name='Ada', days='3'), dict(action='mute', person='ada example'),
                     dict(action='snooze', person='', name='Ada', days='7'), dict(action='snooze', person='ada', name='Ada', days='x')):
            self.assertEqual(self.call('POST', '/matching/snooze', **form)[0], 400, form)
        self.assertEqual(self.call('POST', '/matching/snooze', action='snooze', person='ada', name='Ada', days='7', token='wrong')[0], 403)
        self.assertTrue(view.take_lock(self.lock))
        status, got = self.call('POST', '/matching/snooze', action='snooze', person='ada', name='Ada', days='7')
        self.assertEqual((status, got['error']), (409, 'A refresh is running. Try again in a few minutes.'))
        view.drop_lock(self.lock)
        self.assertEqual(self.call('GET', '/matching/snooze')[1]['snoozed'], [])


class RefreshNow(unittest.TestCase):
    """The dashboard's Refresh now button asks the listener to start its configured command."""
    def serve(self, tmp, command=None):
        data = Path(tmp)
        (data/'Pilot').mkdir(exist_ok=True)
        with closing(g.connect(data/'graph.db')):
            pass
        server = ThreadingHTTPServer(('127.0.0.1',0),view.handler(data/'graph.db',data/'Pilot/refresh.lock','owner','https://private.example',
                                                                   refresh_command=command))
        Thread(target=server.serve_forever,daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        def call(method, token=None, origin='https://private.example', path='/matching/refresh'):
            headers = {'Tailscale-User-Login':'owner'}
            body = None
            if method == 'POST':
                headers.update({'Origin': origin, 'Content-Type': 'application/x-www-form-urlencoded'})
                body = urlencode({'token': token or ''})
            with closing(HTTPConnection('127.0.0.1',server.server_port,timeout=4)) as c:
                c.request(method,path,headers=headers,body=body)
                r = c.getresponse()
                text = r.read().decode()
                return r.status, json.loads(text) if r.getheader('Content-Type') == 'application/json' else text
        return call

    def test_without_a_command_there_is_nothing_to_press(self):
        with tempfile.TemporaryDirectory() as tmp:
            call = self.serve(tmp)
            status, got = call('GET')
            self.assertEqual((status, got['configured'], got['running']), (200, False, False))
            self.assertEqual(call('POST', got['token'])[0], 404)

    def test_one_press_starts_one_refresh_and_a_running_one_refuses_another(self):
        import sys, time
        with tempfile.TemporaryDirectory() as tmp:
            marker = Path(tmp)/'marker'
            code = f"import pathlib, time; pathlib.Path({str(marker)!r}).write_text('ran'); time.sleep(3)"
            call = self.serve(tmp, f'{sys.executable} -c "{code}"')
            status, got = call('GET')
            self.assertEqual((status, got['configured'], got['running'], got['last']), (200, True, False, None))
            token = got['token']
            self.assertEqual(call('POST', 'wrong')[0], 403)
            self.assertEqual(call('POST', token, origin='https://elsewhere.example')[0], 403)
            self.assertFalse(marker.exists())
            status, got = call('POST', token, path='/refresh')            # as tailscale serve forwards it
            self.assertEqual((status, got['running']), (202, True))
            for _ in range(50):
                if marker.exists():
                    break
                time.sleep(.1)
            self.assertEqual(marker.read_text(), 'ran')
            status, got = call('POST', token)
            self.assertEqual((status, got['error']), (409, 'A refresh is already running.'))
            state = call('GET')[1]
            self.assertTrue(state['running'])
            self.assertIsNotNone(state['since'])

    def test_a_refresh_holding_the_lock_refuses_a_press(self):
        import sys
        with tempfile.TemporaryDirectory() as tmp:
            marker = Path(tmp)/'marker'
            call = self.serve(tmp, f'{sys.executable} -c "open({str(marker)!r}, \'w\')"')
            self.assertTrue(view.take_lock(Path(tmp)/'Pilot/refresh.lock'))
            state = call('GET')[1]
            self.assertTrue(state['running'])
            self.assertEqual(call('POST', state['token'])[0], 409)
            self.assertFalse(marker.exists())


class SettingsTab(unittest.TestCase):
    """Matching → Settings: form, review, save, undo, races and escaping, under Matching's owner/origin/token rules."""
    def test_exclusion_checkboxes_include_own_addresses_and_saved_selectors(self):
        import settings, settings_view
        values = settings.validate({'own_addresses': ['subs@example.org'],
                                    'beeper_exclusions': ['service:Discord', 'account:gvoice-line'],
                                    'email_exclusions': ['subs@example.org']})
        texts = {key: settings.to_text(field, values[key]) for key, field in settings.FIELDS.items()}
        html = settings_view.form(texts, {}, 't', '/matching')
        for key, value in [('beeper_exclusions', 'service:Discord'), ('beeper_exclusions', 'account:gvoice-line'),
                           ('email_exclusions', 'subs@example.org')]:
            self.assertIn(f'type="checkbox" name="{key}" value="{value}" checked', html)

    def test_review_save_undo_and_refusals(self):
        import html as htmllib
        import settings, settings_view
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            graph, lock = data/'graph.db', data/'refresh.lock'
            with closing(g.connect(graph)):
                pass
            origin = 'https://private.example'
            with ThreadingHTTPServer(('127.0.0.1',0),view.handler(graph,lock,'owner',origin)) as server:
                t = Thread(target=server.serve_forever,daemon=True)
                t.start()
                try:
                    def call(method, path='/matching?view=settings', body=None, headers=None):
                        with closing(HTTPConnection('127.0.0.1',server.server_port,timeout=4)) as c:
                            c.request(method, path, headers=headers or {}, body=body)
                            r = c.getresponse()
                            return r.status, r.read().decode(), r.getheader('Location')
                    auth = {'Tailscale-User-Login':'owner'}
                    post_headers = {**auth, 'Content-Type':'application/x-www-form-urlencoded', 'Origin': origin}
                    status, page, _ = call('GET', headers=auth)
                    self.assertEqual(status, 200)
                    for f in settings.FIELDS.values():
                        attr = 'aria-labelledby' if f.key in settings_view.CHECKBOX_LISTS else 'for'
                        self.assertIn(f'{attr}="{f.key}"', page)
                    self.assertIn('Review changes', page)
                    self.assertIn('No changes yet.', page)
                    token = re.search('name="token" value="([^"]+)"', page)[1]
                    texts = settings_view.current_texts(data)[0]
                    post = lambda **kw: call('POST', '/matching', urlencode({'token': token, **kw}), post_headers)

                    self.assertEqual(call('POST', '/matching', urlencode({'token': token, 'action': 'settings_review', **texts}),
                                          {**auth, 'Content-Type':'application/x-www-form-urlencoded'})[0], 403)          # no Origin
                    self.assertEqual(post(**{**texts, 'action': 'settings_review', 'token': 'wrong'})[0], 403)

                    status, page, _ = post(action='settings_review', **{**texts, 'dismiss_days': '0'})
                    self.assertEqual(status, 400)
                    self.assertIn('must be between 1 and 365', page)
                    self.assertEqual(settings.version(data), 'none')                                                      # nothing saved

                    status, page, _ = post(action='settings_review', **texts)
                    self.assertIn('Nothing changed.', page)

                    checkbox_fields = [(key, value) for key, value in texts.items() if key not in settings_view.CHECKBOX_LISTS]
                    checkbox_fields += [('token', token), ('action', 'settings_review'),
                                        ('beeper_exclusions', 'service:Discord'), ('beeper_exclusions', 'account:gvoice-line'),
                                        ('email_exclusions', 'subs@example.org')]
                    status, page, _ = call('POST', '/matching', urlencode(checkbox_fields), post_headers)
                    self.assertEqual(status, 200)
                    values = json.loads(htmllib.unescape(re.search(r'name="values" value="([^"]+)"', page)[1]))
                    self.assertEqual(values['beeper_exclusions'], ['service:Discord', 'account:gvoice-line'])
                    self.assertEqual(values['email_exclusions'], ['subs@example.org'])


                    status, page, _ = post(action='settings_review', **{**texts, 'dismiss_days': '14', 'bluesky_actor': '<script>alert(1)</script>'})
                    self.assertEqual(status, 200)
                    self.assertNotIn('<script>alert(1)', page)
                    self.assertIn('&lt;script&gt;alert(1)&lt;/script&gt;', page)
                    self.assertIn('<td>30</td><td>14</td>', page)
                    values = htmllib.unescape(re.search('name="values" value="([^"]+)"', page)[1])
                    base = re.search('name="base" value="([^"]+)"', page)[1]
                    self.assertEqual(settings.version(data), 'none')                                                      # review saves nothing

                    status, _, location = post(action='settings_save', values=values, base=base)
                    self.assertEqual((status, location), (303, '/matching?saved=1&view=settings'))
                    self.assertEqual(settings.load(data)['dismiss_days'], 14)
                    status, page, _ = call('GET', '/matching?view=settings&saved=1', headers=auth)
                    self.assertIn('value="14"', page)
                    self.assertIn('Dismissed posts kept, Bluesky account', page)                                         # recent changes

                    self.assertEqual(post(action='settings_save', values=values, base=base)[:2], (409, 'Settings changed meanwhile; review again.'))
                    self.assertEqual(post(action='settings_undo')[0], 303)
                    self.assertEqual(settings.load(data)['dismiss_days'], 30)
                finally:
                    server.shutdown()
                    t.join()

    def test_self_names_come_from_settings_at_each_request(self):
        import settings
        from datetime import datetime as dt, timezone as tz
        with tempfile.TemporaryDirectory() as tmp:
            graph = seeded(tmp)
            handler = view.handler(graph, Path(tmp)/'lock', 'owner', 'https://private.example')
            names = lambda: handler.matching_settings(None)[0]
            self.assertEqual(names(), frozenset())
            settings.save(Path(tmp), {'self_names': ['Jane Doe']}, dt(2026, 12, 17, tzinfo=tz.utc))
            self.assertEqual(names(), frozenset({'Jane Doe'}))
            (Path(tmp)/'Settings/settings.json').write_text('{broken')
            self.assertEqual(handler.matching_settings(None), (frozenset(), (), 'The settings file is invalid. Fix it under Settings.', 45))
            fixed = view.handler(graph, Path(tmp)/'lock', 'owner', 'https://private.example', frozenset({'Flag Name'}))
            self.assertEqual(fixed.matching_settings(None)[0], frozenset({'Flag Name'}))


class SettingsBrokenFile(unittest.TestCase):
    def test_a_broken_file_is_shown_with_its_problems_and_can_be_fixed(self):
        import settings, settings_view
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            (data/'Settings').mkdir()
            (data/'Settings/settings.json').write_text(json.dumps({'schema_version': 1, 'values': {'dismiss_days': 0, 'bogus': 1}}))
            texts, errors = settings_view.current_texts(data)
            self.assertEqual((texts['dismiss_days'], set(errors)), ('0', {'dismiss_days', 'bogus'}))
            page = settings_view.form(texts, errors, 't', '/matching')
            self.assertIn('2 settings need attention.', page)
            self.assertIn('<li>bogus: not a Last Watch setting</li>', page)
            values, problems = settings_view.parse({**texts, 'dismiss_days': '30'})
            self.assertEqual(problems, {})
            html = settings_view.review({'dismiss_days': [None, 30]}, values, settings.version(data), 't', '/matching')
            self.assertIn('<td>(invalid)</td><td>30</td>', html)


class Looks(unittest.TestCase):
    """Matching wears the Classic or Newspaper look and the text size picked on the feed (cookies), without script."""
    setUp, call = PersonActions.setUp, PersonActions.call

    def get(self, path, cookie=None):
        headers = {'Tailscale-User-Login': 'owner', **({'Cookie': cookie} if cookie else {})}
        with closing(HTTPConnection('127.0.0.1', self.port, timeout=4)) as c:
            c.request('GET', path, headers=headers)
            r = c.getresponse()
            return r.status, r.getheader('Set-Cookie') and r.msg.get_all('Set-Cookie'), r.read().decode()

    def test_the_page_renders_the_look_it_is_given(self):
        with closing(sqlite3.connect(':memory:')) as db:
            db.executescript(g.SCHEMA)
            html = view.page(db, section='names', look=('paper', '3'))
        self.assertIn('<html lang="en" class="text-3">', html)
        self.assertIn('<body class="paper-edition">', html)
        self.assertIn('href="?view=names&amp;edition=paper" aria-current="page">Newspaper</a>', html)
        self.assertIn('<h1>Matching</h1>', html)
        self.assertIn('.paper-edition .paper-masthead~h1{display:none}', html)                # shared styles, not a copy
        self.assertIn('body{font:1rem system-ui', html)

    def test_the_saved_cookie_picks_the_look_and_a_forged_one_means_the_default(self):
        status, cookies, html = self.get('/matching?view=names', 'lw-edition=paper; lw-text=2')
        self.assertEqual((status, cookies), (200, None))
        self.assertIn('<body class="paper-edition">', html)
        self.assertIn('class="text-2"', html)
        _, _, html = self.get('/?view=names', 'lw-edition="<script>"; lw-text=9')              # as tailscale serve forwards it
        self.assertIn('<body class="">', html)
        self.assertIn('class="text-1"', html)
        self.assertNotIn('<script', html)

    def test_its_own_switch_remembers_the_choice_for_the_feed_too(self):
        status, cookies, html = self.get('/matching?view=settings&edition=paper&text=4', 'lw-edition=classic')
        self.assertEqual(status, 200)
        self.assertEqual(sorted(c.split(';')[0] for c in cookies), ['lw-edition=paper', 'lw-text=4'])
        self.assertIn('<body class="paper-edition">', html)
        self.assertIn('href="?view=settings&amp;text=4" aria-disabled="true"', html)
