import io, json, os, sqlite3, tempfile, unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import test_zeitgeist  # exposes scripts on import path
import watchlist


class ProfileCoverage(unittest.TestCase):
    def test_dated_posts_are_attributed_only_to_confirmed_owner(self):
        target = {'id':'d','name':'Ada Example','platform':'facebook','account':'https://facebook.com/ada'}
        data = {'collected_at':'2026-12-14T12:00:00Z','posts':[
            {'authorLink':'https://www.facebook.com/ada','age':'October 10 at 10:30 AM','link':'https://www.facebook.com/ada/posts/11','text':'I got married!'},
            {'authorLink':'https://www.facebook.com/other','age':'1 hour ago','link':'https://www.facebook.com/other/posts/12','text':'Not Ada'}]}
        coverage, posts = watchlist.facebook_sample(target, data)
        self.assertEqual(coverage['status'], 'sampled')
        self.assertEqual(coverage['oldest_seen'][:10], '2026-10-10')
        self.assertEqual([p['text'] for p in posts], ['I got married!'])
        self.assertEqual(watchlist.facebook_sample(target, {**data, 'posts': []})[0]['status'], 'not-readable')

    def test_an_empty_facebook_read_says_why(self):
        target = {'id':'d','name':'Ada Example','platform':'facebook','account':'https://facebook.com/ada'}
        own = {'authorLink':'https://www.facebook.com/ada','age':'1 hour ago','link':'https://www.facebook.com/ada/posts/1','text':''}
        other = {'authorLink':'https://www.facebook.com/other','age':'1 hour ago','link':'https://www.facebook.com/other/posts/2','text':'Not Ada'}
        def status(posts, state='ok'):
            return watchlist.facebook_sample(target, {'collected_at':'2026-12-14T12:00:00Z','state':state,'posts':posts})[0]['status']
        self.assertEqual(status([], 'profile-unavailable'), 'profile-unavailable')
        self.assertEqual(status([other]), 'no-posts-of-their-own')
        self.assertEqual(status([own, other]), 'only-posts-without-words')
        self.assertEqual(status([{**own, 'text':'Hello', 'link':''}, other]), 'not-readable')  # a post was there and could not be kept
        self.assertEqual(status([{**own, 'text':'Hello'}]), 'sampled')


class ProfileTargets(unittest.TestCase):
    def plan(self, links):
        graph = sqlite3.connect(':memory:')
        graph.executescript('''CREATE TABLE contact (id TEXT PRIMARY KEY, name TEXT, norm TEXT, source TEXT);
            CREATE TABLE link (platform TEXT, account TEXT, contact_id TEXT, tier TEXT, evidence TEXT);''')
        graph.execute("INSERT INTO contact VALUES ('c1','Ada Example','ada example','t')")
        graph.executemany("INSERT INTO link VALUES (?,?,'c1',?,'name')", links)
        beeper = sqlite3.connect(':memory:')
        beeper.executescript('''CREATE TABLE participant_identifiers (account_id TEXT, participant_id TEXT, identifier TEXT, identifier_type TEXT);
            CREATE TABLE participants (account_id TEXT, id TEXT, full_name TEXT, is_self INT);''')
        return watchlist.targets({'people': [{'id': 'c1', 'name': 'Ada Example'}]}, {'c1': 'watch'}, graph, beeper)

    def test_recent_contacts_go_first_when_profiles_are_equally_due(self):
        older = {'id': 'older', 'platform': 'x', 'account': 'old'}
        recent = {'id': 'recent', 'platform': 'x', 'account': 'new'}
        contacts = {'older': '2026-01-01', 'recent': '2026-12-20'}
        self.assertEqual(watchlist.profile_order([older, recent], {}, contacts, []), [recent, older])
        checked = {('x', 'new'): {'checked_at': '2026-12-25T00:00:00Z'}}
        self.assertEqual(watchlist.profile_order([older, recent], checked, contacts, []), [older, recent])
        self.assertEqual(watchlist.profile_order([older, recent], checked, contacts, ['recent']), [recent, older])

    def test_linkedin_and_x_accounts_become_profile_targets(self):
        rows = {r['platform']: r for r in self.plan([('linkedin', 'ada-example-123', 'name_1to1'), ('x', 'adaexample', 'name_1to1')])}
        self.assertEqual((rows['linkedin']['account'], rows['x']['account']), ('ada-example-123', 'adaexample'))
        self.assertEqual({'facebook', 'instagram', 'bluesky', 'linkedin', 'x', 'tiktok'}, set(rows))

    def test_confirmed_instagram_and_tiktok_links_are_visited(self):
        rows = {r['platform']: r for r in self.plan([('instagram', 'adaexample', 'name_1to1'), ('tiktok', 'ada.example', 'name_alias')])}
        self.assertEqual((rows['instagram']['account'], rows['instagram']['status']), ('adaexample', 'not-checked'))
        self.assertEqual((rows['tiktok']['account'], rows['tiktok']['status']), ('ada.example', 'not-checked'))
        self.assertLessEqual({'instagram', 'tiktok', 'linkedin', 'x'}, set(watchlist.BROWSER_NETWORKS))
        self.assertNotIn('tiktok', {r['platform'] for r in self.plan([('tiktok', 'ada.example', 'ambiguous')]) if r['account']})

    def test_a_confirmed_instagram_link_and_the_same_beeper_username_are_one_account(self):
        graph = sqlite3.connect(':memory:')
        graph.executescript('''CREATE TABLE contact (id TEXT PRIMARY KEY, name TEXT, norm TEXT, source TEXT);
            CREATE TABLE link (platform TEXT, account TEXT, contact_id TEXT, tier TEXT, evidence TEXT);''')
        graph.execute("INSERT INTO contact VALUES ('c1','Ada Example','ada example','t')")
        graph.execute("INSERT INTO link VALUES ('instagram','adaexample','c1','id','x')")
        beeper = sqlite3.connect(':memory:')
        beeper.executescript('''CREATE TABLE participant_identifiers (account_id TEXT, participant_id TEXT, identifier TEXT, identifier_type TEXT);
            CREATE TABLE participants (account_id TEXT, id TEXT, full_name TEXT, is_self INT);''')
        beeper.execute("INSERT INTO participants VALUES ('instagram1','p','Ada Example',0)")
        beeper.execute("INSERT INTO participant_identifiers VALUES ('instagram1','p','AdaExample','username')")
        rows = {r['platform']: r for r in watchlist.targets({'people': [{'id': 'c1', 'name': 'Ada Example'}]}, {'c1': 'watch'}, graph, beeper)}
        self.assertEqual((rows['instagram']['account'], rows['instagram']['status']), ('adaexample', 'not-checked'))

    def test_ambiguous_names_never_become_targets(self):
        rows = {r['platform']: r for r in self.plan([('x', 'ada1', 'name_1to1'), ('x', 'ada2', 'name_1to1')])}
        self.assertEqual((rows['x']['account'], rows['x']['status']), (None, 'ambiguous'))

    def test_trailing_window_is_one_argument_for_every_network(self):
        self.assertEqual(watchlist.window_cutoff(datetime(2026, 12, 14, tzinfo=timezone.utc), 30).date().isoformat(), '2026-11-14')
        with self.assertRaises(ValueError):
            watchlist.window_cutoff(datetime(2026, 12, 14, tzinfo=timezone.utc), 0)


class BrowserSamples(unittest.TestCase):
    RAW = {'collected_at': '2026-12-14T12:00:00Z', 'status': [{'state': 'ok'}]}

    def test_linkedin_relative_ages_become_dated_posts_and_other_actors_are_ignored(self):
        target = {'id': 'a', 'name': 'Ada Example', 'platform': 'linkedin', 'account': 'ada-example-1'}
        raw = {**self.RAW, 'posts': [
            {'actor': 'ada-example-1', 'age': '2w', 'text': 'I started a new job today!', 'url': 'https://www.linkedin.com/in/ada-example-1/recent-activity/all/#lw-a'},
            {'actor': 'someone-else', 'age': '1d', 'text': 'Not Ada', 'url': 'https://www.linkedin.com/in/someone-else/recent-activity/all/#lw-b'},
            {'actor': 'ada-example-1', 'age': 'not an age', 'text': 'Undated', 'url': 'https://www.linkedin.com/in/ada-example-1/recent-activity/all/#lw-c'},
            {'actor': 'ada-example-1', 'age': '1d', 'text': '', 'url': 'https://www.linkedin.com/in/ada-example-1/recent-activity/all/#lw-d'}]}
        coverage, posts = watchlist.browser_sample(target, raw)
        self.assertEqual([(p['text'], p['at'][:10]) for p in posts], [('I started a new job today!', '2026-11-30')])
        self.assertEqual((coverage['status'], coverage['posts']), ('sampled', 1))

    def test_x_posts_keep_their_own_timestamps_and_empty_results_are_not_quiet(self):
        target = {'id': 'a', 'name': 'Ada Example', 'platform': 'x', 'account': 'adaexample'}
        raw = {**self.RAW, 'posts': [{'actor': 'adaexample', 'at': '2026-12-01T08:00:00.000Z', 'text': 'We moved to Austin!', 'url': 'https://x.com/adaexample/status/1'}]}
        coverage, posts = watchlist.browser_sample(target, raw)
        self.assertEqual((posts[0]['platform'], posts[0]['at'][:10]), ('x', '2026-12-01'))
        empty, none = watchlist.browser_sample(target, {**self.RAW, 'posts': []})
        self.assertEqual((empty['status'], none), ('no-posts-in-window', []))
        gated, _ = watchlist.browser_sample(target, {**self.RAW, 'status': [{'state': 'login_required'}], 'posts': []})
        self.assertEqual(gated['status'], 'login_required')

    def test_posts_older_than_the_window_are_depth_evidence_not_fresh_coverage(self):
        target = {'id': 'a', 'name': 'Ada Example', 'platform': 'linkedin', 'account': 'ada-example-1'}
        raw = {**self.RAW, 'posts': [{'actor': 'ada-example-1', 'age': '9yr', 'text': 'Old news', 'url': 'https://www.linkedin.com/in/ada-example-1/recent-activity/all/#lw-a'}]}
        cutoff = watchlist.window_cutoff(datetime(2026, 12, 14, 12, tzinfo=timezone.utc), 120)
        coverage, posts = watchlist.browser_sample(target, raw, cutoff)
        self.assertEqual(posts, [])
        self.assertEqual(coverage['status'], 'no-posts-in-window')
        self.assertEqual(coverage['oldest_seen'][:4], '2017')

    def test_readable_profile_with_nothing_recent_is_not_called_unreadable(self):
        target = {'id': 'a', 'name': 'Ada Example', 'platform': 'x', 'account': 'adaexample'}
        cutoff = watchlist.window_cutoff(datetime(2026, 12, 14, tzinfo=timezone.utc), 120)
        coverage, _ = watchlist.browser_sample(target, {**self.RAW, 'posts': []}, cutoff)
        self.assertEqual(coverage['status'], 'no-posts-in-window')
        gated, _ = watchlist.browser_sample(target, {**self.RAW, 'status': [{'state': 'not_found'}], 'posts': []}, cutoff)
        self.assertEqual(gated['status'], 'not_found')

    def test_tiktok_posts_become_dated_coverage_for_the_confirmed_account(self):
        target = {'id': 'd', 'name': 'Ada Example', 'platform': 'tiktok', 'account': 'janedoe'}
        raw = {**self.RAW, 'posts': [
            {'id': '7301', 'actor': 'janedoe', 'at': '2026-12-01T18:00:00.000Z', 'text': 'Kiln day', 'url': 'https://www.tiktok.com/@janedoe/video/7301'},
            {'id': '7302', 'actor': 'someoneelse', 'at': '2026-12-02T18:00:00.000Z', 'text': 'Not Jane', 'url': 'https://www.tiktok.com/@someoneelse/video/7302'}]}
        covered, posts = watchlist.browser_sample(target, raw, datetime(2026, 11, 1, tzinfo=timezone.utc))
        self.assertEqual((covered['status'], covered['posts']), ('sampled', 1))
        self.assertEqual([(p['platform'], p['actor'], p['text']) for p in posts], [('tiktok', 'janedoe', 'Kiln day')])

    def test_post_context_travels_with_the_post(self):
        target = {'id': 'a', 'name': 'Ada Example', 'platform': 'linkedin', 'account': 'ada-example-1'}
        context = {'kind': 'reshare', 'shared': {'author': 'Joe Shared', 'text': 'Original words'}, 'companies': [], 'people': [], 'photos': [], 'videos': 0}
        raw = {**self.RAW, 'posts': [
            {'actor': 'ada-example-1', 'age': '2w', 'text': 'My words', 'context': context, 'url': 'https://www.linkedin.com/in/ada-example-1/recent-activity/all/#lw-a'},
            {'actor': 'ada-example-1', 'age': '3w', 'text': 'No context', 'url': 'https://www.linkedin.com/in/ada-example-1/recent-activity/all/#lw-b'}]}
        _, posts = watchlist.browser_sample(target, raw)
        self.assertEqual(posts[0]['context'], context)
        self.assertNotIn('context', posts[1])

    def test_instagram_tagged_accounts_become_people_but_never_the_author(self):
        target = {'id': 'a', 'name': 'Ada Example', 'platform': 'instagram', 'account': 'adaexample'}
        raw = {**self.RAW, 'posts': [{'actor': 'adaexample', 'at': '2026-12-01T08:00:00.000Z', 'text': 'Day out', 'url': 'https://www.instagram.com/p/AAA/',
                                      'tagged': ['AdaExample', 'bo_tag']}]}
        _, posts = watchlist.browser_sample(target, raw)
        self.assertEqual(posts[0]['context']['people'], [{'name': '@bo_tag', 'url': 'https://www.instagram.com/bo_tag/'}])
        raw['posts'][0]['tagged'] = ['adaexample']
        self.assertNotIn('context', watchlist.browser_sample(target, raw)[1][0])


class ReadChecks(unittest.TestCase):
    TARGET = {'id': 'a', 'name': 'Ada Example', 'platform': 'linkedin', 'account': 'ada-example-1'}

    def post(self, text):
        return {'platform': 'linkedin', 'actor': 'ada-example-1', 'url': 'https://www.linkedin.com/in/ada-example-1/recent-activity/all/#lw-a',
                'text': text, 'at': '2026-12-01T12:00:00+00:00'}

    def covered(self, posts, status='sampled'):
        return {**self.TARGET, 'status': status, 'oldest_seen': min((p['at'] for p in posts), default=None), 'posts': len(posts)}

    def test_a_long_line_repeated_twice_in_a_row_is_flagged(self):
        posts = [self.post('Worth a read.\n\nExample Fund raises $10M today\nExample Fund raises $10M today\n\nexample.com'), self.post('Fine.')]
        self.assertEqual(watchlist.read_checks(self.covered(posts), posts, None), ['1 post with a line repeated twice in a row'])
        posts.append(posts[0])
        self.assertEqual(watchlist.read_checks(self.covered(posts), posts, None), ['2 posts with a line repeated twice in a row'])

    def test_short_or_separated_repeats_are_what_people_write(self):
        posts = [self.post('lol\nlol'), self.post('Example Fund raises $10M today\n\nExample Fund raises $10M today')]
        self.assertEqual(watchlist.read_checks(self.covered(posts), posts, None), [])

    def test_nothing_read_from_a_profile_that_had_posts_is_flagged(self):
        empty = self.covered([], 'no-posts-in-window')
        before = {**self.TARGET, 'status': 'sampled', 'oldest_seen': '2026-11-01T12:00:00+00:00'}
        self.assertEqual(watchlist.read_checks(empty, [], before), ['no posts read, though an earlier read found some'])
        self.assertEqual(watchlist.read_checks(empty, [], None), [])                                     # first read
        self.assertEqual(watchlist.read_checks(empty, [], {**before, 'oldest_seen': None}), [])          # never had any
        old_only = {**empty, 'oldest_seen': '2026-09-01T12:00:00+00:00'}                                  # read, just nothing recent
        self.assertEqual(watchlist.read_checks(old_only, [], before), [])
        self.assertEqual(watchlist.read_checks({**empty, 'status': 'login_required'}, [], before), [])     # already reported as a failure


class ReadDepth(unittest.TestCase):
    def test_a_profile_that_stays_empty_keeps_its_warning(self):
        warning = ['no posts read, though an earlier read found some']
        for status in ('no-posts-in-window', 'no_readable_posts', 'not-readable', 'no-posts-returned',
                       'no-posts-yet', 'no-posts-of-their-own', 'only-posts-without-words'):
            first = {'status': status, 'oldest_seen': None}
            self.assertEqual(watchlist.read_checks(first, [], {'oldest_seen': '2026-11-01T00:00:00+00:00'}), warning, status)
            second = {'status': status, 'oldest_seen': None}
            self.assertEqual(watchlist.read_checks(second, [], {**first, 'warnings': warning}), warning, status)

    def test_a_failed_read_in_between_does_not_forget_the_earlier_posts(self):
        failed = {'status': 'unavailable', 'oldest_seen': None}
        self.assertEqual(watchlist.read_checks(failed, [], {'oldest_seen': '2026-11-01T00:00:00+00:00'}), [])  # reported as a failure already
        self.assertEqual(len(watchlist.read_checks({'status': 'no_readable_posts', 'oldest_seen': None}, [], failed)), 1)


class Limits(unittest.TestCase):
    PLAN = [{'id': f'person {i}', 'name': f'Person {i}', 'platform': 'bluesky', 'account': f'did:{i}', 'status': 'not-checked'} for i in range(25)]

    def run_main(self, d, plan, bsky, *extra, candidates=()):
        os.chmod(d, 0o700)
        (d / 'review').write_text('{"people": []}')
        (d / 'decisions').write_text('{}')
        with mock.patch.object(watchlist, 'targets', return_value=plan), \
                mock.patch.object(watchlist, 'read_db', side_effect=lambda p: sqlite3.connect(':memory:')), \
                mock.patch.object(watchlist.watch_candidates, 'candidates', return_value=candidates), \
                mock.patch.object(watchlist.lw, 'bsky_posts', side_effect=bsky), redirect_stdout(io.StringIO()):
            watchlist.main(['--review', str(d / 'review'), '--decisions', str(d / 'decisions'), '--graph', str(d / 'g'),
                            '--beeper', str(d / 'b'), '--out', str(d / 'out.json'), '--profile', str(d), *extra])

    def test_every_limit_settings_allows_is_accepted(self):
        import settings
        field = settings.FIELDS['per_network']
        for limit in (field.lo, field.hi):
            reads = []
            with tempfile.TemporaryDirectory() as d:
                self.run_main(Path(d), self.PLAN, lambda account, *_: reads.append(account) or [], '--per-network', str(limit))
            self.assertEqual(len(reads), limit)

    def test_profiles_already_read_survive_a_run_that_is_cut_short(self):
        def bsky(account, *_):
            if account == 'did:1':
                raise KeyboardInterrupt
            return [{'platform': 'bluesky', 'actor': account, 'at': (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat(), 'text': 'Hello', 'url': 'https://bsky.app/profile/a/post/1'}]
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(KeyboardInterrupt):
                self.run_main(Path(d), self.PLAN[:3], bsky)
            saved = json.loads((Path(d) / 'out.json').read_text())
        self.assertEqual([p['actor'] for p in saved['posts']], ['did:0'])
        self.assertEqual([r['status'] for r in saved['coverage']], ['sampled', 'not-checked', 'not-checked'])

    def candidate(self, i, day):
        return {'norm': f'cand {i}', 'name': f'Cand {i}', 'last_contact': f'2026-12-{day:02}', 'accounts': [('bluesky', f'did:c{i}')]}

    def test_people_you_might_watch_get_a_bounded_look_kept_apart_from_watched_posts(self):
        def bsky(account, *_):
            at = datetime.now(timezone.utc)
            return [{'platform': 'bluesky', 'actor': account, 'at': (at - timedelta(hours=n)).isoformat(), 'text': f'Post {n}', 'url': f'https://bsky.app/profile/{account}/post/{n}'} for n in (3, 1, 2)]
        found = [self.candidate(i, i + 1) for i in range(watchlist.PREVIEWS_PER_RUN + 3)]
        with tempfile.TemporaryDirectory() as d:
            self.run_main(Path(d), [], bsky, candidates=found)
            first = json.loads((Path(d) / 'out.json').read_text())
            self.run_main(Path(d), [], bsky, candidates=found)
            second = json.loads((Path(d) / 'out.json').read_text())
            self.run_main(Path(d), [], bsky, candidates=found[:1])
            third = json.loads((Path(d) / 'out.json').read_text())
        self.assertEqual((first['coverage'], first['posts']), ([], []))
        self.assertEqual(len(first['previews']), watchlist.PREVIEWS_PER_RUN)
        self.assertNotIn('cand 0', [p['norm'] for p in first['previews']])                 # most recently contacted first
        self.assertEqual([p['text'] for p in first['previews'][0]['posts']], ['Post 1', 'Post 2'])
        self.assertEqual(len(second['previews']), len(found))                              # then the rest; nobody twice in a week
        self.assertEqual([p['norm'] for p in third['previews']], ['cand 0'])               # decided people are dropped

    def test_one_account_per_person_before_a_second_for_anyone(self):
        two = {**self.candidate(1, 20), 'accounts': [('x', 'one'), ('linkedin', 'one'), ('instagram', 'a'), ('instagram', 'b'), ('thereal', '5')]}
        got = watchlist.preview_targets([two, self.candidate(2, 10)], {}, datetime(2026, 12, 28, tzinfo=timezone.utc))
        self.assertEqual([(t['id'], t['platform']) for t in got], [('cand 1', 'linkedin'), ('cand 2', 'bluesky'), ('cand 1', 'x')])  # two Instagram matches: not certain, skipped
