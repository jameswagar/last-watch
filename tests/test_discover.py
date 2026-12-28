import json
import random
import runpy
import sqlite3
import sys
import tempfile
import unittest
from datetime import date, datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import discover
import refresh
import discovery
import graph_store as g

NOW = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
TODAY = NOW.date()


def person(i, name, first='2026-12-01', **kw):
    return {'id': i, 'name': name, 'first_contact': first, 'last_contact': first, **kw}


def graph(people, conns=()):
    db = sqlite3.connect(':memory:')
    db.executescript(g.SCHEMA)
    g.ingest_contacts(db, [(p['id'], p['name']) for p in people], 'ranked')
    for platform, relation, rows in conns:
        g.ingest_connections(db, platform, relation, rows)
    g.crossref(db)
    return db


def confirm_account(db, norm, platform, account, name, bio=None, handle=None):
    g.ingest_connections(db, platform, 'discovered', [(name, account)])
    with db:
        db.execute('INSERT OR REPLACE INTO identity_override VALUES (?,?,?,?,?)', (platform, account, norm, 'confirm', name))
        if bio is not None:
            db.execute('INSERT INTO suggestion VALUES (?,?,?,?,?,?,?,?,?)',
                       (platform, account, norm, handle or account, name, bio, 'name_search', 'x', 'earlier'))
    g.crossref(db)


def cand(platform, account, name, bio=''):
    return discovery.Candidate(platform, account, account, name, bio)


class Fakes:
    """Records every lookup; answers from dicts keyed (platform, query)."""

    def __init__(self, search=None, profiles=None, blocked=()):
        self.searches, self.profiles, self.calls, self.blocked = search or {}, profiles or {}, [], set(blocked)

    def check(self, platform, mode, q):
        self.calls.append((platform, mode, q))
        if platform in self.blocked:
            raise discovery.Blocked('challenge')

    def search(self, platform, name, fetch=None):
        self.check(platform, 'search', name)
        return self.searches.get((platform, name), [])

    def profile(self, platform, account, fetch=None):
        self.check(platform, 'profile', account)
        return self.profiles.get((platform, account))

    def browser(self, platform, mode, query, port=9333):
        return self.search(platform, query) if mode == 'search' else [c for c in [self.profiles.get((platform, query))] if c]


def args(data, **kw):
    return SimpleNamespace(**{'data': data, 'port': 9333, 'cap': 50, 'window_weeks': 260, 'recheck_days': 28, 'pause_seconds': 20, 'self_name': [], 'platform': None, **kw})


class Env(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.data = Path(self.tmp.name)
        (self.data / 'Review').mkdir()
        (self.data / 'Pilot').mkdir()

    def go(self, people, db, fakes, platforms, decisions=None, sleeps=None, rand=lambda lo, hi: hi, **kw):
        (self.data / 'Review/relationship-review.json').write_text(json.dumps({'people': people}))
        (self.data / 'Pilot/watch-decisions.json').write_text(json.dumps(decisions or {}))
        a = args(self.data, **kw)
        a.platform = platforms
        sleeps = [] if sleeps is None else sleeps
        return discover.run(a, NOW, sleep=sleeps.append, browser=fakes.browser, api=fakes, rand=rand, graph=db)


class Queue(Env):
    def q(self, people, db, platform='bluesky', **kw):
        return [p['id'] for p in discover.queue(db, {'people': people}, kw.pop('decisions', {}), platform, today=TODAY, **kw)]

    def test_not_connected_then_newest_first_and_cap(self):
        people = [person('a', 'Ann Old', '2026-01-01'), person('b', 'Bob New', '2026-12-10'),
                  person('c', 'Cy Linked', '2026-12-15'), person('d', 'Di Mid', '2026-06-01')]
        db = graph(people, [('x', 'following', [('Cy Linked', 'cy')])])
        self.assertEqual(self.q(people, db), ['b', 'd', 'a', 'c'])
        self.assertEqual(self.q(people, db, cap=2), ['b', 'd'])

    def test_queue_excludes_dismissed_and_calendar_only_people(self):
        people = [person('a', 'Ann Dismissed'), person('b', 'Bob Calendar', last_contact=None),
                  person('c', 'Cy Eligible')]
        db = graph(people)
        with db:
            db.execute("INSERT INTO matching_dismissal VALUES ('ann dismissed')")
        self.assertEqual(self.q(people, db), ['c'])

    def test_window_skip_self_and_uncertain(self):
        people = [person('a', 'Ann Old', '2010-01-01'), person('b', 'Bob New'), person('c', 'Cy Skip'),
                  person('d', 'Di Self'), person('e', 'Ed Unsure', identity_uncertain=True), person('f', 'Fay Nodate', None)]
        db = graph(people)
        self.assertEqual(self.q(people, db, decisions={'c': 'skip'}, self_names=['di self']), ['b'])

    def test_window_edge_is_included_and_the_day_before_is_not(self):
        people = [person('a', 'Ann Edge', '2026-12-09'), person('b', 'Bob Early', '2026-12-08')]
        db = graph(people)
        self.assertEqual(self.q(people, db, window_weeks=1), ['a'])

    def test_confirmed_or_fully_rejected_on_that_platform_are_skipped(self):
        people = [person('a', 'Ann Alpha'), person('b', 'Bob Beta'), person('c', 'Cy Gamma')]
        db = graph(people)
        confirm_account(db, 'ann alpha', 'bluesky', 'did:ann', 'Ann Alpha')
        db.execute("INSERT INTO suggestion VALUES ('bluesky','bob1','bob beta','b','Bob Beta','','name_search','x','t')")
        db.execute("INSERT INTO identity_override VALUES ('bluesky','bob1','bob beta','reject',NULL)")
        db.commit()
        self.assertEqual(self.q(people, db), ['c'])
        self.assertEqual(self.q(people, db, 'x'), ['a', 'b', 'c'])

    def test_recently_tried_wait_so_the_backlog_drains(self):
        people = [person('a', 'Ann Alpha', '2026-12-10'), person('b', 'Bob Beta', '2026-12-01')]
        db = graph(people)
        db.execute("INSERT INTO lookup VALUES ('bluesky','ann alpha','2026-12-09T00:00:00+00:00','none')")
        self.assertEqual(self.q(people, db), ['b'])
        self.assertEqual(self.q(people, db, 'x'), ['a', 'b'])


class Lookup(Env):
    def test_self_and_uncertain_names_are_never_looked_up(self):
        people = [person('a', 'Me Myself'), person('b', 'Ed Unsure', identity_uncertain=True), person('c', 'Cy Real')]
        db, f = graph(people), Fakes()
        report = self.go(people, db, f, ['bluesky'], self_name=['Me Myself'])
        self.assertEqual([c[2] for c in f.calls], ['Cy Real'])
        self.assertEqual(report['bluesky']['considered'], 1)

    def test_linkedin_and_facebook_never_search_or_visit(self):
        people = [person('a', 'Ann Alpha')]
        db, f = graph(people), Fakes()
        self.go(people, db, f, ['linkedin', 'facebook'])
        self.assertEqual(f.calls, [])

    def test_linkedin_bio_link_is_suggested_without_a_visit(self):
        people = [person('a', 'Ann Alpha')]
        db, f = graph(people), Fakes()
        confirm_account(db, 'ann alpha', 'instagram', 'ann', 'Ann Alpha', bio='work: https://www.linkedin.com/in/ann-alpha')
        report = self.go(people, db, f, ['linkedin'])
        [s] = discovery.pending(db)
        self.assertEqual((s['platform'], s['account'], s['method'], s['evidence']),
                         ('linkedin', 'ann-alpha', 'bio_link', 'linked from their Instagram bio'))
        self.assertEqual((f.calls, report['linkedin']['suggested']), ([], 1))

    def test_bio_link_beats_username_beats_search(self):
        people = [person('a', 'Ann Alpha')]
        db = graph(people)
        confirm_account(db, 'ann alpha', 'instagram', 'annalpha', 'Ann Alpha', bio='see https://bsky.app/profile/viabio.bsky.social')
        f = Fakes(profiles={('bluesky', 'viabio.bsky.social'): cand('bluesky', 'did:bio', 'Ann Alpha'),
                            ('bluesky', 'annalpha.bsky.social'): cand('bluesky', 'did:user', 'Ann Alpha')},
                  search={('bluesky', 'Ann Alpha'): [cand('bluesky', 'did:search', 'Ann Alpha')]})
        self.go(people, db, f, ['bluesky'])
        self.assertEqual([(s['account'], s['method']) for s in discovery.pending(db)], [('did:bio', 'bio_link')])
        # without the bio link, the username wins over search
        db.execute('DELETE FROM suggestion'); db.execute('UPDATE suggestion SET bio=bio'); db.execute('DELETE FROM lookup')
        confirm_account(db, 'ann alpha', 'instagram', 'annalpha', 'Ann Alpha', bio='')
        self.go(people, db, f, ['bluesky'])
        [s] = discovery.pending(db)
        self.assertEqual((s['account'], s['method'], s['evidence']), ('did:user', 'same_username', 'same username as their Instagram'))

    def test_search_when_there_are_no_clues(self):
        people = [person('a', 'Ann Alpha')]
        db = graph(people)
        f = Fakes(search={('bluesky', 'Ann Alpha'): [cand('bluesky', 'did:s', 'Ann Alpha'), cand('bluesky', 'did:t', 'Other Person')]})
        report = self.go(people, db, f, ['bluesky'])
        [s] = discovery.pending(db)
        self.assertEqual((s['method'], s['evidence']), ('name_search', 'name search only'))
        self.assertEqual((report['bluesky']['lookups'], report['bluesky']['suggested']), (1, 1))

    def test_unverified_bio_link_is_not_suggested(self):
        people = [person('a', 'Ann Alpha')]
        db = graph(people)
        confirm_account(db, 'ann alpha', 'instagram', 'annalpha', 'Ann Alpha', bio='https://some.blog/@ann')
        f = Fakes()  # profile lookup finds nothing on that host
        self.go(people, db, f, ['mastodon'])
        self.assertEqual(discovery.pending(db), [])
        self.assertIn(('mastodon', 'profile', 'ann@some.blog'), f.calls)

    def test_mastodon_accounts_the_daily_reader_cannot_read_are_not_suggested(self):
        people = [person('a', 'Ann Alpha'), person('b', 'Bob Beta')]
        db = graph(people)
        f = Fakes(search={('mastodon', 'Ann Alpha'): [cand('mastodon', 'ann@hachyderm.io', 'Ann Alpha')],
                          ('mastodon', 'Bob Beta'): [cand('mastodon', 'bob@mastodon.social', 'Bob Beta')]})
        self.go(people, db, f, ['mastodon'])
        self.assertEqual([(s['contact_norm'], s['account']) for s in discovery.pending(db)], [('bob beta', 'bob@mastodon.social')])

    def test_two_matching_results_count_as_ambiguous(self):
        people = [person('a', 'Ann Alpha')]
        db = graph(people)
        f = Fakes(search={('bluesky', 'Ann Alpha'): [cand('bluesky', 'did:1', 'Ann Alpha'), cand('bluesky', 'did:2', 'Ann  ALPHA')]})
        report = self.go(people, db, f, ['bluesky'])
        self.assertEqual((report['bluesky']['ambiguous'], report['bluesky']['suggested']), (1, 0))
        self.assertEqual(discovery.pending(db), [])
        self.assertEqual(db.execute('SELECT outcome FROM lookup').fetchone()[0], 'ambiguous')

    def test_same_name_connection_is_suggested_without_a_lookup(self):
        people = [person('a', 'Ann Alpha')]
        db = graph(people, [('linkedin', 'connection', [('Ann Alpha', 'ann-alpha-1')])])
        f = Fakes()
        report = self.go(people, db, f, ['linkedin', 'bluesky'])
        self.assertEqual([(s['platform'], s['method']) for s in discovery.pending(db)], [('linkedin', 'same_name_connection')])
        self.assertEqual(report['linkedin']['suggested'], 1)

    def test_tiktok_is_never_name_searched_but_usernames_still_run(self):
        people = [person('a', 'Ann Alpha')]
        db = graph(people)
        confirm_account(db, 'ann alpha', 'bluesky', 'ann.bsky.social', 'Ann Alpha', bio='')
        f = Fakes(profiles={('tiktok', 'ann.bsky.social'): cand('tiktok', 'ann.bsky.social', 'Ann Alpha')})
        self.go(people, db, f, ['tiktok'], sleeps=[])
        self.assertNotIn('tiktok', discover.NAME_SEARCH)
        self.assertEqual([c for c in f.calls if c[0] == 'tiktok' and c[1] == 'search'], [])
        self.assertEqual([(s['platform'], s['method']) for s in discovery.pending(db)], [('tiktok', 'same_username')])

    def test_tiktok_without_clues_makes_no_lookup(self):
        people = [person('a', 'Ann Alpha')]
        f = Fakes()
        self.go(people, graph(people), f, ['tiktok'])
        self.assertEqual(f.calls, [])

    def test_single_word_names_are_not_searched(self):
        db, f = graph([]), Fakes()
        self.go([person('a', 'Cher')], db, f, ['bluesky'])
        self.assertEqual(f.calls, [])


class Failure(Env):
    def test_blocked_stops_only_that_network(self):
        people = [person('a', 'Ann Alpha'), person('b', 'Bob Beta')]
        db = graph(people)
        f = Fakes(blocked=['instagram'], search={('bluesky', 'Ann Alpha'): [cand('bluesky', 'did:a', 'Ann Alpha')]})
        report = self.go(people, db, f, ['instagram', 'bluesky'])
        self.assertEqual(report['instagram']['failed'], 'challenge')
        self.assertIsNone(report['bluesky']['failed'])
        self.assertEqual(sum(1 for c in f.calls if c[0] == 'instagram'), 1)  # no retries after the wall
        self.assertEqual(report['bluesky']['suggested'], 1)

    def test_untried_people_come_first_next_week(self):
        people = [person('a', 'Ann Alpha', '2026-12-10'), person('b', 'Bob Beta', '2026-12-09'), person('c', 'Cy Gamma', '2026-12-08')]
        db = graph(people)

        class Wall(Fakes):  # fine for the first person, then a wall
            def check(self, platform, mode, q):
                super().check(platform, mode, q)
                if len(self.calls) > 1:
                    raise discovery.Blocked('rate_limited')
        report = self.go(people, db, Wall(), ['x'])
        self.assertEqual((report['x']['considered'], report['x']['failed']), (1, 'rate_limited'))
        left = [p['id'] for p in discover.queue(db, {'people': people}, {}, 'x', today=TODAY)]
        self.assertEqual(left, ['b', 'c'])

    def test_pacing_sleeps_at_least_20s_between_browser_lookups(self):
        people = [person('a', 'Ann Alpha'), person('b', 'Bob Beta'), person('c', 'Cy Gamma')]
        db, sleeps = graph(people), []
        self.go(people, db, Fakes(), ['x', 'instagram'], sleeps=sleeps, rand=lambda lo, hi: 3.5)
        self.assertEqual(sleeps, [23.5] * 5)  # six browser lookups across both networks

    def test_the_pause_and_recheck_come_from_the_run_settings(self):
        people = [person('a', 'Ann Alpha'), person('b', 'Bob Beta')]
        db, sleeps = graph(people), []
        self.go(people, db, Fakes(), ['x'], sleeps=sleeps, rand=lambda lo, hi: 0, pause_seconds=45)
        self.assertEqual(sleeps, [45])
        self.assertEqual(discover.queue(db, {'people': people}, {}, 'x', today=TODAY, recheck_days=7), [])   # both were just looked up
        self.assertEqual(len(discover.queue(db, {'people': people}, {}, 'x', today=TODAY + __import__('datetime').timedelta(days=8), recheck_days=7)), 2)

    def test_main_takes_discovery_settings_from_the_file(self):
        import settings
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as d:
            settings.save(Path(d), {'self_names': ['Sam Owner'], 'discover_cap': 5, 'discover_recheck_days': 60, 'discover_pause_seconds': 30,
                                    'contact_window_weeks': 52}, NOW)
            seen = []
            with patch.object(discover, '_queue_sizes', lambda a, today: (seen.append(a), {})[1]):
                self.assertEqual(discover.main(['--data', d, '--dry-run']), 0)
                discover.main(['--data', d, '--dry-run', '--cap', '2'])
        a, b = seen
        self.assertEqual((a.self_name, a.cap, a.recheck_days, a.pause_seconds, a.window_weeks), (['Sam Owner'], 5, 60, 30, 52))
        self.assertEqual(b.cap, 2)

    def test_api_lookups_are_not_paced(self):
        people = [person('a', 'Ann Alpha'), person('b', 'Bob Beta')]
        db, sleeps = graph(people), []
        self.go(people, db, Fakes(), ['bluesky'], sleeps=sleeps)
        self.assertEqual(sleeps, [])

    def test_a_broken_lookup_fails_that_network_and_keeps_the_report(self):
        people = [person('a', 'Ann Alpha')]
        db = graph(people)

        def boom(*a, **k):
            raise RuntimeError('broken')
        (self.data / 'Review/relationship-review.json').write_text(json.dumps({'people': people}))
        report = discover.run(self._with(['x', 'bluesky']), NOW, sleep=lambda s: None, browser=boom, api=Fakes(), graph=db)
        self.assertEqual(report['x']['failed'], 'error: RuntimeError: broken')
        self.assertIsNone(report['bluesky']['failed'])

    def test_main_writes_the_partial_report_and_exits_1_on_an_error(self):
        people = [person('a', 'Ann Alpha')]
        (self.data / 'Review/relationship-review.json').write_text(json.dumps({'people': people}))
        g.connect(self.data / 'graph.db').close()
        with mock.patch.object(discover.subprocess, 'run', side_effect=RuntimeError('broken')):
            self.assertEqual(discover.main(['--data', str(self.data), '--platform', 'x']), 1)
        saved = json.loads((self.data / 'Pilot/discover-report.json').read_text())
        self.assertEqual(saved['networks']['x']['failed'], 'error: RuntimeError: broken')

    def test_refused_clue_fetch_is_reported_and_not_retried(self):
        people = [person('a', 'Ann Alpha'), person('b', 'Bob Beta')]
        db = graph(people)
        confirm_account(db, 'ann alpha', 'mastodon', 'ann@m.social', 'Ann Alpha', bio='')
        confirm_account(db, 'bob beta', 'mastodon', 'bob@m.social', 'Bob Beta', bio='')
        f = Fakes(blocked=['mastodon'])
        report = self.go(people, db, f, ['bluesky'])
        self.assertEqual(report['mastodon']['failed'], 'challenge')
        self.assertIsNone(report['bluesky']['failed'])
        self.assertEqual([c for c in f.calls if c[0] == 'mastodon'], [('mastodon', 'profile', 'ann@m.social')])
        self.assertEqual(report['bluesky']['considered'], 2)  # the other clues still let the network finish

    def test_refused_clue_network_is_skipped_when_it_comes_up_later(self):
        people = [person('a', 'Ann Alpha')]
        db = graph(people)
        confirm_account(db, 'ann alpha', 'mastodon', 'ann@m.social', 'Ann Alpha', bio='')
        f = Fakes(blocked=['mastodon'])
        report = self.go(people, db, f, ['bluesky', 'mastodon'])
        self.assertEqual((report['mastodon']['failed'], report['mastodon']['considered']), ('challenge', 0))

    def test_declined_hit_falls_through_and_outcome_is_real(self):
        people = [person('a', 'Ann Alpha')]
        db = graph(people)
        confirm_account(db, 'ann alpha', 'instagram', 'annalpha', 'Ann Alpha', bio='https://bsky.app/profile/viabio.bsky.social')
        with db:
            db.execute("INSERT INTO identity_override VALUES ('bluesky','did:bio','ann alpha','reject',NULL)")
        f = Fakes(profiles={('bluesky', 'viabio.bsky.social'): cand('bluesky', 'did:bio', 'Ann Alpha')},
                  search={('bluesky', 'Ann Alpha'): [cand('bluesky', 'did:s', 'Ann Alpha')]})
        report = self.go(people, db, f, ['bluesky'])
        self.assertEqual([(s['account'], s['method']) for s in discovery.pending(db)], [('did:s', 'name_search')])
        self.assertEqual(report['bluesky']['suggested'], 1)
        # when every hit is declined the outcome is 'none', not 'suggested'
        db.execute('DELETE FROM suggestion'); db.execute('DELETE FROM lookup'); db.commit()
        with db:
            db.execute("INSERT INTO identity_override VALUES ('bluesky','did:s','ann alpha','reject',NULL)")
        report = self.go(people, db, f, ['bluesky'])
        self.assertEqual((db.execute('SELECT outcome FROM lookup').fetchone()[0], report['bluesky']['suggested']), ('none', 0))

    def test_cap_limits_the_people_a_run_considers(self):
        people = [person(str(i), f'Pat Person{chr(97 + i)}') for i in range(3)]
        db = graph(people)
        report = self.go(people, db, Fakes(), ['bluesky'], cap=2)
        self.assertEqual(report['bluesky']['considered'], 2)

    def test_lock_is_held_only_around_each_write_and_released(self):
        people = [person('a', 'Ann Alpha'), person('b', 'Bob Beta')]
        db, seen = graph(people), []
        lock = self.data / 'Pilot/refresh.lock'

        class Spy(Fakes):
            def check(s, *a):
                seen.append(lock.exists())  # lookups run without the lock
                super().check(*a)
        self.go(people, db, Spy(), ['bluesky'])
        self.assertEqual(seen, [False, False])
        self.assertFalse(lock.exists())
        self.assertEqual(db.execute('SELECT COUNT(*) FROM lookup').fetchone()[0], 2)

    def test_a_refresh_starting_mid_run_stops_it_cleanly(self):
        people = [person('a', 'Ann Alpha', '2026-12-10'), person('b', 'Bob Beta', '2026-12-09'), person('c', 'Cy Gamma', '2026-12-08')]
        db = graph(people)
        lock = self.data / 'Pilot/refresh.lock'

        class Starts(Fakes):
            def check(s, *a):
                super().check(*a)
                if len(s.calls) == 2:
                    lock.write_text('1')  # a refresh begins while the second person is being looked up
        f, sleeps = Starts(), []
        report = self.go(people, db, f, ['bluesky', 'x'], sleeps=sleeps)
        self.assertEqual(report['bluesky']['considered'], 1)
        self.assertEqual(report['bluesky']['failed'], 'lock_held: lock held by another writer (refresh or Matching save)')
        self.assertEqual(sleeps, [1] * 10)  # waited about 10 s before giving up
        self.assertNotIn('x', report)  # the run stopped; later networks were not started
        self.assertEqual(db.execute('SELECT contact_norm FROM lookup').fetchall(), [('ann alpha',)])
        self.assertTrue(lock.exists())  # the other writer's lock is left alone

    def test_a_lock_that_clears_within_the_wait_lets_the_write_through(self):
        people = [person('a', 'Ann Alpha')]
        db, lock, sleeps = graph(people), self.data / 'Pilot/refresh.lock', []
        lock.write_text('1')

        class Frees(list):
            def append(s, x):
                super().append(x)
                if len(s) == 3:
                    lock.unlink()
        report = self.go(people, db, Fakes(), ['bluesky'], sleeps=Frees())
        self.assertIsNone(report['bluesky']['failed'])
        self.assertEqual(report['bluesky']['considered'], 1)

    def _with(self, platforms):
        a = args(self.data)
        a.platform = platforms
        return a


class Clues(unittest.TestCase):
    def test_usernames_and_bio_links_from_confirmed_accounts(self):
        db = graph([person('a', 'Ann Alpha')])
        confirm_account(db, 'ann alpha', 'instagram', 'annalpha', 'Ann Alpha', bio='https://www.tiktok.com/@ann.tt')
        confirm_account(db, 'ann alpha', 'bluesky', 'did:plc:abc', 'Ann Alpha')
        api = Fakes(profiles={('bluesky', 'did:plc:abc'): discovery.Candidate('bluesky', 'did:plc:abc', 'ann.bsky.social', 'Ann Alpha',
                                                                              'also https://x.com/ann_x')})
        c = discover.clues(db, 'ann alpha', api)
        self.assertEqual(c['usernames'], {'annalpha', 'ann.bsky.social'})
        self.assertEqual(sorted(c['bio_links']), [('tiktok', 'ann.tt', 'instagram'), ('x', 'ann_x', 'bluesky')])
        self.assertTrue(all(call[0] == 'bluesky' for call in api.calls))  # no browser for clues


class Main(Env):
    def test_discovery_lock_refuses_overlapping_run(self):
        lock = self.data / 'Pilot' / 'discover.lock'
        with discover.discovery_lock(lock):
            with mock.patch.object(discover, 'run') as run:
                self.assertEqual(discover.main(['--data', str(self.data)]), 1)
                run.assert_not_called()
        with discover.discovery_lock(lock):
            pass

    def test_discovery_lock_blocks_another_process_and_releases(self):
        import subprocess
        lock = self.data / 'Pilot' / 'discover.lock'
        code = "import sys; import discover; p=sys.argv[1];\ntry:\n with discover.discovery_lock(__import__('pathlib').Path(p)): pass\nexcept discover._LockHeld: sys.exit(7)"
        env = dict(__import__('os').environ, PYTHONPATH=str(Path(discover.__file__).parent))
        with discover.discovery_lock(lock):
            child = subprocess.run([sys.executable, '-c', code, str(lock)], env=env, capture_output=True)
            self.assertEqual(child.returncode, 7, child.stderr.decode())
        child = subprocess.run([sys.executable, '-c', code, str(lock)], env=env, capture_output=True)
        self.assertEqual(child.returncode, 0, child.stderr.decode())

    def test_launch_browser_when_requested_and_absent(self):
        with mock.patch.object(refresh, 'browser_is_up', return_value=False), \
             mock.patch.object(refresh, 'launch_browser', return_value=True) as launch, \
             mock.patch.object(discover, 'run', return_value={}):
            self.assertEqual(discover.main(['--data', str(self.data), '--port', '9444', '--launch-browser']), 0)
        launch.assert_called_once_with(self.data, 9444)

    def test_existing_browser_is_reused(self):
        with mock.patch.object(refresh, 'browser_is_up', return_value=True), \
             mock.patch.object(refresh, 'launch_browser') as launch, \
             mock.patch.object(discover, 'run', return_value={}):
            self.assertEqual(discover.main(['--data', str(self.data), '--launch-browser']), 0)
        launch.assert_not_called()

    def test_failed_launch_stops_before_writes(self):
        with mock.patch.object(refresh, 'browser_is_up', return_value=False), \
             mock.patch.object(refresh, 'launch_browser', return_value=False), \
             mock.patch.object(discover, 'run') as run, mock.patch('sys.stderr') as err:
            self.assertEqual(discover.main(['--data', str(self.data), '--launch-browser']), 1)
        run.assert_not_called()
        self.assertIn('could not start', ''.join(c.args[0] for c in err.write.call_args_list))
        self.assertFalse((self.data / 'Pilot/discover-report.json').exists())

    def test_dry_run_prints_sizes_and_writes_nothing(self):
        people = [person('a', 'Ann Alpha'), person('b', 'Bob Beta')]
        (self.data / 'Review/relationship-review.json').write_text(json.dumps({'people': people}))
        db = sqlite3.connect(self.data / 'graph.db')
        db.executescript(g.SCHEMA.split('CREATE TABLE IF NOT EXISTS suggestion')[0])  # an older graph without discovery tables
        db.commit(); db.close()
        before = (self.data / 'graph.db').read_bytes()
        with mock.patch.object(discover, 'run', side_effect=AssertionError('network')), \
             mock.patch.object(refresh, 'launch_browser', side_effect=AssertionError('launch')), mock.patch('builtins.print') as pr:
            code = discover.main(['--data', str(self.data), '--dry-run', '--launch-browser', '--platform', 'x', '--platform', 'linkedin'])
        self.assertEqual(code, 0)
        self.assertEqual([c.args[0] for c in pr.call_args_list], ['x: 2 to look up', 'linkedin: 2 to look up'])
        self.assertEqual((self.data / 'graph.db').read_bytes(), before)
        self.assertFalse((self.data / 'Pilot/discover-report.json').exists())

    def test_exit_1_and_report_when_a_network_failed(self):
        (self.data / 'Review/relationship-review.json').write_text('{"people": []}')
        rep = {'tiktok': {'considered': 0, 'lookups': 1, 'suggested': 0, 'ambiguous': 0, 'failed': 'challenge'}}
        with mock.patch.object(discover, 'run', return_value=rep):
            self.assertEqual(discover.main(['--data', str(self.data)]), 1)
        self.assertEqual(json.loads((self.data / 'Pilot/discover-report.json').read_text())['networks'], rep)
        self.assertFalse((self.data / 'Pilot/refresh.lock').exists())

    def test_a_fresh_refresh_lock_refuses_the_run(self):
        (self.data / 'Pilot/refresh.lock').write_text('1')
        with mock.patch.object(discover, 'run', side_effect=AssertionError('ran')), mock.patch('sys.stderr') as err:
            self.assertEqual(discover.main(['--data', str(self.data)]), 1)
        self.assertIn('REFUSED', ''.join(c.args[0] for c in err.write.call_args_list))
        self.assertTrue((self.data / 'Pilot/refresh.lock').exists())


class DeploymentAdapter(unittest.TestCase):
    def test_discovery_adapter_requests_browser_launch(self):
        adapter = Path.home() / '.hermes/scripts/last_watch_discover.py'
        if not adapter.exists():
            self.skipTest('Discovery adapter not installed')
        with mock.patch.object(sys, 'argv', [str(adapter)]), mock.patch('os.execv') as execute, \
             mock.patch('os.chdir'), mock.patch('os.umask'), mock.patch.dict('os.environ'):
            runpy.run_path(str(adapter), run_name='__main__')
        self.assertIn('--launch-browser', execute.call_args.args[1])


class CallBrowser(unittest.TestCase):
    def run_with(self, returncode, stdout='', stderr=''):
        r = SimpleNamespace(returncode=returncode, stdout=stdout, stderr=stderr)
        with mock.patch.object(discover.subprocess, 'run', return_value=r):
            return discover.call_browser('x', 'search', 'Ann Alpha')

    def test_ok_returns_candidates(self):
        out = '{"state":"ok","candidates":[{"account":"ann","handle":"@ann","display_name":"Ann Alpha","bio":"hi"}]}\n'
        self.assertEqual(self.run_with(0, out), [discovery.Candidate('x', 'ann', '@ann', 'Ann Alpha', 'hi')])

    def timeout(self, stderr):
        err = discover.subprocess.TimeoutExpired(['node'], 90, stderr=stderr)
        with mock.patch.object(discover.subprocess, 'run', side_effect=err), mock.patch.object(discover, 'close_tab') as close:
            with self.assertRaisesRegex(RuntimeError, 'timed out'):
                discover.call_browser('x', 'search', 'Ann Alpha', port=9444)
        return close

    def test_a_timeout_closes_the_tab_the_child_opened(self):
        for stderr in ('target-id: AB12-cd\nlater noise\n', b'target-id: AB12-cd\n'):
            self.timeout(stderr).assert_called_once_with(9444, 'AB12-cd')

    def test_a_timeout_before_the_tab_opened_closes_nothing(self):
        self.timeout('').assert_not_called()
        self.timeout(None).assert_not_called()

    def test_close_tab_asks_the_browser_to_close_only_a_plain_target_id(self):
        urls = []
        with mock.patch.object(discover, 'urlopen', lambda url, timeout: urls.append(url) or mock.Mock()):
            discover.close_tab(9444, 'AB12-cd')
            discover.close_tab(9444, '../json/new')
        self.assertEqual(urls, ['http://127.0.0.1:9444/json/close/AB12-cd'])

    def test_browser_script_announces_its_tab_first(self):
        src = (Path(discover.__file__).parent / 'discover_browser.mjs').read_text()
        self.assertIn("console.error(`target-id: ${tab.id}`)", src)

    def test_exit_3_is_blocked(self):
        with self.assertRaises(discovery.Blocked) as e:
            self.run_with(3, '{"state":"blocked","reason":"login_required"}\n')
        self.assertEqual(e.exception.reason, 'login_required')

    def test_other_failures_raise(self):
        for rc, out in ((1, ''), (0, 'not json'), (0, '{"state":"ok"}')):
            with self.assertRaises(RuntimeError):
                self.run_with(rc, out, 'boom')


if __name__ == '__main__':
    unittest.main()
