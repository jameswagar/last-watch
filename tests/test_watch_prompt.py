import json
import unittest

import test_zeitgeist  # exposes scripts on import path
import watch_candidates as wc
import watch_prompt
from test_watch_candidates import ADA, TODAY, graph

post = lambda n, at, **kw: {'platform': 'linkedin', 'url': f'https://www.linkedin.com/feed/update/urn:li:share:{n}', 'at': at, 'text': f'Post {n}', **kw}


class LatestPosts(unittest.TestCase):
    def test_the_two_newest_from_the_feeds_and_the_previews_without_repeats(self):
        feeds = [post(1, '2026-12-01T00:00:00+00:00', person='ada example'), post(2, '2026-12-03T00:00:00+00:00', person='ada example'),
                 post(9, '2026-12-09T00:00:00+00:00', person='bo example')]
        previews = [{'norm': 'ada example', 'posts': [post(2, '2026-12-03T00:00:00+00:00'), post(3, '2026-12-02T00:00:00+00:00')]}]
        got = watch_prompt.latest_posts(feeds, previews)
        self.assertEqual([p['text'] for p in got['ada example']], ['Post 2', 'Post 3'])


class Section(unittest.TestCase):
    def html(self, posts):
        return watch_prompt.section(wc.candidates(graph(), {'people': ADA}, {}, today=TODAY), posts, 'America/Los_Angeles')

    def test_each_person_has_their_posts_and_three_choices(self):
        html = self.html({'ada example': [post(1, '2026-12-01T20:00:00+00:00', text='<b>New</b> ' + 'long ' * 200)]})
        self.assertIn('data-watch-candidate="ada example"', html)
        for value in ('watch', 'later', 'skip'):
            self.assertIn(f'data-watch-decision="{value}"', html)
        self.assertIn('&lt;b&gt;New', html)
        self.assertIn('…', html)
        self.assertIn('2026-12-01', html)
        self.assertIn('https://www.instagram.com/adaexample/', html)
        self.assertLess(len(html), 2500)

    def test_it_says_when_not_now_ends(self):
        found = wc.candidates(graph(), {'people': ADA}, {}, today=TODAY)
        self.assertIn('Not now asks again in 60 days', watch_prompt.section(found, {}, 'America/Los_Angeles', 60))

    def test_someone_without_posts_yet_says_so_and_nobody_means_no_section(self):
        self.assertIn('No recent posts read yet', self.html({}))
        self.assertEqual(watch_prompt.section([], {}, 'America/Los_Angeles'), '')


class Undo(unittest.TestCase):
    def test_undo_removes_only_the_decision_just_made(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'decisions.json'
            path.write_text(json.dumps({'other': 'watch', 'a': 'skip'}))
            with self.assertRaises(ValueError):
                wc.undo(path, {'people': ADA}, 'ada example', 'watch')
            wc.undo(path, {'people': ADA}, 'ada example', 'skip')
            self.assertEqual(json.loads(path.read_text()), {'other': 'watch'})


if __name__ == '__main__':
    unittest.main()
