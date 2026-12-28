import json
import sqlite3
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import graph_store as g
import watch_candidates as wc

TODAY = date(2026, 12, 24)


def person(pid, name, months, last, **extra):
    return {'id': pid, 'name': name, 'direct_months': months, 'last_contact': last, 'first_contact': '2020-01-01', 'social': [], 'suggested': False, **extra}


def graph(linked=('ada example',)):
    db = sqlite3.connect(':memory:')
    db.executescript(g.SCHEMA)
    for norm in linked:
        db.execute('INSERT INTO contact VALUES (?,?,?,?)', (norm + '-1', norm.title(), norm, 'ranked'))
        db.execute('INSERT INTO connection VALUES (?,?,?,?,?,?)', ('instagram', 'following', norm.replace(' ', ''), norm.title(), norm, '2026-12-01'))
        db.execute('INSERT INTO link VALUES (?,?,?,?,?)', ('instagram', norm.replace(' ', ''), norm + '-1', 'name_1to1', 'x'))
    return db


ADA = [person('a', 'Ada Example', 9, '2026-10-22'), person('b', 'Ada Example', 2, '2026-06-12', suggested=True), person('c', 'Ada Example', 1, '2025-04-23')]


class Candidates(unittest.TestCase):
    def test_split_records_add_up_and_the_strongest_one_carries_the_decision(self):
        (c,) = wc.candidates(graph(), {'people': ADA}, {}, today=TODAY)
        self.assertEqual((c['direct_months'], c['records'], c['id'], c['networks']), (12, 3, 'a', ['instagram']))
        self.assertTrue(c['already_suggested'])

    def test_decision_on_any_record_removes_the_person(self):
        for key in 'abc':
            for value in ('watch', 'skip', 'later'):
                self.assertEqual(wc.candidates(graph(), {'people': ADA}, {key: value}, today=TODAY), [], (key, value))

    def test_needs_a_linked_network_recent_contact_and_enough_months(self):
        self.assertEqual(wc.candidates(graph(linked=()), {'people': ADA}, {}, today=TODAY), [])
        self.assertEqual(wc.candidates(graph(), {'people': [person('a', 'Ada Example', 9, '2024-01-01')]}, {}, today=TODAY), [])
        self.assertEqual(wc.candidates(graph(), {'people': [person('a', 'Ada Example', 1, '2026-12-01')]}, {}, today=TODAY), [])

    def test_calendar_only_people_and_self_are_not_candidates(self):
        cal = {'id': 'z', 'name': 'Ada Example', 'direct_months': 0, 'social': [], 'meetings': 9}
        self.assertEqual(wc.candidates(graph(), {'people': [cal]}, {}, today=TODAY), [])
        self.assertEqual(wc.candidates(graph(), {'people': ADA}, {}, self_names={'Ada Example'}, today=TODAY), [])


class Apply(unittest.TestCase):
    def test_apply_writes_one_watch_decision_and_rejects_non_candidates(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'watch-decisions.json'
            path.write_text(json.dumps({'old': 'watch'}))
            self.assertEqual(wc.apply(graph(), path, {'people': ADA}, ['ada  EXAMPLE']), ['Ada Example'])
            self.assertEqual(json.loads(path.read_text()), {'old': 'watch', 'a': 'watch'})
            with self.assertRaises(ValueError):
                wc.apply(graph(), path, {'people': ADA}, ['Ada Exampl'])  # typo: nothing is written
            self.assertEqual(json.loads(path.read_text()), {'old': 'watch', 'a': 'watch'})

    def test_announce_new_is_silent_when_nothing_changed(self):
        with tempfile.TemporaryDirectory() as d:
            state = Path(d) / 's.json'
            found = [{'norm': 'a'}, {'norm': 'b'}]
            self.assertEqual(len(wc.announce_new(found, state)), 2)
            self.assertEqual(wc.announce_new(found, state), [])
            self.assertEqual(wc.announce_new(found + [{'norm': 'c'}], state), [{'norm': 'c'}])


if __name__ == '__main__':
    unittest.main()
