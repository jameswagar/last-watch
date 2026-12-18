import re
import unittest

import test_zeitgeist  # exposes scripts on import path
import pilot


class ReadingEdition(unittest.TestCase):
    def test_dashboard_offers_newspaper_without_copying_posts(self):
        row = dict(person='ada', name='Ada Example', platform='linkedin', at='2026-12-10T12:00:00Z',
                   url='https://www.linkedin.com/feed/update/urn:li:share:111', text='A dispatch from Ada.')
        html = pilot.dashboard(dict(generated_at='2026-12-14T12:00:00Z', collected_posts=[row], items=[],
                                    catch_up=[], coverage={}, trending_status='No news.'), 1, [])
        self.assertIn('href="?edition=paper"', html)
        self.assertIn('href="?edition=classic"', html)
        self.assertEqual(html.count('A dispatch from Ada.'), 1)
        self.assertEqual(html.count('data-update="'), 1)
        self.assertNotIn('<body class="paper-edition">', html)
        self.assertRegex(html, re.compile(r'class="paper-masthead"[^>]*hidden'))
