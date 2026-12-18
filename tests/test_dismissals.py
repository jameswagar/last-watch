import sqlite3, unittest
from contextlib import closing
from datetime import datetime, timedelta, timezone

import test_zeitgeist  # noqa: F401  exposes scripts on the import path
import dismissals as d

NOW = datetime(2026, 12, 16, 12, tzinfo=timezone.utc)
URL = 'https://x.com/ada/status/1'


class Store(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)

    def test_dismiss_lists_and_restore_removes(self):
        d.dismiss(self.db, 'x', URL, 'Ada Example', NOW)
        d.dismiss(self.db, 'x', URL, 'Ada Example', NOW + timedelta(hours=1))   # again: one row, first time kept
        self.assertEqual(d.listed(self.db), {('x', URL): NOW.isoformat()})
        d.restore(self.db, 'x', URL)
        self.assertEqual(d.listed(self.db), {})

    def test_listed_on_a_database_without_the_table_is_empty(self):
        self.assertEqual(d.listed(self.db), {})

    def test_prune_drops_only_dismissals_older_than_the_window(self):
        d.dismiss(self.db, 'x', URL, 'Ada', NOW - timedelta(days=31))
        d.dismiss(self.db, 'x', URL + '2', 'Ada', NOW - timedelta(days=29))
        self.assertEqual(d.prune(self.db, NOW, 30), 1)
        self.assertEqual(list(d.listed(self.db)), [('x', URL + '2')])

    def test_bad_input_is_refused(self):
        for platform, url, name in (('x', 'http://x.com/a', 'Ada'), ('x', 'javascript:alert(1)', 'Ada'),
                                    ('', URL, 'Ada'), ('x', URL, 'A' * 201), ('x', URL + 'a' * 2000, 'Ada')):
            with self.assertRaises(ValueError, msg=(platform, url[:30], len(name))):
                d.dismiss(self.db, platform, url, name, NOW)
        self.assertEqual(d.listed(self.db), {})

    def test_many_posts_are_dismissed_and_restored_together(self):
        posts = [('x', URL, 'Ada Example'), ('linkedin', 'https://www.linkedin.com/feed/update/urn:li:share:1', 'Ada Example')]
        d.dismiss_many(self.db, posts, NOW)
        self.assertEqual(set(d.listed(self.db)), {(p, u) for p, u, _ in posts})
        d.restore_many(self.db, posts[:1])
        self.assertEqual(list(d.listed(self.db)), [posts[1][:2]])

    def test_one_bad_post_saves_none_of_the_batch(self):
        with self.assertRaises(ValueError):
            d.dismiss_many(self.db, [('x', URL, 'Ada'), ('x', 'javascript:alert(1)', 'Ada')], NOW)
        self.assertEqual(d.listed(self.db), {})


if __name__ == '__main__':
    unittest.main()
