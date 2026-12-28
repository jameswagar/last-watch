import json, sqlite3, sys, tempfile, threading, unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import judge  # noqa: E402


def answers(**kw):
    return {k: kw.get(k, 0.05) for k in judge.QUESTIONS}


class Decide(unittest.TestCase):
    def test_tiers(self):
        self.assertEqual(judge.decide(answers(work=0.95)), ('work', 'surface'))
        self.assertEqual(judge.decide(answers(move=0.6)), ('move', 'review'))
        self.assertEqual(judge.decide(answers(travel=0.99, chatter=0.9)), ('other', 'drop'))
        self.assertEqual(judge.decide(answers(work=0.95, chatter=0.9)), ('work', 'review'))
        self.assertEqual(judge.decide({}), ('unjudged', 'unjudged'))

    def test_ties_break_by_name_so_results_never_depend_on_dict_order(self):
        a = answers(work=0.9, move=0.9)
        b = dict(reversed(list(a.items())))
        self.assertEqual(judge.decide(a), judge.decide(b))


class Service(unittest.TestCase):
    def serve(self, handler):
        srv = HTTPServer(('127.0.0.1', 0), handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.shutdown)
        return f'http://127.0.0.1:{srv.server_port}/'

    def test_cache_prevents_a_second_call_and_failures_are_unjudged(self):
        calls = []

        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                calls.append(body['state'])
                calls.append(self.headers['Authorization'])
                out = {'answers': {k: {'type': 'noul', 'noul': 0.9 if k == 'work' else 0.1} for k in body['questions']}}
                self.send_response(200); self.end_headers(); self.wfile.write(json.dumps(out).encode())
            log_message = lambda *a: None

        url = self.serve(H)
        db = sqlite3.connect(':memory:')
        r1 = judge.judge(db, 'I got a new job', key='k', endpoint=url)
        r2 = judge.judge(db, 'I got a new job', key='k', endpoint=url)
        self.assertEqual((r1['label'], r1['tier'], r1['cached']), ('work', 'surface', False))
        self.assertTrue(r2['cached']); self.assertEqual(len(calls), 2)  # one state + one auth header, i.e. a single request
        self.assertEqual(calls[1], 'Bearer k')
        from unittest.mock import patch
        with patch.object(judge, 'call_apple_model', side_effect=RuntimeError('unavailable')):
            self.assertEqual(judge.judge(db, 'other text', key='k', endpoint='http://127.0.0.1:9/')['tier'], 'unjudged')

    def test_rate_limit_falls_back_and_caches_under_apple_model(self):
        from unittest.mock import patch

        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                self.send_response(429)
                self.end_headers()
            log_message = lambda *a: None

        url = self.serve(H)
        with sqlite3.connect(':memory:') as db, patch.object(judge, 'call_apple_model', return_value=answers(work=1), create=True) as fallback:
            first = judge.judge(db, 'New job', key='k', endpoint=url)
            self.assertEqual((first['label'], first['tier']), ('work', 'surface'))
            self.assertEqual(db.execute('SELECT model FROM judgment').fetchone(), ('apple-intelligence',))
            self.assertTrue(judge.judge(db, 'New job', allow_live=False)['cached'])
            fallback.assert_called_once()

    def test_non_rate_limit_failure_uses_apple_without_alert(self):
        from unittest.mock import patch
        db = sqlite3.connect(':memory:')
        with patch.object(judge, 'call_model', side_effect=TimeoutError('offline')), patch.object(
                judge, 'call_apple_model', return_value=answers(work=1)):
            result = judge.judge(db, 'Synthetic new job', key='fixture')
        self.assertEqual((result['label'], result['tier']), ('work', 'surface'))
        self.assertNotIn('error', result)
        self.assertEqual(db.execute('SELECT model FROM judgment').fetchone(), (judge.APPLE_MODEL,))

    def setUp(self):
        judge._jev_down = ''

    def test_apple_is_retried_once_when_briefly_busy(self):
        from unittest.mock import patch
        db = sqlite3.connect(':memory:')
        busy = [RuntimeError('busy'), answers(work=1)]
        with patch.object(judge, 'call_model', side_effect=TimeoutError('offline')), patch.object(judge.time, 'sleep'), patch.object(
                judge, 'call_apple_model', side_effect=busy) as apple:
            result = judge.judge(db, 'Synthetic new job', key='fixture')
        self.assertEqual((result['label'], apple.call_count), ('work', 2))

    def test_after_a_quota_answer_the_rest_of_the_run_skips_jev(self):
        from unittest.mock import patch
        import urllib.error
        db = sqlite3.connect(':memory:')
        quota = urllib.error.HTTPError('u', 429, 'Too Many', {}, None)
        with patch.object(judge, 'call_model', side_effect=quota) as jev, patch.object(judge, 'call_apple_model', return_value=answers(work=1)):
            judge.judge(db, 'first post', key='k')
            judge.judge(db, 'second post', key='k')
            judge.judge(db, 'third post', key='k')
        self.assertEqual(jev.call_count, 1)

    def test_apple_failure_detail_reaches_the_error(self):
        from unittest.mock import patch
        class R:
            returncode, stdout, stderr = 1, '', 'Apple Intelligence scoring unavailable or unsuccessful.\nmore'
        with patch.object(judge.subprocess, 'run', return_value=R):
            with self.assertRaises(RuntimeError) as c:
                judge.call_apple_model('s')
        self.assertIn('scoring unavailable', str(c.exception))

    def test_malformed_answers_are_rejected_not_guessed(self):
        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers['Content-Length']))
                self.send_response(200); self.end_headers(); self.wfile.write(b'{"answers": {"work": {"type": "noul", "noul": 7}}}')
            log_message = lambda *a: None

        from unittest.mock import patch
        with patch.object(judge, 'call_apple_model', side_effect=RuntimeError('unavailable')):
            r = judge.judge(sqlite3.connect(':memory:'), 'x', key='k', endpoint=self.serve(H))
        self.assertEqual(r['tier'], 'unjudged')

    def test_state_hides_identity_and_distinguishes_author_from_tagger(self):
        self.assertIn('written by the account owner', judge.state_for('hi', 'author'))
        self.assertIn('someone else who mentions', judge.state_for('hi', 'tagged'))


class Rescore(unittest.TestCase):
    """An Apple score stands in until Jev can answer; then Jev's replaces it."""
    def setUp(self):
        from unittest.mock import patch
        judge._jev_down = ''
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        with patch.object(judge, 'call_model', side_effect=TimeoutError()), patch.object(judge, 'call_apple_model', return_value=answers(work=1)):
            first = judge.judge(self.db, 'New job', key='k')
        self.assertEqual(first['model'], judge.APPLE_MODEL)
        judge._jev_down = ''

    def test_jev_replaces_an_apple_score_once_it_answers(self):
        from unittest.mock import patch
        with patch.object(judge, 'call_model', return_value=answers(work=.6)) as jev:
            again = judge.judge(self.db, 'New job', key='k', rescore=True)
            self.assertEqual((again['tier'], again['model'], again['cached'], again['rescored']), ('review', judge.MODEL, False, True))
            kept = judge.judge(self.db, 'New job', key='k', rescore=True)
            self.assertEqual((kept['model'], kept['cached']), (judge.MODEL, True))
            self.assertEqual(jev.call_count, 1)

    def test_the_apple_score_stands_when_jev_still_fails_or_is_not_asked(self):
        from unittest.mock import patch
        with patch.object(judge, 'call_model', side_effect=TimeoutError()) as jev, patch.object(judge, 'call_apple_model') as apple:
            for rescore in (False, True, True):
                kept = judge.judge(self.db, 'New job', key='k', rescore=rescore)
                self.assertEqual((kept['label'], kept['model'], kept['cached']), ('work', judge.APPLE_MODEL, True))
            self.assertEqual(jev.call_count, 1)  # not asked at all, then asked once; after a failure the run stops asking
            apple.assert_not_called()

    def test_one_bad_answer_does_not_stop_jev_for_the_run(self):
        from unittest.mock import patch
        with patch.object(judge, 'call_model', side_effect=[ValueError('odd'), answers(move=.9)]), patch.object(judge, 'call_apple_model', return_value=answers()):
            judge.judge(self.db, 'One', key='k')
            self.assertEqual(judge.judge(self.db, 'Two', key='k')['model'], judge.MODEL)


class DeclinedPost(unittest.TestCase):
    def test_decline_does_not_retry_or_return_a_service_error(self):
        from unittest.mock import patch
        import urllib.error

        with sqlite3.connect(':memory:') as db, patch.object(judge, '_jev_down', ''), patch.object(
                judge, 'call_model', side_effect=urllib.error.HTTPError('https://example.invalid', 429, 'quota', None, None)
        ), patch.object(judge, 'call_apple_model', side_effect=judge.AppleDeclined) as apple:
            result = judge.judge(db, 'Fixture', key='fixture')
            self.assertTrue(result['declined'])
            self.assertNotIn('error', result)
            self.assertEqual(db.execute('SELECT count(*) FROM judgment').fetchone(), (0,))
            apple.assert_called_once()


if __name__ == '__main__':
    unittest.main()
