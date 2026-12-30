import json
import re
import sqlite3
from contextlib import closing
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


import test_zeitgeist  # loads scripts onto sys.path
import graph_store
import pilot
import zeitgeist

ROOT = Path(__file__).resolve().parents[1]
NOW = '2026-12-14T12:00:00Z'


class LiveJudgment(unittest.TestCase):
    def test_declined_post_uses_rules_and_keeps_live_scoring_enabled(self):
        from unittest.mock import patch

        post = dict(platform='bluesky', person='ada', url='https://bsky.app/post/1', at=NOW, text='Hello')
        stats = dict(cached=0, live=0, pending=0, error=None)
        now = pilot.lw.stamp(NOW)
        declined = dict(cached=False, declined=True, label='unjudged', tier='unjudged')
        scored = dict(cached=False, label='work', tier='surface')
        with closing(sqlite3.connect(':memory:')) as db, patch.object(
                pilot.judge, 'judge', side_effect=[declined, scored]) as scorer:
            self.assertEqual(pilot.classify(post, now, db, stats), pilot.classify(post, now, None))
            self.assertEqual(pilot.classify(post, now, db, stats), ('work', 'surface'))
            self.assertTrue(scorer.call_args.kwargs['allow_live'])
        self.assertEqual((stats['declined'], stats['pending'], stats['error']), (1, 0, None))

    def test_new_and_changed_text_get_judged_once_and_hub_never_does(self):
        from unittest.mock import patch
        db = sqlite3.connect(':memory:')
        now = pilot.lw.stamp(NOW)
        post = dict(platform='bluesky', person='Ada', url='https://bsky.app/post/1', at=NOW, text='Original')
        stats = dict(cached=0, live=0, pending=0, error=None)
        with patch.object(pilot.judge, 'load_key', return_value='fixture'), patch.object(
                pilot.judge, 'call_model', return_value={'work': .99}) as model:
            def run(**changes):
                return pilot.classify({**post, **changes}, now, db, stats)
            self.assertEqual(run(), ('work', 'surface'))
            self.assertEqual(run(), ('work', 'surface'))
            self.assertEqual(run(text='Edited'), ('work', 'surface'))
            self.assertNotEqual(run(platform='thereal'), ('work', 'surface'))
            self.assertEqual(model.call_count, 2)
        self.assertEqual((stats['live'], stats['cached']), (2, 1))
        db.close()

    def test_outage_leaves_posts_pending_and_retries_next_run(self):
        from unittest.mock import patch
        pilot.judge._jev_down = ''
        self.addCleanup(setattr, pilot.judge, '_jev_down', '')
        db = sqlite3.connect(':memory:')
        now = pilot.lw.stamp(NOW)
        post = dict(platform='bluesky', person='Ada', url='https://bsky.app/post/1', at=NOW, text='New')
        stats = dict(cached=0, live=0, pending=0, error=None)
        with patch.object(pilot.judge, 'load_key', return_value='fixture'), patch.object(
                pilot.judge, 'call_apple_model', side_effect=RuntimeError('unavailable')), patch.object(
                pilot.judge, 'call_model', side_effect=[TimeoutError(), {'work': .99}]) as model:
            self.assertEqual(pilot.classify(post, now, db, stats), ('unjudged', 'unjudged'))
            self.assertEqual(pilot.classify(post, now, db, stats), ('unjudged', 'unjudged'))
            self.assertEqual(model.call_count, 1)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM judgment').fetchone()[0], 0)
            pilot.judge._jev_down = ''  # the next run is a new process
            self.assertEqual(pilot.classify(post, now, db, dict(cached=0, live=0, pending=0, error=None)), ('work', 'surface'))
        db.close()


class ScoredBy(unittest.TestCase):
    def stats(self, *results):
        from unittest.mock import patch
        post = dict(platform='bluesky', person='ada', url='https://bsky.app/post/1', at=NOW, text='Hello')
        stats = dict(cached=0, live=0, pending=0, error=None)
        with closing(sqlite3.connect(':memory:')) as db, patch.object(pilot.judge, 'judge', side_effect=results) as scorer:
            for _ in results:
                pilot.classify(post, pilot.lw.stamp(NOW), db, stats)
        self.asked = [c.kwargs['rescore'] for c in scorer.call_args_list]
        return stats

    def test_the_page_says_which_model_scored_and_why_jev_did_not(self):
        scored = dict(label='work', tier='surface')
        stats = self.stats({**scored, 'cached': True, 'model': pilot.judge.APPLE_MODEL}, {**scored, 'cached': False, 'model': pilot.judge.MODEL, 'rescored': True},
                           dict(cached=False, declined=True, label='unjudged', tier='unjudged'))
        stats['jev_down'] = 'HTTP 429 (rate limited or usage exhausted)'
        text = pilot.judgment_status(stats)
        for part in ('Jev 1', 'Apple Intelligence 1', 'built-in rules 1', '1 earlier Apple Intelligence score redone by Jev', 'Jev unavailable: HTTP 429'):
            self.assertIn(part, text)
        self.assertNotIn('Jev highlights', text)

    def test_rescoring_is_bounded_per_run(self):
        redone = dict(label='work', tier='surface', cached=False, model=pilot.judge.MODEL, rescored=True)
        self.stats(*[redone] * (pilot.RESCORES_PER_RUN + 1))
        self.assertEqual(self.asked, [True] * pilot.RESCORES_PER_RUN + [False])


class Closeness(unittest.TestCase):
    def test_longer_and_more_recent_contact_is_closer(self):
        from datetime import date
        import connected
        row = lambda name, months, last: {'id': name + last, 'name': name, 'direct_months': months, 'last_contact': last}
        got = connected.closeness({'people': [row('Close Friend', 20, '2026-12-13'), row('Close Friend', 10, '2026-01-01'), row('New Friend', 1, '2026-12-13'),
                                              row('Old Friend', 20, '2023-01-01'), {'id': 'c', 'name': 'Calendar Only', 'direct_months': 0}]}, date(2026, 12, 14))
        self.assertGreater(got['close friend'], got['new friend'])
        self.assertGreater(got['new friend'], got['old friend'] - .5)
        self.assertGreater(got['close friend'], got['old friend'])
        self.assertNotIn('calendar only', got)
        self.assertTrue(all(0 <= v <= 1 for v in got.values()))
        self.assertGreater(got['close friend'], .95)

    def test_the_closer_person_ranks_first_for_the_same_kind_of_news(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            p.chmod(0o700)
            names = ['Ada Example', 'Bo Example']
            with graph_store.connect(p / 'graph.db') as db:
                graph_store.ingest_contacts(db, [(n, n) for n in names], 'test')
                graph_store.ingest_connections(db, 'instagram', 'following', [(n, n.split()[0].lower()) for n in names], NOW)
                graph_store.crossref(db)
            (p / 'review.json').write_text(json.dumps({'people': [
                {'id': 'a', 'name': 'Ada Example', 'direct_months': 1, 'first_contact': '2025-01-01', 'last_contact': '2025-01-01'},
                {'id': 'b', 'name': 'Bo Example', 'direct_months': 24, 'first_contact': '2024-01-01', 'last_contact': '2026-12-13'}]}))
            (p / 'ig.json').write_text(json.dumps({'status': 'sampled', 'collected_at': NOW, 'posts': [
                {'actor': a, 'url': f'https://www.instagram.com/p/{a}/', 'at': NOW, 'text': 'I got promoted!'} for a in ('ada', 'bo')]}))
            r = subprocess.run([sys.executable, str(ROOT / 'last-watch'), 'pilot', '--graph', str(p / 'graph.db'), '--state', str(p / 'h.db'), '--as-of', NOW,
                                '--json', '--review', str(p / 'review.json'), '--decisions', str(p / 'none.json'), '--instagram-following', str(p / 'ig.json')],
                               text=True, capture_output=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual([i['name'] for i in json.loads(r.stdout)['items']], ['Bo Example', 'Ada Example'])


class Pilot(unittest.TestCase):
    def test_an_enabled_source_that_cannot_be_read_fails_the_run_but_still_builds_the_page(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            p.chmod(0o700)
            with graph_store.connect(p / 'graph.db') as db:
                graph_store.ingest_contacts(db, [('a', 'Ada Example')], 'test')
                graph_store.crossref(db)
            broken = p / 'instagram.json'
            broken.write_text(json.dumps({'status': 'unavailable', 'posts': []}))
            for extra, name in ((['--facebook-capture', str(p / 'missing.json')], 'Facebook'), (['--instagram-following', str(broken)], 'Instagram')):
                page = p / f'{name}.html'
                r = subprocess.run([sys.executable, str(ROOT / 'last-watch'), 'pilot', '--graph', str(p / 'graph.db'), '--state', str(p / 'history.db'),
                                    '--as-of', NOW, '--dashboard', str(page), *extra], text=True, capture_output=True)
                self.assertEqual(r.returncode, 1, name)
                self.assertIn(f'Not read: {name} (', r.stderr)
                self.assertRegex(page.read_text(), rf'<strong>{name}</strong> — [^<]*(No such file|FileNotFoundError|no readable feed posts)')

    def test_bluesky_with_nobody_matched_is_not_a_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            p.chmod(0o700)
            graph_store.connect(p / 'graph.db').close()
            data = self.pilot_cmd(p, '--bluesky')
            self.assertEqual(data['coverage']['bluesky']['status'], 'no matched accounts')
            self.assertNotIn('error', data['coverage']['bluesky'])

    def test_instagram_feed_posts_from_linked_people_nobody_watches_are_kept(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            p.chmod(0o700)
            with graph_store.connect(p / 'graph.db') as db:
                graph_store.ingest_contacts(db, [('a', 'Ada Example'), ('b', 'Bo Example')], 'test')
                graph_store.ingest_connections(db, 'instagram', 'following', [('Ada Example', 'ada'), ('Bo Example', 'bo')], NOW)
                graph_store.crossref(db)
            feed, profiles = p / 'ig.json', p / 'profiles.json'
            feed.write_text(json.dumps({'status': 'sampled', 'collected_at': NOW, 'posts': [
                {'actor': a, 'url': f'https://www.instagram.com/p/{a}/', 'at': NOW, 'text': 'I got promoted!'} for a in ('ada', 'bo', 'stranger')]}))
            # A watched person's own account mapping wins over the graph's.
            profiles.write_text(json.dumps({'posts': [], 'coverage': [{'account': 'bo', 'id': 'cy example', 'name': 'Cy Example', 'platform': 'instagram', 'status': 'not-checked'}]}))
            data = self.pilot_cmd(p, '--instagram-following', str(feed), '--profile-data', str(profiles))
            self.assertEqual(data['coverage']['instagram']['matched'], 2)
            self.assertEqual({i['name'] for i in data['items']}, {'Ada Example', 'Cy Example'})

    def pilot_cmd(self, p, *extra):
        cmd = [sys.executable, str(ROOT / 'last-watch'), 'pilot', '--graph', str(p / 'graph.db'), '--state', str(p / 'history.db'),
               '--as-of', NOW, '--json', *extra]
        result = subprocess.run(cmd, text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_result_file_matches_the_json_output_and_is_owner_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            self.graph(p)
            out = p / 'latest-result.json'
            printed = self.pilot_cmd(p, '--result', str(out))
            self.assertEqual(json.loads(out.read_text()), printed)
            self.assertEqual(out.stat().st_mode & 0o777, 0o600)

    def graph(self, p):
        with graph_store.connect(p / 'graph.db') as db:
            graph_store.ingest_contacts(db, [('a', 'Ada Example')], 'test')
            graph_store.crossref(db)

    def test_trailing_window_days_controls_how_far_back_posts_are_kept(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            self.graph(p)
            profiles = p / 'profiles.json'
            profiles.write_text(json.dumps({'coverage': [{'account': 'ada-example-1', 'id': 'ada example', 'name': 'Ada Example', 'platform': 'linkedin', 'status': 'sampled'}],
                'posts': [{'platform': 'linkedin', 'actor': 'ada-example-1', 'url': 'https://www.linkedin.com/feed/update/urn:li:activity:1/', 'at': '2026-12-10T12:00:00Z', 'text': 'I got promoted!'},
                          {'platform': 'linkedin', 'actor': 'ada-example-1', 'url': 'https://www.linkedin.com/feed/update/urn:li:activity:2/', 'at': '2026-10-10T12:00:00Z', 'text': 'I got married!'}]}))
            wide = self.pilot_cmd(p, '--profile-data', str(profiles))
            self.assertEqual(len(wide['items']) + len(wide['catch_up']), 2)
            narrow = self.pilot_cmd(p, '--profile-data', str(profiles), '--window-days', '30')
            self.assertEqual(len(narrow['items']) + len(narrow['catch_up']), 1)
            with sqlite3.connect(p / 'history.db') as db:
                self.assertEqual(db.execute('SELECT count(*) FROM history').fetchone()[0], 1)

    def test_nonpositive_window_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            self.graph(p)
            result = subprocess.run([sys.executable, str(ROOT / 'last-watch'), 'pilot', '--graph', str(p / 'graph.db'), '--state', str(p / 'h.db'),
                                     '--as-of', NOW, '--window-days', '0'], text=True, capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('window', result.stderr)

    def test_dashboard_dates_follow_display_zone_without_changing_stored_instant(self):
        cases = [('2026-12-13T07:39:09.919000+00:00', '2026-12-12'),
                 ('2026-07-13T07:30:00+00:00', '2026-07-13')]
        posts = [dict(person='ada', name='Ada Example', platform='facebook', at=at,
                      text='Sample post', url=f'https://example.com/{day}') for at, day in cases]
        result = dict(generated_at=NOW, items=[], catch_up=[], coverage={}, trending_status='No news.',
                      collected_posts=posts)
        html = pilot.dashboard(result, 1, [])
        for at, day in cases:
            self.assertIn(f'<time datetime="{at}">{day}</time>', html)
        self.assertIn(f'<time datetime="{cases[0][0]}">2026-12-13</time>', pilot.dashboard(result, 1, [], 'UTC'))

    def test_dashboard_groups_by_identity_with_contact_links_once_and_post_actions_independent(self):
        def post(person, platform, day):
            return dict(person=person, name='Ada Example', platform=platform, at=f'2026-12-{day}T12:00:00Z',
                        text=f'Post on {day}', url=f'https://example.com/{day}')

        newest = post('ada', 'instagram', 14)
        same_name = post('another-ada', 'facebook', 13)
        older = post('ada', 'bluesky', 12)
        result = dict(generated_at=NOW, items=[], catch_up=[], coverage={}, trending_status='No news.',
                      collected_posts=[older, same_name, newest], routes={'ada': {'email': 'ada@example.com'}})
        html = pilot.dashboard(result, 2, [])
        groups = html.split('<section data-person-posts ')[1:]
        self.assertEqual(len(groups), 2)
        self.assertEqual([g.count('Open Beeper') for g in groups], [1, 1])
        self.assertEqual([g.count('data-action="irrelevant"') for g in groups], [2, 1])
        self.assertIn('mailto:ada@example.com', groups[0])
        self.assertNotIn('mailto:ada@example.com', groups[1])
        self.assertLess(groups[0].index('Post on 14'), groups[0].index('Post on 12'))
        self.assertIn('Post on 13', groups[1])

    def test_two_accounts_for_one_contact_cannot_supply_a_third_voice(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.executescript(graph_store.SCHEMA)
        graph_store.ingest_contacts(db, [('a', 'Ada Example'), ('b', 'Ben Example')], 'test')
        graph_store.ingest_connections(db, 'facebook', 'friend', [('Ada Example', 'https://facebook.com/ada'), ('Ben Example', 'https://facebook.com/ben')], NOW)
        graph_store.ingest_connections(db, 'bluesky', 'following', [('Ada Example', 'did:plc:ada')], NOW)
        graph_store.crossref(db)
        people = pilot.known_people(db, set())
        recent = [{**test_zeitgeist.QUAKE[1], 'person': person, 'name': name, 'platform': platform}
                  for (platform, _), (person, name) in people.items()]
        self.assertEqual(len(recent), 3)
        self.assertEqual(len({p['person'] for p in recent}), 2)
        self.assertEqual(zeitgeist.detect(test_zeitgeist.HIST + recent, test_zeitgeist.NOW)['stories'], [])

    def test_repeatable_capture_import_and_missing_source_not_quiet(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            with graph_store.connect(p / 'graph.db') as db:
                graph_store.ingest_contacts(db, [('a','Ada Example')], 'test')
                graph_store.ingest_connections(db, 'facebook', 'friend', [('Ada Example','https://facebook.com/ada')], NOW)
                graph_store.crossref(db)
            sample = dict(author='Ada Example', authorLink='https://www.facebook.com/ada/', age='an hour ago', text='I started a new job today!', link='https://www.facebook.com/ada/posts/123')
            feed = p / 'feed.json'
            older = {**sample, 'age': 'October 10 at 10:30 AM', 'text': 'I got married!', 'link': 'https://www.facebook.com/ada/posts/789'}
            feed.write_text(json.dumps({'source':'facebook_friends_feed','collected_at':NOW,'posts':[sample, sample, older, {**sample, 'authorLink':'https://www.facebook.com/somebody', 'link':'https://www.facebook.com/somebody/posts/456'}]}))
            page = p / 'index.html'
            cmd = [sys.executable, str(ROOT / 'last-watch'), 'pilot', '--graph', str(p / 'graph.db'), '--state', str(p / 'history.db'), '--as-of', NOW, '--dashboard', str(page), '--facebook-capture', str(feed), '--json']
            def run(command, code=0):
                result = subprocess.run(command, text=True, capture_output=True)
                self.assertEqual(result.returncode, code, result.stderr)
                return result.stdout
            first = run(cmd)
            self.assertEqual(first, run(cmd))
            data = json.loads(first)
            self.assertEqual(len(data['items']), 1)
            self.assertEqual(data['coverage']['facebook']['matched'], 2)
            self.assertEqual(data['coverage']['bluesky']['status'], 'not-run')
            html = page.read_text()
            self.assertIn('Matched contacts: <strong>1</strong>', html)
            self.assertIn('<h2>Posts</h2>', html)
            self.assertIn('Facebook', html)
            self.assertIn('Bluesky', html)
            self.assertIn('Original post on Facebook', html)
            self.assertIn('Highlights only', html)
            self.assertEqual(html.count('I got married!'), 1)
            self.assertLess(html.index('I started a new job today!'), html.index('I got married!'))
            self.assertIn('Instagram: collector not run', html)
            self.assertIn('href="https://www.facebook.com/ada/posts/123" target="_blank" rel="noopener noreferrer"', html)

            self.assertIn('No trending news found in the sources checked.', html)
            self.assertIn('https://www.facebook.com/ada/posts/789', html)
            self.assertEqual([row['url'] for row in data['catch_up']], [older['link']])
            with sqlite3.connect(p / 'history.db') as db:
                self.assertEqual(db.execute('SELECT count(*) FROM history').fetchone()[0], 2)
            failed = json.loads(run(cmd[:-3] + ['--facebook-capture', str(p / 'missing.json'), '--json'], code=1))
            self.assertEqual(failed['coverage']['facebook']['status'], 'stale')
            self.assertEqual(failed['items'], [])
            self.assertIn('No fresh contact posts available to evaluate.', page.read_text())
            self.assertIn('Not enough fresh coverage to assess trending news.', page.read_text())
            expanded = 'I started a new job today! ' + ('Some background. ' * 20) + 'This is the part after the fold.'
            feed.write_text(json.dumps({'source': 'facebook_friends_feed', 'collected_at': NOW, 'posts': [{**sample, 'text': expanded}]}))
            run(cmd)
            html = page.read_text()
            self.assertNotIn('Read full post', html)
            self.assertNotIn('<details>', html.split('<article', 1)[1])
            self.assertEqual(html.count('This is the part after the fold.'), 1)
            self.assertEqual(html.count('I started a new job today!'), 1)
            feed.write_text(json.dumps({'source': 'facebook_friends_feed', 'collected_at': NOW, 'posts': [sample]}))
            run(cmd)
            self.assertIn('This is the part after the fold.', page.read_text())
            profiles = p / 'profiles.json'
            profiles.write_text(json.dumps({'coverage':[{'account':'ada','id':'ada example','name':'Ada Example','platform':'instagram','status':'not-checked'}],'posts':[]}))
            ig = p / 'instagram.json'
            ig.write_text(json.dumps({'status':'sampled','collected_at':NOW,'posts':[
                {'actor':'ada','url':'https://www.instagram.com/p/test1/','at':NOW,'text':'I got promoted!'},
                {'actor':'unmatched','url':'https://www.instagram.com/p/test2/','at':NOW,'text':'I got promoted!'}]}))
            data = json.loads(run(cmd + ['--profile-data',str(profiles),'--instagram-following',str(ig)]))
            self.assertEqual(data['coverage']['instagram']['matched'], 1)
            self.assertEqual(data['coverage']['instagram']['examined'], 2)
            self.assertIn('https://www.instagram.com/p/test1/', page.read_text())
            self.assertNotIn('https://www.instagram.com/p/test2/', page.read_text())
            ig.write_text(json.dumps({'status':'sampled','collected_at':NOW,'posts':[
                {'actor':'ada','url':'https://www.instagram.com/p/test1/','at':NOW,'text':'I got promoted!',
                 'context':{'kind':None,'shared':None,'companies':[],'people':[],'photos':[],'videos':1,'note':'At Seattle'}}]}))
            run(cmd + ['--profile-data',str(profiles),'--instagram-following',str(ig)])
            self.assertIn('At Seattle', page.read_text())
            self.assertIn('1 video (not captured)', page.read_text())

    CTX = {'kind': 'reshare',
           'shared': {'author': 'Joe <Shared>', 'author_url': 'https://www.linkedin.com/in/joe-shared', 'headline': 'CEO at Acme', 'age': '3w',
                      'text': 'Excellent week in New York.\nBoard met on Monday.', 'url': 'https://www.linkedin.com/feed/update/urn:li:share:111'},
           'companies': [{'name': 'Acme', 'url': 'https://www.linkedin.com/company/acme-co'}, {'name': 'Capital Fund', 'url': 'https://www.linkedin.com/company/capital-fund'}],
           'people': [{'name': f'Person {i}', 'url': f'https://www.linkedin.com/in/person-{i}'} for i in range(1, 4)],
           'photos': [{'alt': '', 'url': 'https://media.licdn.com/dms/image/v2/C/feedshare-shrink_160/x?e=1798675200', 'expires': '2026-12-31T00:00:00.000Z'}],
           'videos': 0}

    def linkedin_html(self, context, as_of=NOW):
        post = dict(person='ada', name='Ada Example', platform='linkedin', at='2026-12-10T12:00:00Z', text='My own words about the quarter.',
                    url='https://www.linkedin.com/in/ada-example-1/recent-activity/all/#lw-a', context=context)
        result = dict(generated_at=as_of, items=[], catch_up=[], coverage={}, trending_status='No news.', collected_posts=[post])
        return pilot.dashboard(result, 1, [])

    def test_reshare_context_restores_the_shared_post_companies_people_and_photo(self):
        html = self.linkedin_html(self.CTX)
        article = html.split('<article')[1].split('</article>')[0]
        self.assertIn('Reshared a post by', article)
        self.assertIn('Joe &lt;Shared&gt;', article)                       # escaped
        self.assertIn('CEO at Acme', article)
        self.assertLess(article.index('My own words'), article.index('Excellent week in New York.'))
        self.assertIn('Board met on Monday.', article)                       # line breaks kept
        self.assertIn('href="https://www.linkedin.com/feed/update/urn:li:share:111"', article)
        self.assertIn('Companies:', article)
        self.assertIn('href="https://www.linkedin.com/company/capital-fund"', article)
        self.assertIn('3 people tagged', article)
        self.assertIn('<details open data-tagged-people><summary>3 people tagged</summary>', article)  # visible initially, still collapsible
        self.assertIn('1 photo', article)
        self.assertIn('href="https://media.licdn.com/dms/image/v2/C/feedshare-shrink_160/x?e=1798675200"', article)
        self.assertIn('link expires 2026-12-31', article)

    def test_expired_photo_links_are_not_offered_and_foreign_hosts_are_never_linked(self):
        expired = self.linkedin_html(self.CTX, as_of='2027-01-05T12:00:00Z')
        self.assertIn('1 photo', expired)
        self.assertNotIn('media.licdn.com', expired)
        bad = {**self.CTX, 'companies': [{'name': 'Evil', 'url': 'https://evil.example/company/x'}],
               'shared': {**self.CTX['shared'], 'url': 'javascript:alert(1)'},
               'photos': [{'alt': '', 'url': 'https://evil.example/p.jpg', 'expires': None}]}
        html = self.linkedin_html(bad)
        self.assertNotIn('evil.example', html)
        self.assertNotIn('javascript:', html)
        self.assertIn('Evil', html)                                          # name still shown as text

    ARTICLE = {'kind': None, 'shared': None, 'companies': [], 'people': [], 'photos': [], 'videos': 0,
               'article': {'title': 'Example Fund <raises> $10M', 'site': 'example.com', 'url': 'https://www.example.com/news/story?utm_source=linkedin&id=7'}}

    def test_an_article_card_shows_its_title_and_a_link_named_for_where_it_goes(self):
        article = self.linkedin_html(self.ARTICLE).split('<article')[1].split('</article>')[0]
        self.assertIn('Shared an article: <strong>Example Fund &lt;raises&gt; $10M</strong>', article)
        self.assertIn('href="https://www.example.com/news/story?id=7"', article)                     # trackers removed
        self.assertIn('>example.com</a>', article)                                                   # labelled with its own host
        self.assertLess(article.index('My own words'), article.index('Shared an article'))

    def test_an_article_link_is_offered_only_for_https_and_labelled_by_its_real_host(self):
        for url in ('http://example.com/a', 'javascript:alert(1)', '', 'https://user:pw@example.com/a'):
            html = self.linkedin_html({**self.ARTICLE, 'article': {**self.ARTICLE['article'], 'url': url}})
            article = html.split('<article')[1].split('</article>')[0]
            self.assertIn('Shared an article: <strong>', article)
            self.assertNotIn('example.com/a', article)
            self.assertNotIn('javascript:', article)
        spoof = {**self.ARTICLE, 'article': {**self.ARTICLE['article'], 'site': 'bank.example', 'url': 'https://evil.example/x'}}
        article = self.linkedin_html(spoof).split('<article')[1].split('</article>')[0]
        self.assertIn('>evil.example</a>', article)                                                  # never the captured site name

    def test_copied_linkedin_permalink_keeps_saved_post_identity(self):
        permalink = 'https://lnkd.in/p/example'
        html = self.linkedin_html({'permalink': permalink})
        self.assertIn(f'href="{permalink}" target="_blank" rel="noopener noreferrer">Original post on LinkedIn', html)
        self.assertIn('data-url="https://www.linkedin.com/in/ada-example-1/recent-activity/all/#lw-a"', html)
        self.assertIn('LinkedIn activity page (no direct post link)',
                      self.linkedin_html({'permalink': 'https://lnkd.in.evil.example/p/example'}))

    def test_the_judge_reads_the_article_title_with_the_post(self):
        post = dict(platform='linkedin', person='Ada', url='https://www.linkedin.com/in/ada/recent-activity/all/#lw-a', at=NOW,
                    text='So proud of her!', context=self.ARTICLE)
        self.assertEqual(pilot.judged_text(post), 'So proud of her!\n\nShared article: Example Fund <raises> $10M')
        self.assertEqual(pilot.judged_text({**post, 'context': None}), 'So proud of her!')
        self.assertEqual(pilot.judged_text({**post, 'context': {**self.ARTICLE, 'article': None}}), 'So proud of her!')

    def test_read_checks_are_listed_on_the_dashboard_and_on_the_profile_line(self):
        profiles = [{'name': 'Ada Example', 'platform': 'linkedin', 'status': 'sampled', 'checked_at': '2026-12-16T15:00:00+00:00',
                     'warnings': ['1 post with a line repeated twice in a row']},
                    {'name': 'Bo Example', 'platform': 'x', 'status': 'sampled', 'checked_at': '2026-12-16T15:00:00+00:00'}]
        result = dict(generated_at=NOW, items=[], catch_up=[], coverage={}, trending_status='No news.', collected_posts=[], profiles=profiles)
        html = pilot.dashboard(result, 1, [])
        self.assertIn('<h2>Read checks</h2>', html)
        self.assertIn('Ada Example · LinkedIn, read 2026-12-16: 1 post with a line repeated twice in a row', html)
        self.assertLess(html.index('<h2>Read checks</h2>'), html.index('<h2>Source coverage</h2>'))
        self.assertEqual(pilot.read_check_lines(result), ['Ada Example · LinkedIn, read 2026-12-16: 1 post with a line repeated twice in a row'])
        self.assertNotIn('<h2>Read checks</h2>', pilot.dashboard({**result, 'profiles': profiles[1:]}, 1, []))

    def test_note_context_is_shown_as_escaped_plain_text_for_any_network(self):
        post = dict(person='ada', name='Ada Example', platform='facebook', at='2026-12-10T12:00:00Z', text='Words.',
                    url='https://www.facebook.com/ada/posts/1', context={'kind': None, 'shared': None, 'companies': [], 'people': [], 'photos': [],
                                                                         'videos': 0, 'note': 'Posted to <b>Sanaz</b>'})
        result = dict(generated_at=NOW, items=[], catch_up=[], coverage={}, trending_status='No news.', collected_posts=[post])
        article = pilot.dashboard(result, 1, []).split('<article')[1].split('</article>')[0]
        self.assertIn('Posted to &lt;b&gt;Sanaz&lt;/b&gt;', article)
        self.assertNotIn('<b>', article)

    def test_facebook_author_line_becomes_context_through_the_feed_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            with graph_store.connect(p / 'graph.db') as db:
                graph_store.ingest_contacts(db, [('a', 'Ada Example')], 'test')
                graph_store.ingest_connections(db, 'facebook', 'friend', [('Ada Example', 'https://facebook.com/ada')], NOW)
                graph_store.crossref(db)
            feed = p / 'feed.json'
            feed.write_text(json.dumps({'source': 'facebook_friends_feed', 'collected_at': NOW, 'posts': [
                dict(author='Ada Example is with Bob Smith and 3 others.', authorLink='https://www.facebook.com/ada/', age='an hour ago',
                     text='Great day!', link='https://www.facebook.com/ada/posts/1')]}))
            self.pilot_cmd(p, '--facebook-capture', str(feed), '--dashboard', str(p / 'index.html'))
            self.assertIn('With Bob Smith and 3 others', (p / 'index.html').read_text())

    def test_posts_without_context_render_exactly_as_before(self):
        article = self.linkedin_html(None).split('<article')[1].split('</article>')[0]
        for word in ('Reshared', 'Companies:', 'tagged', 'photo'):
            self.assertNotIn(word, article)

    def test_context_is_stored_replaces_flattened_text_and_never_duplicates_a_post(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            self.graph(p)
            base = 'https://www.linkedin.com/in/ada-example-1/recent-activity/all/'
            cover = [{'account': 'ada-example-1', 'id': 'ada example', 'name': 'Ada Example', 'platform': 'linkedin', 'status': 'sampled'}]
            def profiles(url, text, context=None):
                post = {'platform': 'linkedin', 'actor': 'ada-example-1', 'url': url, 'at': '2026-12-10T12:00:00Z', 'text': text}
                if context:
                    post['context'] = context
                path = p / 'profiles.json'
                path.write_text(json.dumps({'coverage': cover, 'posts': [post]}))
                return str(path)
            # Old collector: flattened commentary + shared text under a hash of the flattened text.
            self.pilot_cmd(p, '--profile-data', profiles(base + '#lw-old', 'Congrats Joe! Joe Shared CEO at Acme Excellent week in New York. Board met on Monday.'))
            quote_url = self.CTX['shared']['url']
            self.pilot_cmd(p, '--profile-data', profiles(quote_url + '/',
                           'Congrats Joe! … more Joe Shared • 2nd CEO at Acme 3w • Excellent week in New York. Board met on Monday.'))
            # New collector: commentary only, so the hash differs, with context attached.
            data = self.pilot_cmd(p, '--profile-data', profiles(base + '#lw-new', 'Congrats Joe!', self.CTX))
            with sqlite3.connect(p / 'history.db') as db:
                self.assertEqual(db.execute('SELECT url, text FROM history').fetchall(), [(base + '#lw-new', 'Congrats Joe!')])
                stored = db.execute('SELECT context FROM post_context WHERE url=?', (base + '#lw-new',)).fetchone()[0]
            self.assertEqual(json.loads(stored)['shared']['author'], 'Joe <Shared>')
            # Running again is idempotent, and the dashboard path receives the context.
            self.pilot_cmd(p, '--profile-data', profiles(base + '#lw-new', 'Congrats Joe!', self.CTX), '--dashboard', str(p / 'index.html'))
            html = (p / 'index.html').read_text()
            self.assertEqual(html.count('Reshared a post by'), 1)
            self.assertEqual(html.count('Congrats Joe!'), 1)

    def profile_run(self, p, *posts, extra=()):
        cover = [{'account': 'ada-example-1', 'id': 'ada example', 'name': 'Ada Example', 'platform': net, 'status': 'sampled'}
                 for net in sorted({post['platform'] for post in posts})]
        path = p / 'profiles.json'
        path.write_text(json.dumps({'coverage': cover, 'posts': [{'actor': 'ada-example-1', **post} for post in posts]}))
        return self.pilot_cmd(p, '--profile-data', str(path), *extra)

    def test_a_linkedin_post_reread_with_different_line_breaks_stays_one_post(self):
        # LinkedIn has no permalink here, so the collector names the post by a hash of its raw text. When LinkedIn
        # changes how paragraphs come out, the same post arrives under a new name and an estimated, shifted date.
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            self.graph(p)
            base = 'https://www.linkedin.com/in/ada-example-1/recent-activity/all/'
            self.profile_run(p, dict(platform='linkedin', url=base + '#lw-old', at='2026-11-15T18:35:05Z', text='Fitch says 6.3%.\nA record.\nBoth true.'))
            self.profile_run(p, dict(platform='linkedin', url=base + '#lw-new', at='2026-11-17T16:23:59Z', text='Fitch says 6.3%.\n\nA record.\n\nBoth true.'),
                             extra=('--dashboard', str(p / 'index.html')))
            with sqlite3.connect(p / 'history.db') as db:
                self.assertEqual(db.execute('SELECT url, at FROM history').fetchall(), [(base + '#lw-old', '2026-11-15T18:35:05+00:00')])
            self.assertEqual((p / 'index.html').read_text().count('Fitch says'), 1)

    def test_one_post_under_two_links_at_the_same_moment_stays_one_post(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            self.graph(p)
            at = '2026-12-01T20:00:00Z'
            self.profile_run(p, dict(platform='x', url='https://x.com/ada/status/1', at=at, text='Thirty years ago today.'))
            self.profile_run(p, dict(platform='x', url='https://x.com/ada/status/2', at=at, text='Thirty  years ago\ntoday.'))
            with sqlite3.connect(p / 'history.db') as db:
                self.assertEqual(db.execute('SELECT url FROM history').fetchall(), [('https://x.com/ada/status/1',)])

    def test_the_same_words_posted_twice_are_two_posts(self):
        # A person posting the same thing twice is worth seeing; only a re-read of one post is collapsed.
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            self.graph(p)
            self.profile_run(p, dict(platform='x', url='https://x.com/ada/status/1', at='2026-12-01T17:00:00Z', text='Men are great hiders.'),
                             dict(platform='x', url='https://x.com/ada/status/2', at='2026-12-01T18:00:00Z', text='Men are great hiders.'),
                             dict(platform='linkedin', url='https://www.linkedin.com/feed/update/urn:li:activity:1/', at='2026-12-02T12:00:00Z', text='Hello'),
                             dict(platform='linkedin', url='https://www.linkedin.com/feed/update/urn:li:activity:2/', at='2026-12-04T12:00:00Z', text='Hello'))
            with sqlite3.connect(p / 'history.db') as db:
                self.assertEqual(db.execute('SELECT count(*) FROM history').fetchone()[0], 4)

    def test_collapsing_keeps_the_dismissed_copy_and_says_where_the_other_went(self):
        with closing(sqlite3.connect(':memory:')) as db:
            db.executescript('''CREATE TABLE history (platform TEXT, url TEXT, actor TEXT, at TEXT, text TEXT, PRIMARY KEY(platform,url));
                CREATE TABLE post_context (platform TEXT, url TEXT, context TEXT, PRIMARY KEY(platform,url));''')
            base = 'https://www.linkedin.com/in/ada/recent-activity/all/'
            db.executemany('INSERT INTO history VALUES (?,?,?,?,?)', [('linkedin', base + '#lw-a', 'ada', '2026-12-01T00:00:00Z', 'Hi\nthere'),
                                                                      ('linkedin', base + '#lw-b', 'ada', '2026-12-03T00:00:00Z', 'Hi\n\nthere'),
                                                                      ('linkedin', base + '#lw-c', 'bob', '2026-12-03T00:00:00Z', 'Hi there')])
            db.execute('INSERT INTO post_context VALUES (?,?,?)', ('linkedin', base + '#lw-a', '{}'))
            moved = pilot.collapse_duplicates(db, {('linkedin', base + '#lw-b')})
            self.assertEqual(moved, {('linkedin', base + '#lw-a'): ('linkedin', base + '#lw-b')})
            self.assertEqual(db.execute('SELECT url FROM history ORDER BY url').fetchall(), [(base + '#lw-b',), (base + '#lw-c',)])
            self.assertEqual(db.execute('SELECT url FROM post_context').fetchall(), [(base + '#lw-b',)])

    def test_post_filters_put_custom_sites_after_main_networks(self):
        posts = [dict(person='ada', name='Ada Example', platform=platform, at=NOW,
                      text='Hello', url=f'https://example.com/{platform}')
                 for platform in ('thereal', 'youtube', 'facebook', 'custom-site', 'x')]
        result = dict(generated_at=NOW, items=[], catch_up=[], coverage={},
                      trending_status='No news.', collected_posts=posts)
        filters = re.findall(r'data-network-filter="([^"]*)"', pilot.dashboard(result, 1, []))
        self.assertEqual(filters, ['', 'facebook', 'youtube', 'x', 'custom-site', 'thereal'])

    def test_each_person_block_has_one_sticky_header_with_fold_controls_per_network(self):
        def post(platform, day):
            return dict(person='ada', name='Ada Example', platform=platform, at=f'2026-12-{day:02d}T12:00:00Z',
                        text=f'Post {platform} {day}', url=f'https://example.com/{platform}/{day}')
        result = dict(generated_at=NOW, items=[], catch_up=[], coverage={}, trending_status='No news.',
                      collected_posts=[post('linkedin', 10), post('linkedin', 9), post('facebook', 8)],
                      person_profiles=pilot.person_profiles({('linkedin', 'ada'): ('ada', 'Ada Example'),
                                                           ('facebook', 'id:42'): ('ada', 'Ada Example')}))
        html = pilot.dashboard(result, 1, [])
        block = html.split('<section data-person-posts ')[1].split('</section>')[0]
        header = block.split('</header>')[0]
        self.assertEqual(block.count('<header'), 1)
        self.assertIn('href="https://www.linkedin.com/in/ada/" aria-label="LinkedIn profile"', header)
        self.assertIn('href="https://www.facebook.com/profile.php?id=42"', header)
        self.assertLess(header.index('aria-label="Profiles"'), header.index('data-fold-all'))
        self.assertIn('data-fold-all', header)
        self.assertRegex(header, r'data-fold-network="linkedin"[^>]*aria-label="LinkedIn · 2 posts"[^>]*>[\s\S]*?<svg')
        self.assertRegex(header, r'data-fold-network="facebook"[^>]*aria-label="Facebook · 1 post"[^>]*>[\s\S]*?<svg')
        self.assertIn('position:sticky', html)

    def test_collapse_all_comes_first_in_the_fold_bar_so_it_stays_put(self):
        def post(platform, day):
            return dict(person='ada', name='Ada Example', platform=platform, at=f'2026-12-{day:02d}T12:00:00Z',
                        text=f'Post {platform} {day}', url=f'https://example.com/{platform}/{day}')
        result = dict(generated_at=NOW, items=[], catch_up=[], coverage={}, trending_status='No news.',
                      collected_posts=[post('linkedin', 10), post('facebook', 8), post('x', 7)])
        html = pilot.dashboard(result, 1, [])
        bar = html.split('<p data-fold-bar>')[1].split('</p>')[0]
        self.assertTrue(bar.startswith('<button type="button" data-fold-all'), bar)
        self.assertEqual(bar.count('data-fold-all'), 1)

    def test_linkedin_posts_without_permalinks_are_labelled_as_the_activity_page(self):
        base = 'https://www.linkedin.com/in/ada-example-1/recent-activity/all/'
        posts = [dict(person='ada', name='Ada Example', platform='linkedin', at='2026-12-10T12:00:00Z', text='One', url=base + '#lw-a'),
                 dict(person='ada', name='Ada Example', platform='linkedin', at='2026-12-09T12:00:00Z', text='Two', url='https://www.linkedin.com/feed/update/urn:li:share:1/')]
        result = dict(generated_at=NOW, items=[], catch_up=[], coverage={}, trending_status='No news.', collected_posts=posts)
        html = pilot.dashboard(result, 1, [])
        self.assertIn('LinkedIn activity page (no direct post link)', html)
        self.assertEqual(html.count('Original post on LinkedIn'), 1)


class Dismissed(unittest.TestCase):
    """A dismissed post leaves highlights and the email, stays on the page hidden, and is forgotten after --dismiss-days."""
    POST = 'https://www.facebook.com/ada/posts/123'

    def run_pilot(self, p, *extra):
        cmd = [sys.executable, str(ROOT / 'last-watch'), 'pilot', '--graph', str(p / 'graph.db'), '--state', str(p / 'history.db'),
               '--as-of', NOW, '--dashboard', str(p / 'index.html'), '--facebook-capture', str(p / 'feed.json'), '--json', *extra]
        r = subprocess.run(cmd, text=True, capture_output=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout), (p / 'index.html').read_text()

    def setup(self, p):
        with graph_store.connect(p / 'graph.db') as db:
            graph_store.ingest_contacts(db, [('a', 'Ada Example')], 'test')
            graph_store.ingest_connections(db, 'facebook', 'friend', [('Ada Example', 'https://facebook.com/ada')], NOW)
            graph_store.crossref(db)
        post = dict(author='Ada Example', authorLink='https://www.facebook.com/ada/', age='an hour ago', text='I started a new job today!', link=self.POST)
        (p / 'feed.json').write_text(json.dumps({'source': 'facebook_friends_feed', 'collected_at': NOW, 'posts': [post]}))

    def dismiss(self, p, when):
        import dismissals
        from datetime import datetime
        with closing(sqlite3.connect(p / 'history.db')) as db:
            dismissals.dismiss(db, 'facebook', self.POST, 'Ada Example', datetime.fromisoformat(when.replace('Z', '+00:00')))

    def test_a_dismissed_post_is_no_highlight_but_stays_findable_on_the_page(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            self.setup(p)
            data, html = self.run_pilot(p)
            self.assertEqual([i['url'] for i in data['items']], [self.POST])
            self.assertNotIn(' data-dismissed="', html)
            self.assertIn(f'data-url="{self.POST}" data-name="Ada Example"', html)
            self.assertIn('Dismissed (<span id="dismissed-count">0</span>)', html)
            self.assertIn("connect-src 'self'", html)
            self.dismiss(p, '2026-12-14T11:30:00Z')
            data, html = self.run_pilot(p)
            self.assertEqual((data['items'], data['catch_up']), ([], []))   # nothing for the email either
            self.assertIn('data-dismissed="2026-12-14T11:30:00+00:00"', html)
            self.assertIn('I started a new job today!', html)
            self.assertIn('Dismissed (<span id="dismissed-count">1</span>)', html)
            self.assertIn('Dismiss holds on every device for 30 days', html)

    def test_a_dismissal_older_than_the_window_is_forgotten(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            self.setup(p)
            self.run_pilot(p)
            self.dismiss(p, '2026-12-04T12:00:00Z')   # ten days before NOW
            data, html = self.run_pilot(p, '--dismiss-days', '10')
            self.assertEqual(data['items'], [])        # exactly ten days old: still dismissed
            data, html = self.run_pilot(p, '--dismiss-days', '9')
            self.assertEqual([i['url'] for i in data['items']], [self.POST])
            self.assertNotIn(' data-dismissed="', html)
            with closing(sqlite3.connect(p / 'history.db')) as db:
                self.assertEqual(db.execute('SELECT count(*) FROM dismissed').fetchone(), (0,))


class Snoozed(Dismissed):
    """A snoozed person leaves highlights and the email while the snooze lasts; the page carries them, marked, and the
    header offers Dismiss all and Snooze. When the snooze ends everything comes back and the record is forgotten."""
    def snooze(self, p, when, days):
        import snoozes
        from datetime import datetime
        with closing(sqlite3.connect(p / 'history.db')) as db:
            return snoozes.snooze(db, 'ada example', 'Ada Example', days, datetime.fromisoformat(when.replace('Z', '+00:00')))

    def test_a_snoozed_person_is_no_highlight_until_the_snooze_ends(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            self.setup(p)
            data, html = self.run_pilot(p)
            self.assertIn('<section data-person-posts data-person="ada example" data-person-name="Ada Example">', html)
            self.assertIn('<button type="button" data-dismiss-all>Dismiss all</button>', html)
            for days, label in ((7, '1 week'), (14, '2 weeks'), (30, '1 month')):
                self.assertIn(f'<button type="button" data-snooze-days="{days}">{label}</button>', html)
            self.assertIn('Snoozed (<span id="snoozed-count">0</span>)', html)

            until = self.snooze(p, '2026-12-14T11:00:00Z', 7)
            data, html = self.run_pilot(p)
            self.assertEqual((data['items'], data['catch_up']), ([], []))   # nothing for the email either
            self.assertIn(f'data-person="ada example" data-person-name="Ada Example" data-snoozed-until="{until}">', html)
            self.assertIn('I started a new job today!', html)
            self.assertIn('Snoozed (<span id="snoozed-count">1</span>)', html)

    def test_an_ended_snooze_brings_everything_back_and_is_forgotten(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            self.setup(p)
            self.snooze(p, '2026-12-07T12:00:00Z', 7)   # ends exactly at NOW
            data, html = self.run_pilot(p)
            self.assertEqual([i['url'] for i in data['items']], [self.POST])
            self.assertNotIn('data-snoozed-until', html)
            with closing(sqlite3.connect(p / 'history.db')) as db:
                self.assertEqual(db.execute('SELECT count(*) FROM snoozed').fetchone(), (0,))


class ThinSample(unittest.TestCase):
    """A feed read far below its own recent norm is reported as thin, not fresh (review #3)."""
    def db(self, history):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        for i, n in enumerate(history):
            pilot.record_sample(db, 'facebook', f'2026-12-{10 + i:02d}T07:00:00+00:00', n)
        return db

    def test_a_read_under_half_the_recent_median_is_thin(self):
        db = self.db([19, 20, 18])
        self.assertEqual(pilot.sample_health(db, 'facebook', 3), ('thin sample', 19))
        self.assertEqual(pilot.sample_health(db, 'facebook', 15), ('fresh', 19))

    def test_a_replayed_read_ignores_itself_and_later_reads(self):
        db = self.db([19, 20, 3])
        self.assertEqual(pilot.sample_health(db, 'facebook', 3, '2026-12-12T07:00:00+00:00'), ('thin sample', 20))
        self.assertEqual(pilot.sample_health(db, 'facebook', 3, '2026-12-10T07:00:00+00:00'), ('fresh', None))

    def test_without_history_there_is_nothing_to_compare_against(self):
        self.assertEqual(pilot.sample_health(self.db([]), 'facebook', 3), ('fresh', None))

    def test_only_the_latest_runs_set_the_norm(self):
        db = self.db([100] * 3 + [10] * pilot.SAMPLE_RUNS)
        self.assertEqual(pilot.sample_health(db, 'facebook', 6), ('fresh', 10))

    def test_thin_sample_coverage_names_the_usual_count(self):
        rows = pilot.coverage_summary({'coverage': {'facebook': {'status': 'thin sample', 'last_ok': None, 'matched': 0, 'examined': 3, 'usual': 19}}})
        self.assertEqual(rows[0]['status'], 'thin sample · 0 matched of 3 examined (usual 19)')

    def test_facebook_reads_the_friends_feed_deeply_enough(self):
        from unittest.mock import patch
        seen = {}
        def fake_run(argv, **kw):
            seen['argv'], seen['timeout'] = argv, kw['timeout']
            raise subprocess.TimeoutExpired(argv, kw['timeout'])
        args = type('A', (), {'facebook_capture': None, 'facebook_port': 9333})()
        with patch.object(pilot.subprocess, 'run', fake_run), self.assertRaises(subprocess.TimeoutExpired):
            pilot.facebook_capture(args)
        argv = seen['argv']
        self.assertEqual(argv[argv.index('--url') + 1], pilot.FACEBOOK_FEED)
        self.assertIn('filter=friends', pilot.FACEBOOK_FEED)
        self.assertGreaterEqual(int(argv[argv.index('--scrolls') + 1]), 25)
        self.assertGreaterEqual(seen['timeout'], 300)


class MastodonPartial(unittest.TestCase):
    def collect_with(self, each, people):
        from argparse import Namespace
        from datetime import datetime, timezone
        from unittest.mock import patch
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.executescript('''CREATE TABLE history (platform TEXT, url TEXT, actor TEXT, at TEXT, text TEXT, PRIMARY KEY(platform,url));
            CREATE TABLE source (platform TEXT PRIMARY KEY, observed TEXT);
            CREATE TABLE post_context (platform TEXT, url TEXT, context TEXT, PRIMARY KEY(platform,url));''')
        args = Namespace(facebook_capture=None, facebook_port=None, bluesky=False, mastodon=True)
        with patch.object(pilot.public_sources, 'mastodon_each', each):
            return pilot.collect(args, db, people, datetime(2026, 12, 15, tzinfo=timezone.utc), 'mastodon')

    PEOPLE = {('mastodon', 'ada@mastodon.social'): ('ada example', 'Ada Example'), ('mastodon', 'jane@hachyderm.io'): ('jane doe', 'Jane Doe')}
    ROW = ('ada@mastodon.social', __import__('datetime').datetime(2026, 12, 14, tzinfo=__import__('datetime').timezone.utc), 'Hi',
           'https://mastodon.social/@ada/1', None)

    def test_one_unreadable_account_keeps_the_others_and_is_reported(self):
        state = self.collect_with(lambda accounts: ([self.ROW], {'jane@hachyderm.io': 'Mastodon account must be on an approved instance'}), self.PEOPLE)
        self.assertEqual((state['status'], state['matched']), ('fresh', 1))
        self.assertEqual(state['error'], '1 of 2 accounts unreadable: jane@hachyderm.io')

    def test_every_account_unreadable_is_unavailable(self):
        state = self.collect_with(lambda accounts: ([], {a: 'nope' for a in accounts}), self.PEOPLE)
        self.assertEqual((state['status'], state['error'], state['matched']), ('unavailable', 'nope', 0))


FIX_CHANNEL = 'UC' + 'c' * 22   # synthetic channel id


class FlagsOnAnOldGraph(unittest.TestCase):
    def test_a_graph_without_the_suggestion_table_means_no_suggestions(self):
        from datetime import datetime, timezone
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'graph.db'
            with closing(sqlite3.connect(path)) as old:
                old.executescript(graph_store.SCHEMA)
                old.execute('DROP TABLE suggestion')
                old.execute('DROP TABLE lookup')
                graph_store.ingest_contacts(old, [('r1', 'Jane Doe')], 'ranked')
                old.commit()
            review = {'people': [{'id': 'r1', 'name': 'Jane Doe', 'first_contact': '2026-12-10', 'last_contact': '2026-12-12'}]}
            now = datetime(2026, 12, 14, 12, tzinfo=timezone.utc)
            with closing(pilot.read_db(path)) as graph, closing(sqlite3.connect(Path(tmp) / 'state.db')) as db:
                shown, newly, commit = pilot.flag_contacts(graph, db, Path(tmp) / 'state.db', review, {}, [], now, 'America/Los_Angeles', 30)
        self.assertEqual([(p['name'], p['suggestions']) for p in shown], [('Jane Doe', [])])
        self.assertEqual(newly, ['Jane Doe'])


class YouTubeChannels(unittest.TestCase):
    def test_a_watched_channel_is_parsed_from_handle_or_id(self):
        self.assertEqual(pilot.youtube_channel(FIX_CHANNEL + '=Ann Approved'), (FIX_CHANNEL, 'Ann Approved'))
        self.assertEqual(pilot.youtube_channel('@FixtureChannel = Ann Approved'), ('fixturechannel', 'Ann Approved'))
        for bad in ('@fixturechannel', '@fixturechannel=', 'fixturechannel=Ann', '@../evil=Ann', 'UCshort=Ann'):
            with self.assertRaises(pilot.argparse.ArgumentTypeError, msg=bad):
                pilot.youtube_channel(bad)

    def test_a_watched_channel_is_attributed_to_its_person(self):
        people = {}
        pilot.watch_youtube(people, [(FIX_CHANNEL, 'Ann Approved'), ('fixturechannel', 'Bo Lee')])
        self.assertEqual(people, {('youtube', FIX_CHANNEL): ('ann approved', 'Ann Approved'), ('youtube', 'fixturechannel'): ('bo lee', 'Bo Lee')})

    def test_every_watched_and_confirmed_channel_is_read_once(self):
        people = {('youtube', FIX_CHANNEL): ('ann approved', 'Ann Approved'), ('youtube', 'janedoe'): ('jane doe', 'Jane Doe'),
                  ('youtube', 'JaneDoe'): ('jane doe', 'Jane Doe'), ('youtube', 'UC' + 'j' * 22): ('joe', 'Joe'), ('bluesky', 'did:x'): ('x', 'X')}
        self.assertEqual(pilot.youtube_channels(people), ['@janedoe', FIX_CHANNEL, 'UC' + 'j' * 22])
        self.assertEqual(pilot.youtube_channels({}), [])

    def test_youtube_reads_each_confirmed_channel(self):
        from argparse import Namespace
        from datetime import datetime, timezone
        from unittest.mock import patch
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.executescript('''CREATE TABLE history (platform TEXT, url TEXT, actor TEXT, at TEXT, text TEXT, PRIMARY KEY(platform,url));
            CREATE TABLE source (platform TEXT PRIMARY KEY, observed TEXT);
            CREATE TABLE post_context (platform TEXT, url TEXT, context TEXT, PRIMARY KEY(platform,url));''')
        now = datetime(2026, 12, 15, tzinfo=timezone.utc)
        row = ('janedoe', datetime(2026, 12, 14, tzinfo=timezone.utc), 'New kiln', 'https://www.youtube.com/watch?v=AAAAAAAAAAA', None)
        args = Namespace(facebook_capture=None, facebook_port=None, bluesky=False, youtube=True)
        asked = []
        with patch.object(pilot.public_sources, 'youtube_each', lambda channels: (asked.append(channels), ([row], {}))[1]):
            state = pilot.collect(args, db, {('youtube', 'janedoe'): ('jane doe', 'Jane Doe')}, now, 'youtube')
        self.assertEqual(asked, [['@janedoe']])
        self.assertEqual(state['matched'], 1)
        self.assertEqual(db.execute('SELECT actor FROM history').fetchall(), [('janedoe',)])

    def collect_with(self, each, people):
        from argparse import Namespace
        from datetime import datetime, timezone
        from unittest.mock import patch
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.executescript('''CREATE TABLE history (platform TEXT, url TEXT, actor TEXT, at TEXT, text TEXT, PRIMARY KEY(platform,url));
            CREATE TABLE source (platform TEXT PRIMARY KEY, observed TEXT);
            CREATE TABLE post_context (platform TEXT, url TEXT, context TEXT, PRIMARY KEY(platform,url));''')
        args = Namespace(facebook_capture=None, facebook_port=None, bluesky=False, youtube=True)
        with patch.object(pilot.public_sources, 'youtube_each', each):
            return pilot.collect(args, db, people, datetime(2026, 12, 15, tzinfo=timezone.utc), 'youtube')

    ROW = (FIX_CHANNEL, __import__('datetime').datetime(2026, 12, 14, tzinfo=__import__('datetime').timezone.utc), 'Video',
           'https://www.youtube.com/watch?v=AAAAAAAAAAA', None)
    PEOPLE = {('youtube', FIX_CHANNEL): ('ann approved', 'Ann Approved'), ('youtube', 'janedoe'): ('jane doe', 'Jane Doe')}

    def test_one_unreadable_confirmed_channel_keeps_the_others_and_is_reported(self):
        state = self.collect_with(lambda channels: ([self.ROW], {'@janedoe': 'YouTube channel not found'}), self.PEOPLE)
        self.assertEqual((state['status'], state['matched']), ('fresh', 1))
        self.assertEqual(state['error'], '1 of 2 channels unreadable: @janedoe')
        rows = pilot.coverage_summary({'coverage': {'youtube': state}})
        self.assertIn('1 of 2 channels unreadable: @janedoe', rows[0]['status'])

    def test_the_only_channel_failing_is_unavailable(self):
        state = self.collect_with(lambda channels: ([], {FIX_CHANNEL: 'YouTube channel not found'}), {('youtube', FIX_CHANNEL): ('ann approved', 'Ann Approved')})
        self.assertEqual((state['status'], state['error'], state['matched']), ('unavailable', 'YouTube channel not found', 0))

    def test_tiktok_is_displayed_but_never_judged(self):
        self.assertIn('tiktok', pilot.DISPLAY_SOURCES)
        self.assertNotIn('tiktok', pilot.JEV_SOURCES)


class Overflow(unittest.TestCase):
    """One prolific person or source does not bury everyone else (review #4)."""
    def test_dashboard_capitalizes_lowercase_person_headings(self):
        for name, expected in [('jeremy hill', 'Jeremy Hill'), ('Siobhán McDonald', 'Siobhán McDonald')]:
            with self.subTest(name=name):
                post = dict(person='fixture', name=name, platform='facebook', at=NOW,
                            text='Hello', url='https://facebook.com/example/posts/1')
                result = dict(generated_at=NOW, items=[], catch_up=[], coverage={},
                              trending_status='No news.', collected_posts=[post])
                html = pilot.dashboard(result, 1, [])
                self.assertIn(f'<h3>{expected}</h3>', html)
                self.assertIn('data-person="fixture"', html)

    def test_older_ordinary_posts_fold_behind_show_more_and_highlights_never_do(self):
        posts = [dict(person='robin', name='Robin', platform='thereal', at=f'2026-12-{day:02d}T12:00:00Z',
                      text=f'Lobby post {day}', url=f'https://hub.thereal.care/?post={day}') for day in range(1, 11)]
        highlight = {**posts[0], 'label': 'work', 'tier': 'surface'}
        result = dict(generated_at=NOW, items=[], catch_up=[highlight], coverage={}, trending_status='No news.', collected_posts=posts)
        html = pilot.dashboard(result, 1, [])
        cards = re.findall(r'<article [^>]*>', html)
        self.assertEqual(len(cards), 10)
        folded = [c for c in cards if 'data-overflow' in c]
        self.assertEqual(len(folded), 10 - pilot.VISIBLE_PER_NETWORK - 1)
        self.assertFalse([c for c in folded if 'data-highlight="1"' in c])
        self.assertIn(f'Show {len(folded)} more posts</button>', html)

    def test_no_button_when_nothing_overflows(self):
        posts = [dict(person='ada', name='Ada', platform='bluesky', at=NOW, text='One', url='https://bsky.app/profile/a/post/1')]
        result = dict(generated_at=NOW, items=[], catch_up=[], coverage={}, trending_status='No news.', collected_posts=posts)
        self.assertNotIn('data-show-more', pilot.dashboard(result, 1, []).split('<script>')[0])


class NameOnly(unittest.TestCase):
    """Accounts linked only by a matching name are labelled as such (review #5)."""
    def test_name_only_accounts_exclude_any_account_with_stronger_evidence(self):
        with closing(sqlite3.connect(':memory:')) as db:
            db.executescript(graph_store.SCHEMA)
            db.executemany('INSERT INTO link VALUES (?,?,?,?,?)', [
                ('linkedin', 'ada', 'c1', 'name_1to1', 'name'), ('bluesky', 'did:plc:x', 'c2', 'id', 'dm'),
                ('x', 'bob', 'c3', 'name_alias', 'alias'), ('x', 'bob', 'c4', 'id', 'confirmed'),
                ('facebook', 'https://www.facebook.com/ada.ex', 'c1', 'name_1to1', 'name')])
            self.assertEqual(pilot.name_only_accounts(db), {('linkedin', 'ada'), ('facebook', '/ada.ex')})

    def test_name_only_posts_say_so_and_link_to_matching(self):
        post = dict(person='ada', name='Ada', platform='linkedin', at=NOW, text='Hi', url='https://www.linkedin.com/feed/update/urn:li:share:1', name_match=True)
        result = dict(generated_at=NOW, items=[], catch_up=[], coverage={}, trending_status='No news.', collected_posts=[post])
        confirmed = {**post, 'platform': 'bluesky', 'url': 'https://bsky.app/profile/a/post/1', 'name_match': False}
        result['collected_posts'].append(confirmed)
        section = pilot.dashboard(result, 1, []).split('<section data-person-posts ')[1]
        header = section.split('</header>')[0]
        self.assertIn('Matched by name only on LinkedIn ·', header)
        self.assertIn('href="/matching"', header)
        self.assertEqual(section.count('Matched by name only'), 1)

    def test_name_match_survives_the_digest(self):
        import digest
        item = dict(person='ada', name='Ada', platform='linkedin', at=NOW, text='I started a new job', url='https://example.com/1',
                    label='work', tier='surface', name_match=True)
        self.assertTrue(digest.build([item], pilot.lw.stamp(NOW))['items'][0]['name_match'])


class NotConnected(unittest.TestCase):
    """Made-up people only. NOW is 2026-12-14, so 30 days back is 2026-11-14."""
    PEOPLE = [('r1', 'Jane Doe', '2026-12-09'), ('r2', 'Sam Lee', '2026-11-30'), ('r3', 'Old Timer', '2020-01-01')]

    def setup(self, p, connect=()):
        (p / 'review.json').write_text(json.dumps({'people': [
            {'id': i, 'name': n, 'first_contact': f, 'last_contact': f} for i, n, f in self.PEOPLE]}))
        (p / 'decisions.json').write_text('{}')
        with graph_store.connect(p / 'graph.db') as db:
            graph_store.ingest_contacts(db, [(i, n) for i, n, _ in self.PEOPLE], 'ranked')
            graph_store.ingest_connections(db, 'x', 'following', [(n, 'acct' + i) for i, n in connect])
            graph_store.crossref(db)

    def run_pilot(self, p, *extra, review=True):
        cmd = [sys.executable, str(ROOT / 'last-watch'), 'pilot', '--graph', str(p / 'graph.db'), '--state', str(p / 'history.db'),
               '--as-of', NOW, '--json', *extra]
        if review:
            cmd += ['--review', str(p / 'review.json'), '--decisions', str(p / 'decisions.json')]
        r = subprocess.run(cmd, text=True, capture_output=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def test_new_unconnected_person_is_flagged_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            self.setup(p)
            first = self.run_pilot(p)
            self.assertEqual(first['newly_flagged'], ['Jane Doe', 'Sam Lee'])
            self.assertEqual([x['name'] for x in first['not_connected']], ['Jane Doe', 'Sam Lee'])
            self.assertEqual(self.run_pilot(p)['newly_flagged'], [])
            self.assertEqual(self.run_pilot(p)['not_connected'][0]['id'], 'r1')

    def test_connected_person_drops_off_and_is_flagged_again_if_unconnected_later(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            self.setup(p)
            self.run_pilot(p)
            self.setup(p, connect=[('r1', 'Jane Doe')])
            got = self.run_pilot(p)
            self.assertEqual([x['name'] for x in got['not_connected']], ['Sam Lee'])
            with closing(sqlite3.connect(p / 'history.db')) as h:
                self.assertEqual([r[0] for r in h.execute('SELECT person FROM flag ORDER BY person')], ['r2', 'r3'])
            self.setup(p)
            self.assertEqual(self.run_pilot(p)['newly_flagged'], ['Jane Doe'])

    def test_old_contacts_are_not_shown_or_announced(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            self.setup(p)
            self.assertNotIn('Old Timer', json.dumps(self.run_pilot(p)))
            self.assertEqual([x['name'] for x in self.run_pilot(p, '--new-days', '5')['not_connected']], ['Jane Doe'])

    def test_self_names_are_never_flagged(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            self.setup(p)
            got = self.run_pilot(p, '--self-name', 'Sam Lee')
            self.assertEqual(got['newly_flagged'], ['Jane Doe'])
            self.assertEqual([x['name'] for x in got['not_connected']], ['Jane Doe'])

    def test_suggestions_carry_profile_links_and_the_section_is_escaped(self):
        import discovery
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            self.setup(p)
            with closing(graph_store.connect(p / 'graph.db')) as db:
                for who, plat, acct in (('jane doe', 'tiktok', 'janedoe'), ('jane doe', 'x', 'jane/../x')):
                    discovery.suggest(db, who, discovery.Candidate(plat, acct, acct, 'Jane', ''), 'name_search', 'e', NOW)
            (p / 'review.json').write_text(json.dumps({'people': [
                {'id': 'r1', 'name': 'Jane Doe', 'first_contact': '2026-12-09', 'last_contact': '2026-12-09'}]}))
            page = p / 'index.html'
            got = self.run_pilot(p, '--dashboard', str(page))
            self.assertEqual(got['not_connected'][0]['suggestions'],
                             [{'platform': 'tiktok', 'handle': 'janedoe', 'url': 'https://www.tiktok.com/@janedoe'},
                              {'platform': 'x', 'handle': 'jane/../x', 'url': None}])
            html = page.read_text()
            self.assertIn('<section id="not-connected"><h2>Not yet connected</h2>', html)
            self.assertIn('href="https://www.tiktok.com/@janedoe"', html)
            self.assertIn('/matching?view=unconnected', html)
            self.assertLess(html.index('id="not-connected"'), html.index('<h2>Posts</h2>'))

    def test_dashboard_escapes_names_and_has_no_new_script(self):
        view = dict(generated_at=NOW, items=[], catch_up=[], coverage={}, trending_status='No news.',
                    not_connected=[dict(id='r1', name='<img src=x>', first_contact='2026-12-09', suggestions=[])])
        html = pilot.dashboard(view, 0, [])
        self.assertNotIn('<img src=x>', html)
        self.assertIn('&lt;img src=x&gt;', html)
        self.assertIn('data-dismiss-contact disabled', html)
        self.assertEqual(html.count('<script'), pilot.dashboard({**view, 'not_connected': []}, 0, []).count('<script'))

    def test_section_absent_when_nobody_new(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            self.setup(p, connect=[('r1', 'Jane Doe'), ('r2', 'Sam Lee')])
            page = p / 'index.html'
            got = self.run_pilot(p, '--dashboard', str(page))
            self.assertEqual((got['not_connected'], got['newly_flagged']), ([], []))
            self.assertNotIn('not-connected', page.read_text())

    def test_without_review_and_decisions_nothing_is_flagged(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            self.setup(p)
            page = p / 'index.html'
            got = self.run_pilot(p, '--dashboard', str(page), review=False)
            self.assertEqual((got['not_connected'], got['newly_flagged']), ([], []))
            self.assertNotIn('not-connected', page.read_text())

    def test_missing_decisions_file_means_no_decisions(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            self.setup(p)
            (p / 'decisions.json').unlink()
            self.assertEqual(self.run_pilot(p)['newly_flagged'], ['Jane Doe', 'Sam Lee'])

    def test_missing_review_file_skips_flags_with_one_warning(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            self.setup(p)
            (p / 'review.json').unlink()
            page = p / 'index.html'
            r = subprocess.run([sys.executable, str(ROOT / 'last-watch'), 'pilot', '--graph', str(p / 'graph.db'), '--state', str(p / 'h.db'),
                                '--as-of', NOW, '--json', '--dashboard', str(page), '--review', str(p / 'review.json'),
                                '--decisions', str(p / 'decisions.json')], text=True, capture_output=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            got = json.loads(r.stdout)
            self.assertEqual((got['not_connected'], got['newly_flagged']), ([], []))
            self.assertEqual(r.stderr.count('no people list yet; not-connected flags skipped'), 1)
            self.assertNotIn('not-connected', page.read_text())

    def test_a_failed_run_does_not_consume_the_announcement(self):
        from unittest.mock import patch
        import io
        from contextlib import redirect_stdout
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            self.setup(p)
            argv = ['--graph', str(p / 'graph.db'), '--state', str(p / 'history.db'), '--as-of', NOW, '--json',
                    '--review', str(p / 'review.json'), '--decisions', str(p / 'decisions.json'), '--result', str(p / 'r.json')]
            with patch.object(pilot.lw, 'write_dashboard', side_effect=OSError('disk full')), redirect_stdout(io.StringIO()):
                with self.assertRaises(OSError):
                    pilot.main(argv)
            self.assertEqual(self.run_pilot(p)['newly_flagged'], ['Jane Doe', 'Sam Lee'])
            self.assertEqual(self.run_pilot(p)['newly_flagged'], [])


class FacebookInvitations(unittest.TestCase):
    def test_invitation_details_and_rsvp_link(self):
        html = pilot.facebook_invitations_section([
            {'id': '123', 'title': 'Art & Music', 'starts': 'Friday at 7 PM', 'inviter': 'Ada invited you'},
        ], True)
        self.assertIn('Art &amp; Music', html)
        self.assertIn('Friday at 7 PM · Ada invited you', html)
        self.assertIn('href="https://www.facebook.com/events/123/"', html)

    def test_failed_read_is_distinct_from_empty_list(self):
        self.assertIn('Could not read', pilot.facebook_invitations_section([], False))
        self.assertIn('No invitations found', pilot.facebook_invitations_section([], True))
