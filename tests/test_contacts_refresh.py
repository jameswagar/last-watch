import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import contacts_refresh as cr
import graph_store as g


def beeper(path, rows):
    with closing(sqlite3.connect(path)) as db:
        db.execute('CREATE TABLE accounts (accountID, platformName)')
        db.execute('CREATE TABLE participants (account_id, room_id, id, full_name, is_self)')
        db.executemany('INSERT INTO participants VALUES (?,?,?,?,?)', rows)
        db.commit()


class ContactsRefreshTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.graph, self.index, self.lock = self.dir/'graph.db', self.dir/'index.db', self.dir/'refresh.lock'
        beeper(self.index, [('a', 'r1', '@1:x', 'Roderick Fennimore', 0), ('a', 'r2', '@1:x', 'Roderick Fennimore', 0),
                            ('a', 'r1', '@2:x', 'Ada Example', 0), ('a', 'r1', '@me:x', 'Sam Owner', 1),
                            ('a', 'r1', '@3:x', 'Cher', 0)])
        with closing(g.connect(self.graph)) as db:
            g.ingest_contacts(db, [('keep', 'Audit Person')], 'ranked')
            g.ingest_connections(db, 'linkedin', 'connection', [('Roderick Fenimore', 'rod')])
        self.assertEqual(cr.run(self.graph, self.index, self.lock)['added'], 2)

    def tearDown(self):
        self.tmp.cleanup()

    def names(self):
        with closing(g.connect(self.graph)) as db:
            return dict(db.execute("SELECT id,name FROM contact WHERE source='beeper-all'"))

    def test_excludes_discord_and_only_the_selected_google_voice_account(self):
        path = self.dir / 'excluded.db'
        beeper(path, [('discordgo.123', 'r1', 'd', 'Discord Person', 0),
                      ('sh-discord-ftf', 'r2', 'f', 'Other Discord', 0),
                      ('sh-gvoice-29', 'r3', 'g', 'Excluded Voice', 0),
                      ('sh-gvoice-58', 'r4', 'h', 'Included Voice', 0)])
        contacts = cr.read_beeper(path, ['service:Discord', 'account:sh-gvoice-29'])
        self.assertEqual(contacts, {'h': 'Included Voice'})

    def test_builds_from_beeper_and_keeps_other_sources(self):
        self.assertEqual(self.names(), {'@1:x': 'Roderick Fennimore', '@2:x': 'Ada Example'})
        with closing(g.connect(self.graph)) as db:
            self.assertEqual(db.execute("SELECT name FROM contact WHERE source='ranked'").fetchall(), [('Audit Person',)])

    def test_upstream_rename_flows_through_and_keeps_confirmed_identity(self):
        with closing(g.connect(self.graph)) as db, db:
            db.execute("INSERT INTO identity_override VALUES ('linkedin','rod','roderick fennimore','confirm','Roderick Fenimore')")
        with closing(sqlite3.connect(self.index)) as db, db:
            db.execute("UPDATE participants SET full_name='Roderick Fenimore' WHERE id='@1:x'")
        stats = cr.run(self.graph, self.index, self.lock)
        self.assertEqual(stats['renamed'], [('Roderick Fennimore', 'Roderick Fenimore')])
        self.assertEqual(self.names()['@1:x'], 'Roderick Fenimore')
        with closing(g.connect(self.graph)) as db:
            self.assertEqual(db.execute('SELECT contact_norm FROM identity_override').fetchall(), [('roderick fenimore',)])
            self.assertEqual(db.execute("SELECT tier FROM link WHERE account='rod'").fetchall(), [('id',)])

    def test_upstream_rename_moves_suggestions_and_lookups(self):
        with closing(g.connect(self.graph)) as db, db:
            db.execute("INSERT INTO suggestion VALUES ('x','rodm','roderick fennimore','@rodm','Rod','', 'name_search','e','2026-12-01')")
            db.execute("INSERT INTO lookup VALUES ('x','roderick fennimore','2026-12-01','suggested')")
        with closing(sqlite3.connect(self.index)) as db, db:
            db.execute("UPDATE participants SET full_name='Roderick Fenimore' WHERE id='@1:x'")
        cr.run(self.graph, self.index, self.lock)
        with closing(g.connect(self.graph)) as db:
            self.assertEqual(db.execute('SELECT contact_norm FROM suggestion').fetchall(), [('roderick fenimore',)])
            self.assertEqual(db.execute('SELECT contact_norm FROM lookup').fetchall(), [('roderick fenimore',)])

    def test_correction_persists_until_removed_even_after_upstream_is_fixed(self):
        with closing(g.connect(self.graph)) as db, db:
            db.execute("INSERT INTO contact_correction (from_norm, name) VALUES ('roderick fennimore','Roderick Fenimore')")
        stats = cr.run(self.graph, self.index, self.lock)
        self.assertEqual(self.names()['@1:x'], 'Roderick Fenimore')
        self.assertEqual(stats['unneeded_corrections'], [])
        with closing(sqlite3.connect(self.index)) as db, db:
            db.execute("UPDATE participants SET full_name='Roderick Fenimore' WHERE id='@1:x'")
        stats = cr.run(self.graph, self.index, self.lock)
        self.assertEqual(stats['unneeded_corrections'], ['roderick fennimore'])
        with closing(g.connect(self.graph)) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM contact_correction').fetchone(), (1,))

    def test_confirmed_identity_whose_contact_disappears_is_reported_not_deleted(self):
        with closing(g.connect(self.graph)) as db, db:
            db.execute("INSERT INTO identity_override VALUES ('linkedin','rod','roderick fennimore','confirm',NULL)")
        with closing(sqlite3.connect(self.index)) as db, db:
            db.execute("DELETE FROM participants WHERE id='@1:x'")
        stats = cr.run(self.graph, self.index, self.lock, min_ratio=0)
        self.assertEqual(stats['orphaned'], [('linkedin', 'rod', 'roderick fennimore')])
        with closing(g.connect(self.graph)) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM identity_override').fetchone(), (1,))

    def test_refuses_implausible_shrink_and_leaves_graph_unchanged(self):
        before = self.names()
        with closing(sqlite3.connect(self.index)) as db, db:
            db.execute("DELETE FROM participants WHERE id='@2:x'")
        with self.assertRaisesRegex(SystemExit, 'shrank'):
            cr.run(self.graph, self.index, self.lock)
        self.assertEqual(self.names(), before)
        self.assertFalse(self.lock.exists())

    def test_fails_loudly_when_refresh_holds_lock(self):
        import refresh
        self.assertTrue(refresh.take_lock(self.lock))
        with self.assertRaisesRegex(SystemExit, 'refresh is running'):
            cr.run(self.graph, self.index, self.lock)

    def test_missing_index_fails_before_touching_graph(self):
        before = self.names()
        with self.assertRaises(SystemExit):
            cr.run(self.graph, self.dir/'missing.db', self.lock)
        self.assertEqual(self.names(), before)


if __name__ == '__main__':
    unittest.main()


class ContactsSettings(unittest.TestCase):
    def test_beeper_index_comes_from_settings_or_is_required(self):
        import io, settings, tempfile
        from contextlib import redirect_stderr
        from datetime import datetime, timezone
        from unittest.mock import patch
        import contacts_refresh
        with tempfile.TemporaryDirectory() as d, tempfile.NamedTemporaryFile() as beeper:
            with self.assertRaises(SystemExit), redirect_stderr(io.StringIO()):
                contacts_refresh.main(['--data', d])
            settings.save(Path(d), {'beeper_index': beeper.name}, datetime(2026, 12, 17, tzinfo=timezone.utc))
            seen = []
            with patch.object(contacts_refresh, 'run', lambda graph, index, *rest, **kwargs: (seen.append(index), {'contacts': 0, 'added': 0, 'removed': 0, 'renamed': [],
                                                                                                    'review_names_updated': 0, 'orphaned': []})[1]):
                with redirect_stderr(io.StringIO()), patch('sys.stdout', io.StringIO()):
                    contacts_refresh.main(['--data', d])
            self.assertEqual(seen, [Path(beeper.name)])
