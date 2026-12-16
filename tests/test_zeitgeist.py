import sys, unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import zeitgeist as z  # noqa: E402

NOW = datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc)


def post(person, text, at='2026-12-14T06:00:00Z', platform='facebook'):
    return {'person': person, 'name': person.title(), 'platform': platform, 'at': at, 'text': text, 'url': f'https://x/{person}'}


HIST = [post('h', 'quiet history post about nothing', at='2026-12-01T06:00:00Z')]
QUAKE = HIST + [post('a', 'Just felt the earthquake in Seattle, anyone else?'), post('b', 'Big earthquake here, everything shook'),
         post('c', 'That earthquake woke us up. Everyone ok?'), post('d', 'Dinner with friends tonight')]


class Zeitgeist(unittest.TestCase):
    def test_three_distinct_people_make_a_story(self):
        s = z.detect(QUAKE, NOW)['stories']
        self.assertEqual((len(s), s[0]['people'], s[0]['topic']), (1, 3, 'earthquake'))

    def test_cold_start_says_nothing_instead_of_guessing(self):
        r = z.detect(QUAKE[1:], NOW)
        self.assertEqual((r['stories'], r.get('warming_up')), ([], True))
        self.assertIn('learning', z.to_text(r))

    def test_one_loud_person_is_not_news(self):
        self.assertEqual(z.detect(HIST + [post('a', 'earthquake!'), post('a', 'earthquake again'), post('a', 'earthquake #3')], NOW)['stories'], [])

    def test_two_people_below_threshold_and_min_people_is_adjustable(self):
        self.assertEqual(z.detect(QUAKE[:3], NOW)['stories'], [])
        self.assertEqual(len(z.detect(QUAKE[:3], NOW, min_people=2, min_posts=2)['stories']), 1)

    def test_old_posts_outside_window_ignored(self):
        old = HIST + [post(p, 'earthquake', at='2026-12-10T06:00:00Z') for p in 'abc']
        self.assertEqual(z.detect(old, NOW)['stories'], [])

    def test_baseline_suppresses_chronically_popular_terms(self):
        self.assertEqual(z.detect(QUAKE, NOW, baseline={'earthquake': 3.0})['stories'], [])
        self.assertEqual(len(z.detect(QUAKE, NOW, baseline={'earthquake': 0.5})['stories']), 1)

    def test_terms_normal_in_earlier_windows_are_not_news(self):
        usual = [post(p, 'earthquake prep drill', at='2026-12-08T06:00:00Z') for p in 'xyz']
        self.assertEqual(z.detect(HIST + usual + QUAKE[1:], NOW)['stories'], [])

    def test_seasonal_and_stopwords_never_trigger(self):
        s = HIST + [post(p, 'Happy birthday! Merry Christmas, great weekend today') for p in 'abc']
        self.assertEqual(z.detect(s, NOW)['stories'], [])

    def test_hashtags_and_shared_links_but_not_generic_hosts(self):
        tags = HIST + [post(p, 'Rally downtown #SeattleStrike') for p in 'abc']
        self.assertEqual(z.detect(tags, NOW)['stories'][0]['topic'] in ('#seattlestrike', 'rally downtown'), True)
        links = [post(p, 'read https://news.example.com/story/42 now') for p in 'abc']
        self.assertTrue(any(t.startswith('link:news.example.com') for t in z.terms(links[0])))
        self.assertFalse(any(t.startswith('link:') for t in z.terms(post('a', 'see https://www.facebook.com/x/posts/1'))))

    def test_hub_posts_are_never_used(self):
        s = HIST + [post(p, 'earthquake', platform='hub') for p in 'abc']
        self.assertEqual(z.detect(s, NOW)['stories'], [])

    def test_related_terms_merge_into_one_story_and_output_is_deterministic(self):
        s = HIST + [post(p, 'Government shutdown starts tonight') for p in 'abc']
        r = z.detect(s, NOW)
        self.assertEqual(len(r['stories']), 1)
        self.assertEqual(r, z.detect(list(reversed(s)), NOW))
        self.assertIn('shutdown', ' '.join([r['stories'][0]['topic']] + r['stories'][0]['also']))

    def test_baseline_update_and_text(self):
        old = [post(p, 'earthquake drill', at='2026-12-05T06:00:00Z') for p in 'ab']
        b = z.update_baseline({}, old, NOW)
        self.assertAlmostEqual(b['earthquake'], 0.4)
        self.assertEqual(z.to_text(z.detect(HIST, NOW, warmup_days=1)), 'Nothing is trending among the people you know.\n')
        self.assertIn('3 people', z.to_text(z.detect(QUAKE, NOW)))


if __name__ == '__main__':
    unittest.main()
