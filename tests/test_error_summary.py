"""The judge-outage line must say what actually went wrong: the real status code and what it means."""
from contextlib import redirect_stderr
from io import StringIO
import sqlite3
import unittest
from unittest.mock import patch

import test_zeitgeist  # noqa: F401  (loads scripts onto sys.path)
import pilot


class SummarizeError(unittest.TestCase):
    def check(self, raw, expected):
        self.assertEqual(pilot.summarize_error(raw), expected)

    def test_http_error_text_from_urllib(self):
        self.check('HTTPError: HTTP Error 429: Too Many Requests',
                   'HTTP 429 (rate limited or usage exhausted)')

    def test_status_in_a_wrapped_runtime_error(self):
        self.check('RuntimeError: Jev rate limited (429). Apple Intelligence requires macOS',
                   'HTTP 429 (rate limited or usage exhausted)')

    def test_common_codes_have_plain_meanings(self):
        cases = {
            400: 'bad request', 401: 'unauthorized: key missing, invalid or expired',
            402: 'payment required: out of credit or usage', 403: 'forbidden: key lacks access or is blocked',
            404: 'not found: endpoint or model gone', 408: 'request timed out', 413: 'request too large',
            422: 'request rejected as invalid', 500: 'server error', 502: 'bad gateway',
            503: 'service unavailable or overloaded', 504: 'gateway timed out',
        }
        for code, meaning in cases.items():
            self.check(f'HTTPError: HTTP Error {code}: whatever', f'HTTP {code} ({meaning})')

    def test_unknown_codes_fall_back_to_their_class(self):
        self.check('HTTPError: HTTP Error 418: teapot', 'HTTP 418 (client error)')
        self.check('HTTPError: HTTP Error 599: odd', 'HTTP 599 (server error)')

    def test_non_http_errors_keep_the_class_name_and_a_short_reason(self):
        self.check('URLError: <urlopen error [Errno 8] nodename nor servname provided>', 'URLError')
        self.check('TimeoutError: timed out', 'TimeoutError')
        self.check('RuntimeError: OPENCODE_GO_API_KEY not found in the environment', 'RuntimeError')

    def test_numbers_that_are_not_status_codes_are_ignored(self):
        self.check('ValueError: expected 15 items, got 429 bytes', 'ValueError')
        self.check('OSError: [Errno 28] No space left on device', 'OSError')

    def test_status_requires_an_http_prefix_or_the_known_jev_wrapper(self):
        for detail in ('(404 lines)', 'batches (500)', 'job status 402', 'first\njob status 429'):
            self.check(f'ValueError: {detail}', 'ValueError')
        self.check('HTTP Error 503: quota counter (429)', 'HTTP 503 (service unavailable or overloaded)')
        self.check('HTTP/1.1 503 Service Unavailable', 'HTTP 503 (service unavailable or overloaded)')
        self.check('http error 429: limited', 'HTTP 429 (rate limited or usage exhausted)')
        self.check('HTTP Error 4290: invalid', 'unknown error')
        self.check('HTTP Error 429.5: invalid', 'unknown error')
        self.check('HTTP status code: 402', 'HTTP 402 (payment required: out of credit or usage)')
        self.check('HTTPError: HTTP Error 200: see status 503', 'HTTPError')

    def test_unrecognized_input_does_not_echo_details(self):
        self.check('x' * 100_000, 'unknown error')
        self.check('raw\nsentinel: fixture token', 'unknown error')
        self.check('ValueError: ' + 'x' * 100_000, 'ValueError')

    def test_empty_or_missing_error(self):
        self.check('', 'unknown error')
        self.check(None, 'unknown error')


class ClassifyKeepsTheCode(unittest.TestCase):
    def test_outage_summary_carries_the_status_code_and_meaning(self):
        db = sqlite3.connect(':memory:')
        now = pilot.lw.stamp('2026-12-14T12:00:00Z')
        post = dict(platform='bluesky', person='Ada', url='https://bsky.app/post/1',
                    at='2026-12-14T12:00:00Z', text='Hello')
        stats = dict(cached=0, live=0, pending=0, error=None)
        outage = {'label': 'unjudged', 'tier': 'unjudged', 'answers': {}, 'cached': False,
                  'error': 'HTTPError: HTTP Error 429: Too Many Requests'}
        with patch.object(pilot.judge, 'judge', return_value=outage):
            pilot.classify(post, now, db, stats)
        self.assertEqual(stats['error'], 'HTTP 429 (rate limited or usage exhausted)')
        self.assertEqual(stats['pending'], 1)
        stderr = StringIO()
        with redirect_stderr(stderr):
            pilot.report_judgment(stats)
        self.assertEqual(stderr.getvalue(),
                         'Jev: 0 new, 0 reused, 1 pending: HTTP 429 (rate limited or usage exhausted)\n')


if __name__ == '__main__':
    unittest.main()
