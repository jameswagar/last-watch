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


import reading_edition as re_


class Preferences(unittest.TestCase):
    def test_cookies_pick_the_edition_and_text_size(self):
        self.assertEqual(re_.prefs('lw-edition=paper; lw-text=3', {}), ('paper', '3', []))
        self.assertEqual(re_.prefs(None, {}), ('classic', '1', []))

    def test_values_outside_the_allowed_sets_mean_the_default(self):
        self.assertEqual(re_.prefs('lw-edition=<script>; lw-text=9', {}), ('classic', '1', []))
        self.assertEqual(re_.prefs('lw-edition=paper', {'edition': ['<x>'], 'text': ['0']}), ('paper', '1', []))

    def test_an_address_naming_a_choice_wins_and_is_remembered(self):
        edition, size, cookies = re_.prefs('lw-edition=classic', {'edition': ['paper'], 'text': ['2']})
        self.assertEqual((edition, size), ('paper', '2'))
        self.assertEqual(sorted(c.split(';')[0] for c in cookies), ['lw-edition=paper', 'lw-text=2'])
        for c in cookies:
            for part in ('Path=/', 'Max-Age=31536000', 'SameSite=Lax', 'Secure'):
                self.assertIn(part, c)
        self.assertEqual(re_.prefs('lw-edition=paper', {'edition': ['paper']})[2], [])   # nothing new to remember

    def test_classes_for_the_page(self):
        self.assertEqual(re_.classes('paper', '3'), ('text-3', 'paper-edition'))
        self.assertEqual(re_.classes('classic', '1'), ('text-1', ''))


class Nav(unittest.TestCase):
    def test_a_page_that_knows_the_choice_marks_it_and_offers_the_next_sizes(self):
        nav = re_.nav('paper', '2', 'view=settings')
        self.assertIn('<a data-edition="paper" href="?view=settings&amp;edition=paper" aria-current="page">Newspaper</a>', nav)
        self.assertIn('<a data-edition="classic" href="?view=settings&amp;edition=classic">Classic</a>', nav)
        self.assertIn('data-text="-" href="?view=settings&amp;text=1"', nav)
        self.assertIn('data-text="+" href="?view=settings&amp;text=3"', nav)
        self.assertNotIn('paper-masthead', nav)                                   # Matching keeps its own heading

    def test_the_ends_of_the_size_range_go_nowhere(self):
        self.assertRegex(re_.nav('classic', '4'), r'data-text="\+" href="\?text=4" aria-disabled="true"')
        self.assertRegex(re_.nav('classic', '1'), r'data-text="-" href="\?text=1" aria-disabled="true"')

    def test_the_feed_nav_is_marked_by_its_script(self):
        nav = re_.nav()
        self.assertNotIn('aria-current', nav)
        self.assertIn('href="?edition=paper"', nav)
        self.assertIn('class="paper-masthead" hidden', nav)


class Style(unittest.TestCase):
    def test_text_size_and_weight_apply_on_touch_screens_only(self):
        touch = re_.STYLE.split('@media (hover:none) and (pointer:coarse){', 1)[1]
        for rule in ('html.text-2{font-size:112.5%}', 'html.text-3{font-size:125%}', 'html.text-4{font-size:137.5%}',
                     '.text-size{display:inline-flex', 'font-weight:500', 'font-family:ui-serif,Georgia,serif'):
            self.assertIn(rule, touch)
        self.assertIn('.text-size{display:none}', re_.STYLE.split('@media (hover:none)')[0])

    def test_classic_body_text_follows_the_text_size(self):
        html = pilot.dashboard(dict(generated_at='2026-12-14T12:00:00Z', collected_posts=[], items=[],
                                    catch_up=[], coverage={}, trending_status='No news.'), 1, [])
        self.assertIn('body{font:1rem system-ui', html)
        self.assertNotIn('font:16px', html)


class EarlySize(unittest.TestCase):
    def test_the_saved_text_size_is_applied_before_the_page_is_drawn(self):
        from base64 import b64encode
        from hashlib import sha256
        html = pilot.dashboard(dict(generated_at='2026-12-14T12:00:00Z', collected_posts=[], items=[],
                                    catch_up=[], coverage={}, trending_status='No news.'), 1, [])
        head = html.split('</head>')[0]
        self.assertIn(f'<script>{re_.HEAD_SCRIPT}</script>', head)                 # runs before <body> is parsed
        self.assertIn('lw-text', re_.HEAD_SCRIPT)
        digest = b64encode(sha256(re_.HEAD_SCRIPT.encode()).digest()).decode()
        self.assertIn(f"'sha256-{digest}'", head)                                   # allowed by the page's CSP
