import json
import re
import sys
import tempfile
import unittest
from contextlib import closing
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.parse import urlencode

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import contacts_refresh as cr
import corrections
import graph_store as g
import matching_view as view


class CorrectionTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        (self.dir / 'Review').mkdir()
        (self.dir / 'Pilot').mkdir()
        self.graph = self.dir / 'graph.db'
        self.review = self.dir / 'Review/relationship-review.json'
        self.review.write_text(json.dumps({'people': [{'id': 'a', 'name': 'Roderick Fennimore'}, {'id': 'b', 'name': 'Ada Example'}]}))
        self.db = g.connect(self.graph)
        g.ingest_contacts(self.db, [('1', 'Roderick Fennimore'), ('2', 'Ada Example')], 'beeper-all')
        g.ingest_contacts(self.db, [('a', 'Roderick Fennimore')], 'ranked')
        g.ingest_connections(self.db, 'linkedin', 'connection', [('Roderick Fenimore', 'rod')])
        self.db.execute("INSERT INTO identity_override VALUES ('linkedin','rod','roderick fennimore','confirm','Roderick Fenimore')")
        self.db.commit()

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def test_correction_renames_every_source_keeps_decisions_and_updates_review(self):
        changed = corrections.apply(self.db, 'Roderick Fennimore', 'Roderick Fenimore', self.review)
        self.assertEqual(changed, 1)
        self.assertEqual(self.db.execute("SELECT count(*) FROM contact WHERE name='Roderick Fenimore'").fetchone(), (2,))
        self.assertEqual(self.db.execute("SELECT count(*) FROM contact WHERE norm='roderick fennimore'").fetchone(), (0,))
        self.assertEqual(self.db.execute('SELECT contact_norm FROM identity_override').fetchall(), [('roderick fenimore',)])
        self.assertEqual(self.db.execute("SELECT tier FROM link WHERE account='rod'").fetchall().count(('id',)), 2)
        self.assertEqual([p['name'] for p in json.loads(self.review.read_text())['people']], ['Roderick Fenimore', 'Ada Example'])
        self.assertEqual(corrections.listing(self.db), [('roderick fennimore', 'Roderick Fenimore', 0, 'Roderick Fennimore')])

    def test_correction_moves_suggestions_and_lookups_to_the_new_name(self):
        self.db.execute("INSERT INTO suggestion VALUES ('x','rodm','roderick fennimore','@rodm','Rod','', 'name_search','e','2026-12-01')")
        self.db.execute("INSERT INTO lookup VALUES ('x','roderick fennimore','2026-12-01','suggested')")
        self.db.commit()
        corrections.apply(self.db, 'Roderick Fennimore', 'Roderick Fenimore', self.review)
        self.assertEqual(self.db.execute('SELECT contact_norm FROM suggestion').fetchall(), [('roderick fenimore',)])
        self.assertEqual(self.db.execute('SELECT contact_norm FROM lookup').fetchall(), [('roderick fenimore',)])

    def test_correction_survives_a_rebuild_that_restores_the_old_spelling(self):
        corrections.apply(self.db, 'Roderick Fennimore', 'Roderick Fenimore', self.review)
        self.db.close()
        index = self.dir / 'index.db'
        import sqlite3
        with closing(sqlite3.connect(index)) as b, b:
            b.execute('CREATE TABLE participants (account_id, room_id, id, full_name, is_self)')
            b.executemany('INSERT INTO participants VALUES (?,?,?,?,?)',
                          [('a', 'r', '1', 'Roderick Fennimore', 0), ('a', 'r', '2', 'Ada Example', 0)])
        cr.run(self.graph, index, self.dir / 'Pilot/refresh.lock', self.review)
        self.db = g.connect(self.graph)
        self.assertEqual(self.db.execute("SELECT name FROM contact WHERE id='1'").fetchone(), ('Roderick Fenimore',))

    def test_refuses_unknown_merging_duplicate_and_one_word_corrections(self):
        with self.assertRaisesRegex(ValueError, 'No contact named'):
            corrections.apply(self.db, 'Nobody Here', 'Somebody Else')
        with self.assertRaisesRegex(ValueError, 'merge two people'):
            corrections.apply(self.db, 'Roderick Fennimore', 'Ada Example')
        with self.assertRaisesRegex(ValueError, 'at least two words'):
            corrections.apply(self.db, 'Roderick Fennimore', 'Roderick')
        with self.assertRaisesRegex(ValueError, 'nothing to correct'):
            corrections.apply(self.db, 'Roderick Fennimore', 'roderick  fennimore')
        corrections.apply(self.db, 'Roderick Fennimore', 'Roderick Fenimore')
        with self.assertRaisesRegex(ValueError, 'No contact named'):
            corrections.apply(self.db, 'Roderick Fennimore', 'Roderick McLane')
        self.assertEqual(corrections.listing(self.db), [('roderick fennimore', 'Roderick Fenimore', 0, 'Roderick Fennimore')])

    def test_graph_created_before_the_old_spelling_column_is_migrated_in_place(self):
        import sqlite3
        old = self.dir / 'old.db'
        with closing(sqlite3.connect(old)) as raw, raw:
            raw.execute('CREATE TABLE contact_correction (from_norm TEXT PRIMARY KEY, name TEXT NOT NULL)')
            raw.execute("INSERT INTO contact_correction VALUES ('roderick fennimore','Roderick Fenimore')")
        with closing(g.connect(old)) as migrated:
            self.assertEqual(corrections.listing(migrated), [('roderick fennimore', 'Roderick Fenimore', 0, 'roderick fennimore')])

    def test_remove_stops_future_application(self):
        corrections.apply(self.db, 'Roderick Fennimore', 'Roderick Fenimore')
        corrections.remove(self.db, 'roderick fennimore')
        self.assertEqual(corrections.listing(self.db), [])
        with self.assertRaisesRegex(ValueError, 'no longer exists'):
            corrections.remove(self.db, 'roderick fennimore')

    def test_matching_tab_saves_and_removes_a_correction_over_http(self):
        self.db.close()
        origin = 'https://private.example'
        with ThreadingHTTPServer(('127.0.0.1', 0), view.handler(self.graph, self.dir / 'Pilot/refresh.lock', 'owner', origin)) as server:
            t = Thread(target=server.serve_forever, daemon=True)
            t.start()
            try:
                def call(method, path, body=None, extra=None):
                    headers = {'Tailscale-User-Login': 'owner', **(extra or {})}
                    with closing(HTTPConnection('127.0.0.1', server.server_port, timeout=4)) as c:
                        c.request(method, path, headers=headers, body=body)
                        r = c.getresponse()
                        return r.status, r.read().decode()
                post = {'Origin': origin, 'Content-Type': 'application/x-www-form-urlencoded'}
                status, html = call('GET', '/matching?view=names')
                self.assertEqual(status, 200)
                self.assertIn('Name corrections (0)', html)
                self.assertIn('Roderick Fennimore', html)
                token = re.search('name="token" value="([^"]+)"', html)[1]
                form = urlencode(dict(token=token, view='names', action='correct', wrong='Roderick Fennimore', right='Roderick Fenimore'))
                self.assertEqual(call('POST', '/matching', form, post)[0], 303)
                status, html = call('GET', '/matching?view=names&saved=1')
                self.assertIn('Name corrections (1)', html)
                self.assertIn('Roderick Fenimore', html)
                self.assertNotIn('Roderick Fennimore', html.split('<datalist')[1].split('</datalist>')[0])
                self.assertEqual([p['name'] for p in json.loads(self.review.read_text())['people']], ['Roderick Fenimore', 'Ada Example'])
                bad = urlencode(dict(token=token, view='names', action='correct', wrong='Ada Example', right='Roderick Fenimore'))
                self.assertEqual(call('POST', '/matching', bad, post)[0], 409)
                self.assertEqual(call('POST', '/matching', urlencode(dict(token=token, action='correct', wrong='x')), post)[0], 400)
                gone = urlencode(dict(token=token, view='names', action='remove', **{'from': 'roderick fennimore'}))
                self.assertEqual(call('POST', '/matching', gone, post)[0], 303)
                self.assertIn('Name corrections (0)', call('GET', '/matching?view=names')[1])
            finally:
                server.shutdown()
                t.join()
        self.db = g.connect(self.graph)


if __name__ == '__main__':
    unittest.main()
