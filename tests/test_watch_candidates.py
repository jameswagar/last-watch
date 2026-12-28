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
            for value in ('watch', 'skip', 'later:2026-12-24'):
                self.assertEqual(wc.candidates(graph(), {'people': ADA}, {key: value}, today=TODAY), [], (key, value))

    def test_needs_a_linked_network_recent_contact_and_enough_months(self):
        self.assertEqual(wc.candidates(graph(linked=()), {'people': ADA}, {}, today=TODAY), [])
        self.assertEqual(wc.candidates(graph(), {'people': [person('a', 'Ada Example', 9, '2024-01-01')]}, {}, today=TODAY), [])
        self.assertEqual(wc.candidates(graph(), {'people': [person('a', 'Ada Example', 1, '2026-12-01')]}, {}, today=TODAY), [])

    def test_calendar_only_people_and_self_are_not_candidates(self):
        cal = {'id': 'z', 'name': 'Ada Example', 'direct_months': 0, 'social': [], 'meetings': 9}
        self.assertEqual(wc.candidates(graph(), {'people': [cal]}, {}, today=TODAY), [])
        self.assertEqual(wc.candidates(graph(), {'people': ADA}, {}, self_names={'Ada Example'}, today=TODAY), [])


class NotNow(unittest.TestCase):
    """Not now is a pause: the person is offered again after the number of days in Settings."""
    def offered(self, value, days=45, on='2026-12-24'):
        return bool(wc.candidates(graph(), {'people': ADA}, {'b': value}, today=date.fromisoformat(on), later_days=days))

    def test_they_come_back_after_the_chosen_number_of_days(self):
        self.assertFalse(self.offered('later:2026-11-10'))              # 44 days
        self.assertTrue(self.offered('later:2026-11-09'))               # 45 days
        self.assertTrue(self.offered('later:2026-12-14', days=10))
        self.assertFalse(self.offered('later:2026-11-09', days=60))
        self.assertFalse(self.offered('skip', on='2027-12-24'))         # Never stays never
        self.assertTrue(self.offered('later'))                          # saved before dates were kept: ask again

    def test_the_day_is_saved_and_an_expired_one_is_replaced_and_can_be_undone(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'watch-decisions.json'
            path.write_text(json.dumps({'b': 'later:2026-11-01', 'other': 'later:2026-01-01'}))
            wc.apply(graph(), path, {'people': ADA}, ['Ada Example'], 'later', today=TODAY)
            self.assertEqual(json.loads(path.read_text()), {'a': 'later:2026-12-24', 'other': 'later:2026-01-01'})
            wc.undo(path, {'people': ADA}, 'ada example', 'later')
            self.assertEqual(json.loads(path.read_text()), {'other': 'later:2026-01-01'})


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
