import json, os, sys, tempfile, time, unittest
from pathlib import Path

import test_zeitgeist  # noqa: F401  exposes scripts on the import path
import refresh
import refresh_now

STEPS = [('connections linkedin', True, 578.9), ('connections x', True, 489.4), ('bluesky follows', True, 0.4), ('crossref', True, 0.1),
         ('watchlist', True, 274.3), ('pilot', True, 165.4), ('email', True, 0.9)]


def report(data, steps=STEPS, skipped=(), ok=True):
    (data / 'Pilot').mkdir(exist_ok=True)
    (data / 'Pilot/refresh-report.json').write_text(json.dumps({
        'started': '2026-12-17T16:00:20+00:00', 'finished': '2026-12-17T16:27:49+00:00', 'skipped': list(skipped), 'ok': ok,
        'steps': [{'step': name, 'ok': good, 'seconds': secs} for name, good, secs in steps]}))


class Status(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def lock(self, age=0):
        (self.data / 'Pilot').mkdir(exist_ok=True)
        lock = self.data / 'Pilot/refresh.lock'
        lock.write_text('1')
        then = time.time() - age
        os.utime(lock, (then, then))
        return then

    def test_nothing_known_yet(self):
        self.assertEqual(refresh_now.status(self.data, False, None),
                         {'running': False, 'since': None, 'last': None, 'typical_minutes': None})

    def test_a_fresh_lock_means_a_refresh_is_running_since_it_was_taken(self):
        then = self.lock(60)
        state = refresh_now.status(self.data, False, None)
        self.assertTrue(state['running'])
        self.assertAlmostEqual(refresh_now.stamp(state['since']).timestamp(), then, delta=1)

    def test_a_crashed_runs_old_lock_is_not_running(self):
        self.lock(refresh.LOCK_SECONDS + 60)
        self.assertFalse(refresh_now.status(self.data, False, None)['running'])

    def test_a_started_process_counts_before_it_takes_the_lock(self):
        state = refresh_now.status(self.data, True, '2026-12-17T22:02:00+00:00')
        self.assertEqual((state['running'], state['since']), (True, '2026-12-17T22:02:00+00:00'))

    def test_the_last_report_names_failed_and_skipped_steps(self):
        report(self.data, [('watchlist', True, 10), ('pilot', False, 5)], skipped=['watchlist'], ok=False)
        last = refresh_now.status(self.data, False, None)['last']
        self.assertEqual(last, {'started': '2026-12-17T16:00:20+00:00', 'finished': '2026-12-17T16:27:49+00:00', 'ok': False,
                                'failed': ['pilot'], 'skipped': ['watchlist'], 'problems': []})

    def test_usual_length_counts_only_the_steps_a_posts_refresh_runs(self):
        report(self.data)
        self.assertEqual(refresh_now.status(self.data, False, None)['typical_minutes'], 8)  # 274.3 + 165.4 seconds
        report(self.data, [('connections x', True, 400)])
        self.assertIsNone(refresh_now.status(self.data, False, None)['typical_minutes'])


class Start(unittest.TestCase):
    def test_the_command_runs_detached_and_its_output_goes_to_an_owner_only_log(self):
        with tempfile.TemporaryDirectory() as d:
            data = Path(d)
            (data / 'Pilot').mkdir()
            marker = data / 'marker'
            code = f"import pathlib; pathlib.Path({str(marker)!r}).write_text('ran'); print('hello from the refresh')"
            proc = refresh_now.start(f'{sys.executable} -c "{code}"', data, data)
            self.assertEqual(proc.wait(10), 0)
            self.assertEqual(marker.read_text(), 'ran')
            log = data / 'Pilot/refresh-now.log'
            self.assertIn('hello from the refresh', log.read_text())
            self.assertEqual(log.stat().st_mode & 0o777, 0o600)

    def test_the_refresh_has_its_own_session_so_restarting_the_listener_leaves_it_running(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / 'Pilot').mkdir()
            proc = refresh_now.start(f'{sys.executable} -c "import time; time.sleep(30)"', Path(d), Path(d))
            try:
                self.assertEqual(os.getsid(proc.pid), proc.pid)
            finally:
                proc.kill()
                proc.wait()


if __name__ == '__main__':
    unittest.main()
