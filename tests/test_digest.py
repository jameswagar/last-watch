import sys, unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import digest  # noqa: E402

NOW = datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc)


def item(person='a', label='work', tier='surface', at='2026-12-14T06:00:00Z', text='Starting a new job!', url=None, strength=0.0, platform='facebook'):
    return {'person': person, 'name': person.title(), 'platform': platform, 'at': at, 'text': text, 'url': url or f'https://x/{person}/{label}/{at}',
            'label': label, 'tier': tier, 'route': 'beeper:chat-1', 'strength': strength}


class Digest(unittest.TestCase):
    def test_deterministic_for_same_inputs(self):
        items = [item('a'), item('b', 'loss'), item('c', 'move')]
        self.assertEqual(digest.build(items, NOW), digest.build(list(reversed(items)), NOW))

    def test_ranking_prefers_loss_at_equal_closeness_and_closeness_can_lift_a_lighter_event(self):
        items = [item('a', 'work'), item('b', 'loss', text='My dad passed away'), item('c', 'move')]
        self.assertEqual([d['person'] for d in digest.build(items, NOW)['items']], ['b', 'a', 'c'])
        # A very close friend's job news (75 x 2.0) outranks an acquaintance's loss (100 x 1.0): closeness is intentional.
        close = [item('b', 'loss', text='My dad passed away'), item('c', 'work', strength=1.0)]
        self.assertEqual([d['person'] for d in digest.build(close, NOW)['items']], ['c', 'b'])

    def test_recency_decay_and_tier(self):
        old = item('old', at='2026-12-08T06:00:00Z')
        fresh_review = item('fresh', tier='review')
        self.assertLess(digest.score(old, NOW), digest.score(fresh_review, NOW))
        self.assertEqual(digest.score(item(tier='drop'), NOW), 0)

    def test_tone_and_opener(self):
        d = digest.build([item('a', 'work', text='I was laid off today'), item('b', 'loss', text='Our dog died'), item('c', 'milestone', text='My book is published')], NOW)['items']
        by = {x['person']: x for x in d}
        self.assertEqual((by['a']['tone'], by['a']['check_tone_first']), ('support', True))
        self.assertEqual((by['b']['tone'], by['b']['check_tone_first']), ('support', False))
        self.assertEqual((by['c']['tone'], by['c']['check_tone_first']), ('congratulate', False))
        self.assertIn('sorry', by['b']['opener'])
        for table in digest.OPENERS.values():
            for text in table.values():
                self.assertTrue(text.startswith('Hey, I heard'), text)
                self.assertNotIn('I saw', text)

    def test_pride_in_others_is_congratulate_and_ranks_below_own_milestones(self):
        d = digest.build([item('a', 'pride', text='So proud of my daughter, she graduated!'), item('b', 'milestone', text='My book is published')], NOW)['items']
        self.assertEqual([x['person'] for x in d], ['b', 'a'])
        self.assertEqual((d[1]['tone'], d[1]['check_tone_first']), ('congratulate', False))
        self.assertIn('proud', d[1]['opener'])

    def test_unclear_tone_is_flagged_not_guessed(self):
        d = digest.build([item('a', 'family', text='Big changes at home')], NOW)['items'][0]
        self.assertTrue(d['check_tone_first'])

    def test_same_person_same_event_across_platforms_appears_once(self):
        items = [item('a', platform='facebook', url='https://f/1'), item('a', platform='instagram', url='https://i/1', at='2026-12-14T07:00:00Z')]
        self.assertEqual(len(digest.build(items, NOW)['items']), 1)
        later = [item('a', url='https://f/1'), item('a', url='https://f/2', at='2026-12-09T06:00:00Z')]
        self.assertEqual(len(digest.build(later, NOW)['items']), 2)

    def test_limit_hide_and_unusable_items(self):
        items = [item(p) for p in 'abcde']
        d = digest.build(items, NOW, limit=2)
        self.assertEqual((len(d['items']), d['more']), (2, 3))
        self.assertEqual(len(digest.build(items, NOW, hide_ids={'a'})['items']), 4)
        bad = [item('a', tier='drop'), item('b', label='other'), {**item('c'), 'url': ''}, {**item('d'), 'at': ''}]
        self.assertEqual(digest.build(bad, NOW)['items'], [])

    def test_text_output_and_empty_day(self):
        self.assertEqual(digest.to_text(digest.build([], NOW)), 'Nothing important today.\n')
        text = digest.to_text(digest.build([item('a')], NOW))
        self.assertIn('Reply via: beeper:chat-1', text)
        self.assertIn('Opener:', text)


if __name__ == '__main__':
    unittest.main()
