import unittest
from datetime import datetime, timezone
import test_zeitgeist
import hub_source


class Hub(unittest.TestCase):
    def test_reads_lobby_posts_only_and_uses_stable_identity(self):
        row = dict(id=12, member={'id': 34}, createdAt=1797381884441, text='Line one\n\nLine two')
        data = [{'signedIn': True}, {'lobby': {'posts': [row]}, 'messages': [dict(row, id=99)]}]
        posts = hub_source.parse(data)
        self.assertEqual(posts, [('34', datetime.fromtimestamp(1797381884.441, timezone.utc), row['text'], 'https://hub.thereal.care/?post=12', None)])

    def test_signed_out_or_missing_feed_is_not_an_empty_success(self):
        for data in ([{'signedIn': False}, {'lobby': {'posts': []}}], [{'signedIn': True}]):
            with self.assertRaises(ValueError):
                hub_source.parse(data)
        self.assertEqual(hub_source.parse([{'signedIn': True}, {'lobby': {'posts': []}}]), [])
