import unittest

import test_zeitgeist
import clean_links
import text_repairs

URL = 'https://www.linkedin.com/feed/update/urn:li:share:123'


def card(body):
    return (f'<article data-update="a"><blockquote><a href="{URL}?x=1" target="_blank">Original post by Ann</a>'
            f'<p style="white-space:pre-wrap">{body}</p></blockquote></article>')


class Repairs(unittest.TestCase):
    def test_spacing_is_restored_only_when_whitespace_is_the_sole_difference(self):
        page = card('One. Two &amp; three https://example.org/a')
        fixed = text_repairs.apply(page, {URL: 'One.\n\nTwo & three https://example.org/a'})
        self.assertIn('One.\n\nTwo &amp; three <a href="https://example.org/a"', fixed)
        self.assertEqual(text_repairs.apply(fixed, {URL: 'One.\n\nTwo & three https://example.org/a'}), fixed)
        self.assertEqual(clean_links.decorate(fixed), fixed)

    def test_changed_or_unknown_posts_are_never_rewritten(self):
        page = card('One. Two.')
        self.assertEqual(text_repairs.apply(page, {URL: 'One.\n\nSomething else.'}), page)
        self.assertEqual(text_repairs.apply(page, {'https://www.linkedin.com/feed/update/urn:li:share:9': 'One.\n\nTwo.'}), page)

    def test_harvest_keeps_only_posts_with_paragraph_breaks(self):
        self.assertEqual(text_repairs.harvest(card('A.\n\nB.')), {URL: 'A.\n\nB.'})
        self.assertEqual(text_repairs.harvest(card('A.\nB.')), {})
