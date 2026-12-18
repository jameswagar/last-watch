import sqlite3, unittest
from datetime import datetime, timedelta, timezone

import test_zeitgeist  # noqa: F401  exposes scripts on the import path
import snoozes as s

NOW = datetime(2026, 12, 17, 12, tzinfo=timezone.utc)


class Store(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)

    def test_a_snooze_lasts_its_days_then_lifts(self):
        until = s.snooze(self.db, 'ada example', 'Ada Example', 7, NOW)
        self.assertEqual(until, (NOW + timedelta(days=7)).isoformat())
        self.assertEqual(s.active(self.db, NOW + timedelta(days=6, hours=23)), {'ada example': until})
        self.assertEqual(s.active(self.db, NOW + timedelta(days=7)), {})

    def test_snoozing_again_replaces_the_end_and_unsnooze_removes_it(self):
        s.snooze(self.db, 'ada example', 'Ada Example', 30, NOW)
        until = s.snooze(self.db, 'ada example', 'Ada Example', 14, NOW + timedelta(days=1))
        self.assertEqual(s.active(self.db, NOW), {'ada example': until})
        s.unsnooze(self.db, 'ada example')
        self.assertEqual(s.active(self.db, NOW), {})

    def test_prune_forgets_only_ended_snoozes(self):
        s.snooze(self.db, 'ada example', 'Ada Example', 7, NOW - timedelta(days=8))
        s.snooze(self.db, 'bo example', 'Bo Example', 14, NOW - timedelta(days=8))
        self.assertEqual(s.prune(self.db, NOW), 1)
        self.assertEqual(list(s.active(self.db, NOW)), ['bo example'])

    def test_a_database_that_never_snoozed_has_none(self):
        self.assertEqual(s.active(self.db, NOW), {})

    def test_bad_input_is_refused(self):
        for person, name, days in (('', 'Ada', 7), ('a' * 201, 'Ada', 7), ('ada', 'A' * 201, 7), ('ada', 'Ada', 3), ('ada', 'Ada', '7')):
            with self.assertRaises(ValueError, msg=(person[:5], len(name), days)):
                s.snooze(self.db, person, name, days, NOW)
        self.assertEqual(s.active(self.db, NOW), {})


if __name__ == '__main__':
    unittest.main()
