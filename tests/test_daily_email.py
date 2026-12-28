import json
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

import test_zeitgeist  # loads scripts onto sys.path
import daily_email


class DailyEmail(unittest.TestCase):
    def test_a_pacific_day_is_sent_once(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        sent = []
        def sender():
            sent.append('sent')
            return '<verified@example.com>'
        self.assertEqual(daily_email.deliver_once(db, '2026-12-14', sender), '<verified@example.com>')
        self.assertIsNone(daily_email.deliver_once(db, '2026-12-14', sender))
        self.assertEqual(sent, ['sent'])

    def test_uncertain_send_is_never_automatically_retried(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        def sender():
            raise TimeoutError()
        with self.assertRaises(TimeoutError):
            daily_email.deliver_once(db, '2026-12-14', sender)
        with self.assertRaisesRegex(RuntimeError, 'pending'):
            daily_email.deliver_once(db, '2026-12-14', lambda: self.fail('duplicate send'))


RESULT = {
    'generated_at': '2026-12-16T15:20:00+00:00', 'items': [], 'trending_status': 'No trending news found in the sources checked.',
    'coverage': {'facebook': {'status': 'fresh', 'last_ok': '2026-12-16T15:19:00+00:00', 'matched': 0, 'examined': 3},
                 'bluesky': {'status': 'fresh', 'last_ok': '2026-12-16T15:20:00+00:00', 'matched': 6, 'examined': 82},
                 'mastodon': {'status': 'no matched accounts', 'last_ok': None, 'matched': 0}},
    'profiles': [{'platform': 'linkedin', 'checked_at': '2026-12-16T15:00:00+00:00', 'status': 'sampled', 'name': 'Ada'}],
}


DASH = 'https://dashboard.example/'


class Message(unittest.TestCase):
    def test_the_dashboard_link_opens_the_paper_edition(self):
        self.assertTrue(daily_email.message(RESULT, DASH).startswith('Last Watch dashboard: https://dashboard.example/?edition=paper\n'))

    def test_the_paper_link_keeps_existing_query_parameters(self):
        text = daily_email.message(RESULT, 'https://dashboard.example/?view=feed')
        self.assertTrue(text.startswith('Last Watch dashboard: https://dashboard.example/?view=feed&edition=paper\n'))

    def test_the_paper_link_replaces_a_different_edition(self):
        text = daily_email.message(RESULT, 'https://dashboard.example/?edition=classic')
        self.assertTrue(text.startswith('Last Watch dashboard: https://dashboard.example/?edition=paper\n'))

    def test_coverage_comes_from_the_run_not_fixed_text(self):
        text = daily_email.message(RESULT, DASH)
        self.assertIn('- Facebook: fresh · 0 matched of 3 examined', text)
        self.assertIn('- Bluesky: fresh · 6 matched of 82 examined', text)
        self.assertIn('- LinkedIn: profile samples only', text)
        self.assertIn('- X: collector not run', text)
        self.assertNotIn('other networks are not included yet', text)
        self.assertNotIn('Catch up', text)

    def test_name_only_matches_are_flagged(self):
        item = {'name': 'Ada', 'label': 'work', 'platform': 'linkedin', 'url': 'https://example.com/1'}
        text = daily_email.message({**RESULT, 'items': [{**item, 'name_match': True}, {**item, 'name': 'Bob'}]}, DASH)
        self.assertIn('- Ada: work (LinkedIn) · matched by name only', text)
        self.assertIn('- Bob: work (LinkedIn)\n', text)


class ReadChecks(unittest.TestCase):
    def test_read_checks_are_listed_after_coverage(self):
        warned = [{**RESULT['profiles'][0], 'warnings': ['no posts read, though the last read found some']}]
        text = daily_email.message({**RESULT, 'profiles': warned}, DASH)
        self.assertIn('\nRead checks\n- Ada · LinkedIn, read 2026-12-16: no posts read, though the last read found some\n', text)
        self.assertGreater(text.index('Read checks'), text.index('- X: collector not run'))

    def test_no_section_without_warnings(self):
        self.assertNotIn('Read checks', daily_email.message(RESULT, DASH))


class NewContacts(unittest.TestCase):
    def test_email_lists_newly_flagged(self):
        text = daily_email.message({**RESULT, 'newly_flagged': ['Jane Doe', 'Sam Lee']}, DASH)
        self.assertIn("2 new contacts you're not connected with yet: Jane Doe, Sam Lee", text)
        self.assertGreater(text.index("2 new contacts"), text.index('- X: collector not run'))

    def test_one_contact_is_singular(self):
        self.assertIn("\n1 new contact you're not connected with yet: Jane Doe", daily_email.message({**RESULT, 'newly_flagged': ['Jane Doe']}, DASH))

    def test_no_line_when_nobody_is_new_or_the_key_is_missing(self):
        for r in (RESULT, {**RESULT, 'newly_flagged': []}):
            self.assertNotIn('not connected with yet', daily_email.message(r, DASH))


class Result(unittest.TestCase):
    def write(self, d, result):
        path = Path(d) / 'latest-result.json'
        path.write_text(json.dumps(result))
        return path

    def test_a_result_from_this_run_is_accepted(self):
        with tempfile.TemporaryDirectory() as d:
            got = daily_email.load_result(self.write(d, RESULT), since=daily_email.stamp('2026-12-16T15:00:00Z'))
            self.assertEqual(got['generated_at'], RESULT['generated_at'])

    def test_a_result_older_than_this_run_is_refused(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaisesRegex(RuntimeError, 'older than this run'):
                daily_email.load_result(self.write(d, RESULT), since=daily_email.stamp('2026-12-16T15:30:00Z'))

    def test_a_missing_result_is_refused(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(FileNotFoundError):
                daily_email.load_result(Path(d) / 'missing.json', since=daily_email.stamp('2026-12-16T15:00:00Z'))


STYLE = {'FONT': 'Arial', 'STYLES': {'h2': 'font-size:17px', 'p': 'margin:0', 'ul': 'x', 'li': 'y', 'a': 'color:#1a73e8'}}


class RichHtml(unittest.TestCase):
    def result(self, **kw):
        return {'items': [{'name': 'Jane <b>Doe</b>', 'label': 'pride', 'platform': 'facebook', 'url': 'https://example.com/p?a=1&b=2', 'name_match': True}],
                'trending': [], 'trending_status': 'No trending news found.', 'coverage': {}, 'newly_flagged': ['Sam Lee'], **kw}

    def test_structure_escaping_and_links(self):
        with patch.object(daily_email, 'coverage_summary', return_value=[{'network': 'Facebook', 'status': 'checked'}]), \
                patch.object(daily_email, 'read_check_lines', return_value=['one check']):
            html = daily_email.message_html(self.result(), 'https://dash.example/x', STYLE)
        for want in ('<h1', 'Important updates', '<table', '<ul', 'Original post', 'matched by name only', '1 new contact</b>',
                     'a=1&amp;b=2', 'Jane &lt;b&gt;Doe&lt;/b&gt;', 'edition=paper'):
            self.assertIn(want, html)
        self.assertNotIn('<pre', html)
        self.assertNotIn('<b>Doe', html)

    def test_non_http_urls_are_not_linked_and_empty_items_say_so(self):
        r = self.result(items=[{'name': 'A', 'label': 'x', 'platform': 'x', 'url': 'javascript:alert(1)'}])
        with patch.object(daily_email, 'coverage_summary', return_value=[]), patch.object(daily_email, 'read_check_lines', return_value=[]):
            self.assertNotIn('javascript:', daily_email.message_html(r, 'https://d.example', STYLE))
            self.assertIn('No qualifying updates', daily_email.message_html(self.result(items=[]), 'https://d.example', STYLE))
