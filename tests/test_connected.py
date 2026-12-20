import sqlite3
import sys
import unittest
from contextlib import closing
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import connected
import graph_store as g


def graph(contacts, conns):
    db = sqlite3.connect(':memory:')
    db.executescript(g.SCHEMA)
    g.ingest_contacts(db, contacts, 'fixture')
    for platform, relation, rows in conns:
        g.ingest_connections(db, platform, relation, rows)
    g.crossref(db)
    return db


def person(i, name, first, last=None, **kw):
    return {'id': i, 'name': name, 'first_contact': first, 'last_contact': last or first, **kw}


class Connected(unittest.TestCase):
    def test_follow_on_any_network_counts_as_connected(self):
        with closing(graph([('1', 'Ada Lovelace')], [('x', 'following', [('Ada Lovelace', 'ada')])])) as db:
            self.assertEqual(connected.connected_norms(db), {'ada lovelace'})
            self.assertEqual(connected.not_connected(db, {'people': [person('1', 'Ada Lovelace', '2026-01-01')]}, {}), [])

    def test_link_via_alias_contact_counts_as_connected(self):
        with closing(graph([('1:Ada Lovelace', 'Ada Lovelace')], [('x', 'following', [('Ada Lovelace', 'ada')])])) as db:
            self.assertTrue(db.execute('select 1 from link').fetchone())
            review = {'people': [person('1', 'Augusta King', '2026-01-01')]}
            self.assertEqual(connected.not_connected(db, review, {}), [])

    def test_discovered_account_alone_is_not_connected(self):
        with closing(graph([('1', 'Ada Lovelace')], [('x', 'discovered', [('Ada Lovelace', 'ada')])])) as db:
            self.assertEqual(connected.connected_norms(db), set())
            out = connected.not_connected(db, {'people': [person('1', 'Ada Lovelace', '2026-01-01')]}, {})
            self.assertEqual([p['id'] for p in out], ['1'])

    def test_fuzzy_or_ambiguous_link_is_not_connected(self):
        with closing(graph([('1', 'Roderick Fennimore')], [('linkedin', 'connection', [('Roderick Fenimore', 'r')])])) as db:
            self.assertEqual(db.execute('select tier from link').fetchone(), ('name_fuzzy',))
            self.assertEqual(connected.connected_norms(db), set())

    def test_skip_and_self_are_excluded_newest_first(self):
        with closing(graph([], [])) as db:
            review = {'people': [
                person('1', 'Older Person', '2025-01-01', '2025-02-01'),
                person('2', 'New Person', '2026-12-01'),
                person('3', 'Skipped One', '2026-06-01'),
                person('4', 'Jay Self', '2026-06-01'),
                person('5', 'No First', None, '2026-06-01'),
                person('6', 'Later One', '2025-01-01'),
            ]}
            out = connected.not_connected(db, review, {'3': 'skip', '6': 'later'}, frozenset({'Jay  Self'}))
            self.assertEqual([p['name'] for p in out], ['New Person', 'Later One', 'Older Person'])
            self.assertEqual(out[0], {'id': '2', 'name': 'New Person', 'norm': 'new person',
                                      'first_contact': '2026-12-01', 'last_contact': '2026-12-01'})

    def test_is_new_uses_cutoff(self):
        self.assertTrue(connected.is_new({'first_contact': '2026-11-17'}, date(2026, 12, 16), 30))
        self.assertFalse(connected.is_new({'first_contact': '2026-11-15'}, date(2026, 12, 16), 30))
        self.assertFalse(connected.is_new({}, date(2026, 12, 16), 30))


if __name__ == '__main__':
    unittest.main()
