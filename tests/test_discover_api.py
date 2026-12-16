import io
import os
import sys
import unittest
from urllib.error import HTTPError

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'scripts'))
import discover_api as api  # noqa: E402
import discovery  # noqa: E402


def refuse(code):
    def fetch(url):
        raise HTTPError(url, code, 'x', {}, io.BytesIO(b''))
    return fetch


class Api(unittest.TestCase):
    def test_bluesky_search_maps_actors(self):
        urls = []

        def fake(url):
            urls.append(url)
            return {'actors': [{'did': 'did:plc:1', 'handle': 'jane.bsky.social', 'displayName': 'Jane Doe', 'description': 'hi'}]}
        c = api.search('bluesky', 'Jane Doe', fetch=fake)[0]
        self.assertEqual((c.platform, c.account, c.handle, c.display_name, c.bio), ('bluesky', 'did:plc:1', 'jane.bsky.social', 'Jane Doe', 'hi'))
        self.assertIn('searchActors?q=Jane%20Doe&limit=10', urls[0])

    def test_bluesky_description_is_plain_text(self):
        got = api.profile('bluesky', 'x', fetch=lambda u: {'did': 'did:plc:1', 'handle': 'x', 'description': 'I <3 clay > glaze & co'})
        self.assertEqual(got.bio, 'I <3 clay > glaze & co')

    def test_bluesky_profile_and_missing(self):
        got = api.profile('bluesky', 'jane.bsky.social', fetch=lambda u: {'did': 'did:plc:1', 'handle': 'jane.bsky.social'})
        self.assertEqual((got.account, got.display_name, got.bio), ('did:plc:1', '', ''))
        self.assertIsNone(api.profile('bluesky', 'nobody.example', fetch=refuse(400)))

    def test_mastodon_search_adds_host_strips_html_and_caps_bio(self):
        rows = {'accounts': [{'acct': 'Jane', 'url': 'https://mastodon.social/@Jane', 'display_name': 'Jane Doe', 'note': '<p>Potter &amp; <b>cat</b><br>person</p>' + 'x' * 400},
                             {'acct': 'bo@fosstodon.org', 'url': 'https://fosstodon.org/@bo', 'display_name': 'Bo', 'note': ''}]}
        a, b = api.search('mastodon', 'Jane', fetch=lambda u: rows)
        self.assertEqual((a.account, a.handle), ('jane@mastodon.social', 'jane@mastodon.social'))
        self.assertTrue(a.bio.startswith('Potter & cat person'))
        self.assertEqual(len(a.bio), 280)
        self.assertEqual(b.account, 'bo@fosstodon.org')

    def test_mastodon_profile_lookup_and_404(self):
        urls = []
        got = api.profile('mastodon', 'bo@fosstodon.org', fetch=lambda u: urls.append(u) or {'acct': 'bo@fosstodon.org', 'display_name': 'Bo', 'note': ''})
        self.assertEqual(got.account, 'bo@fosstodon.org')
        self.assertIn('/api/v1/accounts/lookup?acct=bo%40fosstodon.org', urls[0])
        self.assertIsNone(api.profile('mastodon', 'ghost@fosstodon.org', fetch=refuse(404)))

    def test_refusals_are_blocked(self):
        for code, reason in ((401, 'login_required'), (403, 'login_required'), (429, 'rate_limited')):
            for call in (lambda f: api.search('mastodon', 'Jane Doe', fetch=f), lambda f: api.profile('bluesky', 'x', fetch=f)):
                with self.assertRaises(discovery.Blocked) as cm:
                    call(refuse(code))
                self.assertEqual(cm.exception.reason, reason)

    def test_other_errors_raise_loudly(self):
        with self.assertRaises(HTTPError):
            api.search('bluesky', 'Jane Doe', fetch=refuse(500))
        with self.assertRaises(ValueError):
            api.search('tiktok', 'Jane Doe')


if __name__ == '__main__':
    unittest.main()
