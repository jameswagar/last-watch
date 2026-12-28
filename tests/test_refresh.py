import io, json, sys, tempfile, unittest
from contextlib import closing, redirect_stderr, redirect_stdout
from datetime import date, timedelta
from pathlib import Path

import test_zeitgeist  # exposes scripts on import path
import refresh
import graph_store


class Args:
    def __init__(self, **kw):
        base = dict(data=Path('/d'), window_days=30, self_name=['Sam Owner'], bluesky_actor='me.bsky.social', per_network=3,
                    instagram=True, facebook=True, bluesky=False, port=9333, networks=None, display_timezone='America/Los_Angeles', skip_connections=False, beeper_index=Path('/b/index.db'),
                    email_to='me@example.org', dashboard_url='https://dashboard.example/', youtube_channel=[],
                    new_days=30, dismiss_days=30, connection_days=7, not_now_days=45)
        base.update(kw)
        self.__dict__.update(base)


class Plan(unittest.TestCase):
    def names(self, steps):
        return [s.name for s in steps]

    def test_one_window_value_reaches_every_collector_and_the_dashboard(self):
        steps = refresh.plan(Args(window_days=45), browser_up=True)
        for step in steps:
            if step.name.startswith(('watchlist', 'pilot')):
                self.assertIn('--window-days', step.argv, step.name)
                self.assertEqual(step.argv[step.argv.index('--window-days') + 1], '45', step.name)

    def test_order_is_graph_then_crossref_then_profiles_then_dashboard(self):
        names = self.names(refresh.plan(Args(), browser_up=True))
        self.assertLess(names.index('connections linkedin'), names.index('crossref'))
        self.assertLess(names.index('connections x'), names.index('crossref'))
        self.assertLess(names.index('crossref'), names.index('watchlist'))
        self.assertLess(names.index('watchlist'), names.index('pilot'))
        self.assertEqual(names[-2:], ['pilot', 'clear caches'])

    def test_the_browser_caches_are_emptied_last_when_the_browser_is_open(self):
        steps = refresh.plan(Args(send_email=True), browser_up=True)
        self.assertEqual(steps[-1].name, 'clear caches')
        self.assertTrue(steps[-1].needs_browser)
        self.assertEqual(steps[-1].argv[-2:], ['--port', '9333'])
        self.assertNotIn('clear caches', self.names(refresh.plan(Args(), browser_up=False)))

    def test_without_the_browser_only_public_steps_are_planned_and_gaps_are_declared(self):
        steps = refresh.plan(Args(), browser_up=False)
        self.assertEqual([s.name for s in steps if s.needs_browser], [])
        skipped = refresh.skipped(Args(), browser_up=False)
        self.assertIn('connections linkedin', skipped)
        self.assertIn('watchlist', skipped)
        pilot = next(s for s in steps if s.name == 'pilot')
        self.assertNotIn('--facebook-port', pilot.argv)
        self.assertNotIn('--instagram-port', pilot.argv)

    def test_the_email_is_sent_last_from_this_runs_pilot_result(self):
        steps = refresh.plan(Args(send_email=True), browser_up=True, started='2026-12-16T15:00:00+00:00')
        names = self.names(steps)
        self.assertEqual(names[-3:], ['pilot', 'email', 'clear caches'])
        pilot, email = steps[-3:-1]
        result = pilot.argv[pilot.argv.index('--result') + 1]
        self.assertEqual(email.argv[email.argv.index('--result') + 1], result)
        self.assertEqual(email.argv[email.argv.index('--since') + 1], '2026-12-16T15:00:00+00:00')
        self.assertEqual(email.argv[email.argv.index('--to') + 1], 'me@example.org')
        self.assertEqual(email.argv[email.argv.index('--dashboard') + 1], 'https://dashboard.example/')

    def test_watched_youtube_channels_reach_the_pilot(self):
        steps = refresh.plan(Args(youtube=True, youtube_channel=['@fixturechannel=Ann Approved']), browser_up=True)
        pilot = next(s for s in steps if s.name == 'pilot')
        self.assertIn('--youtube', pilot.argv)
        self.assertEqual(pilot.argv[pilot.argv.index('--youtube-channel') + 1], '@fixturechannel=Ann Approved')

    def test_new_contact_and_dismiss_periods_reach_the_pilot(self):
        pilot = next(s for s in refresh.plan(Args(new_days=14, dismiss_days=7), browser_up=True) if s.name == 'pilot')
        self.assertEqual(pilot.argv[pilot.argv.index('--new-days') + 1], '14')
        for name in ('watchlist', 'pilot'):  # both offer the same people
            step = next(s for s in refresh.plan(Args(not_now_days=60), browser_up=True) if s.name == name)
            self.assertEqual(step.argv[step.argv.index('--not-now-days') + 1], '60')
        self.assertEqual(pilot.argv[pilot.argv.index('--dismiss-days') + 1], '7')

    def dry_run(self, data, *extra):
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(refresh.main(['--data', str(data), '--dry-run', *extra]), 0)
        return {line.split(':', 1)[0]: line.split(':', 1)[1].split() for line in out.getvalue().splitlines() if ':' in line and not line.startswith('SKIPPED')}

    def test_settings_file_feeds_the_run_and_flags_win(self):
        import settings
        from datetime import datetime, timezone
        with tempfile.TemporaryDirectory() as d, tempfile.NamedTemporaryFile() as beeper:
            settings.save(Path(d), {'self_names': ['Sam Owner'], 'beeper_index': beeper.name, 'post_window_days': 45, 'dismiss_days': 9,
                                    'youtube': True, 'youtube_channels': [{'channel': '@fixturechannel', 'name': 'Ann Approved'}],
                                    'send_email': True, 'email_to': 'sam@example.org', 'dashboard_url': 'https://dash.example/'},
                          datetime(2026, 12, 17, tzinfo=timezone.utc))
            steps = self.dry_run(d, '--port', '1')
            pilot, email = steps['pilot'], steps['email']
            for flag, value in (('--window-days', '45'), ('--dismiss-days', '9'), ('--self-name', 'Sam'), ('--beeper-index', beeper.name)):
                self.assertEqual(pilot[pilot.index(flag) + 1], value, flag)
            self.assertIn('@fixturechannel=Ann', pilot)
            self.assertEqual(email[email.index('--to') + 1], 'sam@example.org')
            pilot = self.dry_run(d, '--port', '1', '--window-days', '10')['pilot']
            self.assertEqual(pilot[pilot.index('--window-days') + 1], '10')

    def test_no_send_email_beats_settings(self):
        import settings
        from datetime import datetime, timezone
        with tempfile.TemporaryDirectory() as d, tempfile.NamedTemporaryFile() as beeper:
            settings.save(Path(d), {'self_names': ['Sam Owner'], 'beeper_index': beeper.name, 'send_email': True,
                                    'email_to': 'sam@example.org', 'dashboard_url': 'https://dash.example/'},
                          datetime(2026, 12, 17, tzinfo=timezone.utc))
            self.assertIn('email', self.dry_run(d, '--port', '1'))
            self.assertNotIn('email', self.dry_run(d, '--port', '1', '--no-send-email'))

    def test_report_records_when_the_run_finished(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / 'Pilot').mkdir()
            with redirect_stdout(io.StringIO()):
                refresh.run(Args(data=Path(d), port=1), [], [], True, '2026-12-17T16:00:00+00:00')
            report = json.loads((Path(d) / 'Pilot/refresh-report.json').read_text())
            self.assertGreaterEqual(report['finished'], report['started'])

    def test_an_invalid_settings_file_stops_the_refresh(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / 'Settings').mkdir()
            (Path(d) / 'Settings/settings.json').write_text(json.dumps({'schema_version': 1, 'values': {'post_window_days': 2}}))
            err = io.StringIO()
            with self.assertRaises(SystemExit), redirect_stderr(err):
                refresh.main(['--data', d, '--dry-run', '--beeper-index', '/b'])
            self.assertIn('post_window_days', err.getvalue())

    def test_email_and_channel_settings_are_checked_before_anything_runs(self):
        base = ['--data', '/nonexistent', '--beeper-index', '/b/index.db', '--dry-run']
        for extra in (['--send-email'], ['--send-email', '--email-to', 'me@example.org'], ['--youtube-channel', '@fixturechannel']):
            with self.assertRaises(SystemExit, msg=extra), redirect_stderr(io.StringIO()):
                refresh.main(base + extra)

    def test_no_email_unless_asked(self):
        names = self.names(refresh.plan(Args(), browser_up=True))
        self.assertNotIn('email', names)

    def test_every_connection_list_is_read_when_all_are_due(self):
        names = self.names(refresh.plan(Args(), True))
        self.assertIn('connections instagram', names)
        self.assertIn('connections tiktok', names)
        self.assertLess(names.index('connections tiktok'), names.index('crossref'))

    def test_refresh_passes_review_and_decisions_to_pilot(self):
        argv = next(s for s in refresh.plan(Args(), browser_up=False) if s.name == 'pilot').argv
        self.assertEqual(argv[argv.index('--review') + 1], str(Path('/d') / 'Review/relationship-review.json'))
        self.assertEqual(argv[argv.index('--decisions') + 1], str(Path('/d') / 'Pilot/watch-decisions.json'))
        self.assertEqual(argv[argv.index('--new-days') + 1], '30')

    def test_skip_connections_keeps_the_existing_graph(self):
        names = self.names(refresh.plan(Args(skip_connections=True), browser_up=True))
        self.assertFalse([n for n in names if n.startswith('connections')])


class Daily(unittest.TestCase):
    def test_bluesky_feed_runs_without_naming_an_account_and_follows_stay_opt_in(self):
        steps = refresh.plan(Args(bluesky_actor=None, bluesky=True), browser_up=True)
        self.assertIn('--bluesky', next(s for s in steps if s.name == 'pilot').argv)
        self.assertNotIn('bluesky follows', [s.name for s in steps])
        quiet = refresh.plan(Args(bluesky_actor=None, bluesky=False), browser_up=True)
        self.assertNotIn('--bluesky', next(s for s in quiet if s.name == 'pilot').argv)

    def test_the_dedicated_browser_command_is_visible_synced_off_and_loopback_only(self):
        argv = refresh.browser_command('/c/chrome', Path('/d'), 9333)
        self.assertEqual(argv[0], '/c/chrome')
        self.assertIn('--user-data-dir=' + str(Path('/d') / 'Browser'), argv)
        self.assertIn('--remote-debugging-address=127.0.0.1', argv)
        self.assertIn('--remote-debugging-port=9333', argv)
        self.assertIn('--disable-sync', argv)
        self.assertFalse([a for a in argv if 'headless' in a])
        for flag in ('--disable-backgrounding-occluded-windows', '--disable-renderer-backgrounding', '--disable-background-timer-throttling'):
            self.assertIn(flag, argv)

    def test_one_scheduled_writer_at_a_time_and_a_crashed_lock_expires(self):
        with tempfile.TemporaryDirectory() as d:
            lock = Path(d) / 'refresh.lock'
            self.assertTrue(refresh.take_lock(lock, now=1000))
            self.assertFalse(refresh.take_lock(lock, now=1000 + 60))
            self.assertTrue(refresh.take_lock(lock, now=1000 + refresh.LOCK_SECONDS + 1))
            refresh.drop_lock(lock)
            self.assertFalse(lock.exists())
            self.assertTrue(refresh.take_lock(lock, now=5000))


class ConnectionsDue(unittest.TestCase):
    """The long connection lists are re-read weekly, so the daily run spends its time on profiles."""
    TODAY = date(2026, 12, 16)

    def due(self, stored, days=7):
        with tempfile.TemporaryDirectory() as d:
            db_path = Path(d) / 'graph.db'
            with closing(graph_store.connect(db_path)) as db:
                for site, at in stored.items():
                    graph_store.ingest_connections(db, site, refresh.CONNECTION_SITES[site], [('Ada Example', 'ada')], now=at)
            return refresh.connections_due(db_path, days, self.TODAY)

    def test_a_list_is_due_after_the_interval_and_not_before(self):
        due, last = self.due({'linkedin': '2026-12-09T23:00:00+00:00', 'x': '2026-12-10T01:00:00+00:00'})
        self.assertIn('linkedin', due)      # seven calendar days, even if the clock time is a little earlier
        self.assertNotIn('x', due)
        self.assertEqual(last['x'], date(2026, 12, 10))

    def test_a_list_never_read_is_due(self):
        self.assertEqual(self.due({})[0], set(refresh.CONNECTION_SITES))
        self.assertEqual(refresh.connections_due(Path('/nonexistent/graph.db'), 7, self.TODAY)[0], set(refresh.CONNECTION_SITES))

    def test_only_due_lists_are_planned_and_the_rest_still_happens(self):
        names = [s.name for s in refresh.plan(Args(), True, due={'x'})]
        self.assertEqual([n for n in names if n.startswith('connections ')], ['connections x'])
        self.assertIn('bluesky follows', names)
        self.assertIn('crossref', names)

    def test_a_list_that_is_not_due_is_not_a_gap_when_the_browser_is_closed(self):
        gaps = refresh.skipped(Args(), False, due={'x'})
        self.assertIn('connections x', gaps)
        self.assertNotIn('connections linkedin', gaps)

    def test_a_failed_weekly_read_keeps_the_snapshot_for_a_week_past_due(self):
        step = next(s for s in refresh.plan(Args(), True) if s.name == 'connections x')
        self.assertEqual(step.grace, timedelta(days=14))


class Problems(unittest.TestCase):
    def test_sources_a_step_could_not_read_are_reported_and_printed(self):
        step = refresh.Step('pilot', [sys.executable, '-c', "print('Not read: Facebook (no posts)'); print('\\n'.join('line %d' % i for i in range(9))); raise SystemExit(1)"])
        result = refresh.run_step(step, Path('/unused'))
        self.assertEqual(result['problems'], ['Facebook (no posts)'])
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / 'Pilot').mkdir()
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(refresh.run(Args(data=Path(d)), [step], [], True, 'now'), 1)
            self.assertIn('Not read: Facebook (no posts)', out.getvalue())


class ConnectionFailure(unittest.TestCase):
    """A failed connection read keeps a recent snapshot as a warning; a stale one is still a failure (review #7)."""
    def outcome(self, collected_at):
        import sys
        from contextlib import closing
        from datetime import datetime, timezone
        with tempfile.TemporaryDirectory() as d:
            db_path = Path(d) / 'graph.db'
            with closing(refresh.graph_store.connect(db_path)) as db:
                refresh.graph_store.ingest_connections(db, 'x', 'following', [('Ada Example', 'ada')], now=collected_at)
            step = refresh.Step('connections x', [sys.executable, '-c', 'raise SystemExit(1)'], True, 30,
                                ('x', 'following', str(Path(d) / 'x.json')))
            return refresh.run_step(step, db_path, now=datetime(2026, 12, 16, 16, tzinfo=timezone.utc))

    def test_recent_snapshot_turns_the_failure_into_a_warning(self):
        result = self.outcome('2026-12-14T07:00:00+00:00')
        self.assertFalse(result['ok'])
        self.assertIn('2026-12-14', result['kept'])
        self.assertTrue(refresh.passed(result))

    def test_stale_snapshot_is_still_a_failure(self):
        result = self.outcome('2026-12-01T07:00:00+00:00')
        self.assertNotIn('kept', result)
        self.assertFalse(refresh.passed(result))

    def test_other_steps_are_never_excused(self):
        self.assertFalse(refresh.passed({'step': 'pilot', 'ok': False, 'kept': 'x'}))
        self.assertTrue(refresh.passed({'step': 'pilot', 'ok': True}))


class Snapshot(unittest.TestCase):
    def test_partial_or_shrunken_snapshots_never_replace_a_good_one(self):
        self.assertTrue(refresh.safe_to_ingest({'complete': True, 'rows': [1] * 100}, previous=100))
        self.assertFalse(refresh.safe_to_ingest({'complete': False, 'rows': [1] * 89}, previous=1800))
        self.assertFalse(refresh.safe_to_ingest({'complete': True, 'rows': [1] * 40}, previous=100))
        self.assertTrue(refresh.safe_to_ingest({'complete': True, 'rows': [1] * 10}, previous=0))
        self.assertFalse(refresh.safe_to_ingest({'complete': True, 'rows': []}, previous=0))

    def test_an_empty_read_counts_only_when_the_profile_itself_shows_zero(self):
        self.assertTrue(refresh.safe_to_ingest({'complete': True, 'expected': 0, 'rows': []}, previous=0))
        self.assertFalse(refresh.safe_to_ingest({'complete': True, 'expected': None, 'rows': []}, previous=0))
        self.assertFalse(refresh.safe_to_ingest({'complete': True, 'expected': 5, 'rows': []}, previous=0))
        self.assertFalse(refresh.safe_to_ingest({'complete': False, 'expected': 0, 'rows': []}, previous=0))
        self.assertFalse(refresh.safe_to_ingest({'complete': True, 'expected': 0, 'rows': []}, previous=50))  # 50 -> 0 is still a shrink

    def test_an_empty_snapshot_ingests_cleanly(self):
        with tempfile.TemporaryDirectory() as d, closing(graph_store.connect(Path(d) / 'g.db')) as db:
            self.assertEqual(graph_store.ingest_connections(db, 'tiktok', 'following', []), 0)


if __name__ == '__main__':
    unittest.main()
