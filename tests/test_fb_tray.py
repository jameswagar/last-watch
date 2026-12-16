import json, sys, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import fb_tray  # noqa: E402

EXP = 1_800_000_000


def bucket(owner_id, name, count=1, seen=False, friend=True, with_edges=True):
    ids = [f'story-{owner_id}-{i}' for i in range(count)]
    node = {'__typename': 'DirectMessageThreadBucket', 'id': 'b' + owner_id,
            'story_bucket_owner': {'__typename': 'User', 'id': owner_id, 'name': name, 'is_viewer_friend': friend},
            'story_bucket_type': 'STORY', 'is_bucket_seen_by_viewer': seen, 'is_bucket_live': False,
            'unified_stories': {'nodes': [{'id': i} for i in ids]},
            'first_story_to_show': {'story_overlays': [{'__typename': 'StoryOverlayMusicSticker'}, {'__typename': 'StoryOverlayText'}]}}
    if with_edges:
        node['unified_stories_with_notes'] = {'edges': [{'node': {'id': i, 'expiration_time': EXP + n}} for n, i in enumerate(ids)]}
    return {'node': node}


def payload(*buckets):
    return json.dumps({'data': {'node': {'unified_stories_buckets': {'edges': list(buckets), 'page_info': {}}}}})


class Tray(unittest.TestCase):
    def test_parses_owner_counts_seen_and_expiry(self):
        rows = fb_tray.parse_texts([payload(bucket('1', 'Ada Lovelace', count=2), bucket('2', 'Bo Peep', seen=True, friend=False))])
        ada, bo = rows
        self.assertEqual((ada['owner_name'], ada['story_count'], ada['is_friend'], ada['seen_by_viewer']), ('Ada Lovelace', 2, True, False))
        self.assertEqual((bo['seen_by_viewer'], bo['is_friend']), (True, False))
        self.assertEqual(ada['overlays'], ['StoryOverlayMusicSticker', 'StoryOverlayText'])
        self.assertTrue(ada['stories'][0]['approx_posted_at'].startswith('2027-01-14'))

    def test_falls_back_to_ids_when_expiry_missing(self):
        rows = fb_tray.parse_texts([payload(bucket('1', 'Ada Lovelace', with_edges=False))])
        self.assertEqual(rows[0]['stories'], [{'id': 'story-1-0', 'expires_at': None, 'approx_posted_at': None}])

    def test_merges_duplicates_keeping_the_fuller_bucket(self):
        rows = fb_tray.parse_texts([payload(bucket('1', 'Ada Lovelace', count=1)), payload(bucket('1', 'Ada Lovelace', count=3))])
        self.assertEqual((len(rows), rows[0]['story_count']), (1, 3))

    def test_ignores_unrelated_documents_and_streamed_chunks(self):
        stream = '\n'.join([json.dumps({'data': {'viewer': {'x': 1}}}), 'not json', 'for (;;);', payload(bucket('9', 'Zed Zane'))])
        self.assertEqual([r['owner_id'] for r in fb_tray.parse_texts([stream, '{}', ''])], ['9'])

    def test_skips_buckets_without_a_named_owner_and_never_reports_opening(self):
        broken = {'node': {'story_bucket_owner': {'id': '5'}, 'unified_stories': {'nodes': []}}}
        self.assertEqual(fb_tray.parse_texts([payload(broken)]), [])


if __name__ == '__main__':
    unittest.main()
