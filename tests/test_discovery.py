import json
import os
import sqlite3
import stat
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import discovery
import graph_store as g

NOW = '2026-12-16T00:00:00+00:00'


def cand(name, platform='x', account='janedoe', bio=''):
    return discovery.Candidate(platform, account, '@' + account, name, bio)


def graph(contacts):
    db = sqlite3.connect(':memory:')
    db.executescript(g.SCHEMA)
    g.ingest_contacts(db, contacts, 'ranked')
    return db


class Matching(unittest.TestCase):
    def test_exactly_one_matching_result(self):
        c = lambda n: discovery.Candidate('x', n.lower().replace(' ', ''), '@h', n, '')
        self.assertEqual(discovery.pick_search_result('Jane Doe', [c('Jane Doe'), c('Jane Dough')]).display_name, 'Jane Doe')
        self.assertIsNone(discovery.pick_search_result('Jane Doe', [c('Jane Doe'), c('Jane  DOE')]))
        self.assertIsNone(discovery.pick_search_result('Jane Doe', [c('Someone Else')]))

    def test_alias_first_name_matches(self):
        self.assertTrue(discovery.name_matches('Michael Chen', 'Mike Chen'))

    def test_single_word_and_empty_names_are_not_searchable(self):
        self.assertFalse(discovery.searchable('Cher'))
        self.assertTrue(discovery.searchable('Jane Doe'))
        self.assertFalse(discovery.name_matches('Jane Doe', '🌸'))
        self.assertFalse(discovery.name_matches('🌸', '🌸'))
        self.assertFalse(discovery.name_matches('Cher', 'Cher'))

    def test_bio_links_parse_every_network(self):
        self.assertEqual(discovery.bio_links('tiktok.com/@janedoe · https://mastodon.social/@jd'),
                         [('tiktok', 'janedoe'), ('mastodon', 'jd@mastodon.social')])
        text = ('https://www.instagram.com/Jane.Doe/ https://twitter.com/JaneDoe?lang=en https://bsky.app/profile/jane.bsky.social '
                'https://www.linkedin.com/in/jane-doe-123/ https://www.facebook.com/jane.doe.5/ '
                'https://facebook.com/profile.php?id=1000123 https://www.youtube.com/@JaneDoe')
        self.assertEqual(discovery.bio_links(text), [
            ('instagram', 'jane.doe'), ('x', 'janedoe'), ('bluesky', 'jane.bsky.social'), ('linkedin', 'jane-doe-123'),
            ('facebook', 'jane.doe.5'), ('facebook', '1000123'), ('youtube', 'janedoe')])

    def test_bio_links_ignore_reserved_paths_and_dedupe(self):
        text = ('instagram.com/p/Abc123 x.com/home x.com/intent/tweet facebook.com/sharer/sharer.php '
                'youtube.com/watch?v=abc instagram.com/jd instagram.com/jd/')
        self.assertEqual(discovery.bio_links(text), [('instagram', 'jd')])


class Store(unittest.TestCase):
    def setUp(self):
        self.db = graph([('r1', 'Jane Doe')])
        self.addCleanup(self.db.close)

    def test_confirm_keeps_link_through_crossref_and_sets_watch(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'Pilot' / 'watch-decisions.json'
            path.parent.mkdir()
            path.write_text(json.dumps({'other': 'skip'}))
            discovery.suggest(self.db, 'jane doe', cand('Jane Doe'), 'bio_link', 'bio', NOW)
            self.assertEqual(discovery.confirm(self.db, path, 'jane doe', 'x', 'janedoe', 'Jane Doe'), 'r1')
            self.assertEqual(json.loads(path.read_text()), {'other': 'skip', 'r1': 'watch'})
            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
            self.assertEqual(self.db.execute("SELECT relation FROM connection WHERE platform='x'").fetchall(), [('discovered',)])
            self.assertEqual(self.db.execute("SELECT tier, contact_id FROM link WHERE account='janedoe'").fetchall(), [('id', 'r1')])
            g.crossref(self.db)
            self.assertEqual(self.db.execute("SELECT tier FROM link WHERE account='janedoe'").fetchall(), [('id',)])
            self.assertEqual(discovery.pending(self.db), [])

    def test_confirm_creates_missing_decisions_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'Pilot' / 'watch-decisions.json'
            discovery.confirm(self.db, path, 'jane doe', 'x', 'janedoe', 'Jane Doe')
            self.assertEqual(json.loads(path.read_text()), {'r1': 'watch'})

    def test_reject_is_never_suggested_again(self):
        discovery.suggest(self.db, 'jane doe', cand('Jane Doe'), 'name_search', 'e', NOW)
        discovery.reject(self.db, 'jane doe', 'x', 'janedoe')
        self.assertEqual(discovery.pending(self.db), [])
        self.db.execute('DELETE FROM suggestion')
        discovery.suggest(self.db, 'jane doe', cand('Jane Doe'), 'name_search', 'e', NOW)
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM suggestion').fetchone(), (0,))

    def test_account_confirmed_for_someone_else_is_not_suggested(self):
        self.db.execute("INSERT INTO identity_override VALUES ('x','janedoe','john roe','confirm','John Roe')")
        discovery.suggest(self.db, 'jane doe', cand('Jane Doe'), 'same_username', 'e', NOW)
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM suggestion').fetchone(), (0,))

    def test_confirm_refuses_watch_when_two_people_share_the_name(self):
        g.ingest_contacts(self.db, [('r1', 'Jane Doe'), ('r2', 'Jane Doe'), ('r1:alias', 'Jane Doe')], 'ranked')
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'w.json'
            with self.assertRaisesRegex(ValueError, 'Two people share this name'):
                discovery.confirm(self.db, path, 'jane doe', 'x', 'janedoe', 'Jane Doe')
            self.assertFalse(path.exists())
            self.assertEqual(self.db.execute('SELECT COUNT(*) FROM identity_override').fetchone(), (0,))

    def test_confirm_refuses_account_confirmed_for_a_different_contact(self):
        self.db.execute("INSERT INTO identity_override VALUES ('x','janedoe','john roe','confirm','John Roe')")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'w.json'
            with self.assertRaisesRegex(ValueError, 'already confirmed for a different contact. Undo that decision first.'):
                discovery.confirm(self.db, path, 'jane doe', 'x', 'janedoe', 'Jane Doe')
            self.assertFalse(path.exists())
            self.assertEqual(self.db.execute('SELECT contact_norm FROM identity_override').fetchall(), [('john roe',)])

    def test_confirm_without_a_display_name_stores_none_and_names_the_connection_from_the_suggestion(self):
        discovery.suggest(self.db, 'jane doe', cand('Profile Jane'), 'bio_link', 'bio', NOW)
        with tempfile.TemporaryDirectory() as tmp:
            discovery.confirm(self.db, Path(tmp) / 'w.json', 'jane doe', 'x', 'janedoe')
        self.assertEqual(self.db.execute('SELECT display_name FROM identity_override').fetchone(), (None,))
        self.assertEqual(self.db.execute("SELECT name FROM connection WHERE relation='discovered'").fetchone(), ('Profile Jane',))
        self.assertEqual(g.display_names(self.db), {})

    def test_reject_after_confirm_removes_the_discovered_connection_and_link(self):
        discovery.suggest(self.db, 'jane doe', cand('Jane Doe'), 'bio_link', 'bio', NOW)
        with tempfile.TemporaryDirectory() as tmp:
            discovery.confirm(self.db, Path(tmp) / 'w.json', 'jane doe', 'x', 'janedoe')
        discovery.reject(self.db, 'jane doe', 'x', 'janedoe')
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM connection WHERE account='janedoe'").fetchone(), (0,))
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM link WHERE account='janedoe'").fetchone(), (0,))
        g.crossref(self.db)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM link WHERE account='janedoe'").fetchone(), (0,))

    def test_reject_keeps_a_real_connection_that_is_not_discovered(self):
        g.ingest_connections(self.db, 'x', 'following', [('Jane Doe', 'janedoe')])
        discovery.reject(self.db, 'jane doe', 'x', 'janedoe')
        self.assertEqual(self.db.execute("SELECT relation FROM connection WHERE account='janedoe'").fetchone(), ('following',))

    def test_confirm_works_for_a_calendar_only_person(self):
        g.ingest_contacts(self.db, [('c1', 'Cal Only')], 'calendar-ranked')
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'w.json'
            self.assertEqual(discovery.confirm(self.db, path, 'cal only', 'x', 'calonly', 'Cal Only'), 'c1')
            self.assertEqual(json.loads(path.read_text()), {'c1': 'watch'})

    def test_a_ranked_and_a_calendar_person_with_one_name_are_still_two_people(self):
        g.ingest_contacts(self.db, [('c9', 'Jane Doe')], 'calendar-ranked')
        with tempfile.TemporaryDirectory() as tmp, self.assertRaisesRegex(ValueError, 'Two people share this name'):
            discovery.confirm(self.db, Path(tmp) / 'w.json', 'jane doe', 'x', 'janedoe', 'Jane Doe')

    def test_confirm_unknown_person_raises(self):
        with tempfile.TemporaryDirectory() as tmp, self.assertRaises(ValueError):
            discovery.confirm(self.db, Path(tmp) / 'w.json', 'nobody here', 'x', 'a', 'A')

    def test_alias_rows_do_not_count_as_two_people(self):
        g.ingest_contacts(self.db, [('r1', 'Jane Doe'), ('r1:j', 'Jane Doe')], 'ranked')
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(discovery.confirm(self.db, Path(tmp) / 'w.json', 'jane doe', 'x', 'janedoe', 'Jane Doe'), 'r1')

    def test_bio_is_truncated_to_280(self):
        discovery.suggest(self.db, 'jane doe', cand('Jane Doe', bio='x' * 500), 'bio_link', 'e', NOW)
        self.assertEqual(len(self.db.execute('SELECT bio FROM suggestion').fetchone()[0]), 280)

    def test_existing_suggestion_is_kept_and_pending_is_ordered(self):
        discovery.suggest(self.db, 'jane doe', cand('Jane Doe', account='a'), 'name_search', 'e', '2026-01-01')
        discovery.suggest(self.db, 'jane doe', cand('Jane Doe', account='b'), 'bio_link', 'e', '2026-02-01')
        discovery.suggest(self.db, 'jane doe', cand('Jane Doe', account='c'), 'same_name_connection', 'e', '2026-03-01')
        discovery.suggest(self.db, 'jane doe', cand('Jane Doe', account='a'), 'bio_link', 'new', '2026-04-01')
        rows = discovery.pending(self.db)
        self.assertEqual([r['account'] for r in rows], ['b', 'c', 'a'])
        self.assertEqual(rows[2]['method'], 'name_search')

    def test_blocked_carries_reason(self):
        self.assertEqual(discovery.Blocked('challenge').reason, 'challenge')

    def test_schema_has_lookup_table(self):
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM sqlite_master WHERE name IN ('suggestion','lookup')").fetchone(), (2,))


if __name__ == '__main__':
    unittest.main()
