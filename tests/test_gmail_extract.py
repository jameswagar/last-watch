import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import gmail_extract as gx
import relationship_rank as rr

ME = 'me@home.example'
START, END = 1_000_000, 2_000_000


def msg(frm, to, ts=1_500_000, labels=(), cc='', extra=None, message_id=None):
    headers = [{'name': 'From', 'value': frm}, {'name': 'To', 'value': to}]
    if cc:
        headers.append({'name': 'Cc', 'value': cc})
    if message_id:
        headers.append({'name': 'Message-ID', 'value': message_id})
    headers += [{'name': k, 'value': v} for k, v in (extra or {}).items()]
    return {'internalDate': str(ts * 1000), 'labelIds': list(labels), 'payload': {'headers': headers}}


class FakeFetcher:
    def __init__(self, messages, errors=None):
        self.messages, self.errors, self.fetched, self.queries = messages, errors or {}, [], []

    def list_ids(self, query):
        self.queries.append(query)
        return sorted(self.messages)

    def fetch(self, ids):
        self.fetched.extend(ids)
        ok = {i: self.messages[i] for i in ids if i not in self.errors}
        return ok, {i: self.errors[i] for i in ids if i in self.errors}


class Classify(unittest.TestCase):
    def go(self, **kw):
        m = msg(**kw)
        return gx.classify(m['payload']['headers'], m['labelIds'], {ME}, 'acct', 'id1')

    def test_outbound_and_inbound_one_to_one(self):
        out = self.go(frm=f'Me <{ME}>', to='Ada Example <ADA@Example.com>')
        self.assertEqual(out[:3], ('email:ada@example.com', 'Ada Example', True))
        back = self.go(frm='Ada Example <ada@example.com>', to=ME)
        self.assertEqual(back[:3], ('email:ada@example.com', 'Ada Example', False))

    def test_sent_label_counts_as_outbound_even_from_an_alias(self):
        got = self.go(frm='Me <other-alias@home.example>', to='ada@example.com', labels=['SENT'])
        self.assertEqual(got[0], 'email:ada@example.com')
        self.assertTrue(got[2])

    def test_group_mail_bulk_and_automated_mail_is_ignored(self):
        self.assertIsNone(self.go(frm=ME, to='a@example.com, b@example.com'))
        self.assertIsNone(self.go(frm=ME, to='a@example.com', cc='b@example.com'))
        self.assertIsNone(self.go(frm='a@example.com', to=ME, extra={'List-Unsubscribe': '<x>'}))
        self.assertIsNone(self.go(frm='a@example.com', to=ME, extra={'Precedence': 'bulk'}))
        self.assertIsNone(self.go(frm='a@example.com', to=ME, extra={'Auto-Submitted': 'auto-generated'}))
        self.assertIsNone(self.go(frm='noreply@example.com', to=ME))
        self.assertIsNone(self.go(frm='a@example.com', to='someone-else@example.com'))
        self.assertIsNotNone(self.go(frm='a@example.com', to=ME, extra={'Auto-Submitted': 'no'}))

    def test_event_id_uses_message_id_so_the_same_mail_in_two_accounts_counts_once(self):
        one = self.go(frm=ME, to='a@example.com', message_id='<X@y>')
        two = gx.classify(msg(ME, 'a@example.com', message_id='<x@Y>')['payload']['headers'], [], {ME}, 'other-account', 'zzz')
        self.assertEqual(one[3], two[3])


class HttpStatus(Exception):
    """Stands in for googleapiclient's HttpError, which exposes the status as .resp.status."""

    def __init__(self, status):
        super().__init__(status)
        self.resp = type('Resp', (), {'status': status})()


class RetryEach(unittest.TestCase):
    class Request:
        def __init__(self, outcomes):
            self.outcomes = outcomes

        def execute(self, num_retries=0):
            outcome = self.outcomes.pop(0)
            if isinstance(outcome, int):
                raise HttpStatus(outcome)
            return outcome

    def test_rate_limited_messages_are_retried_with_backoff_until_readable(self):
        sleeps = []
        queues = {'a': [403, 429, {'id': 'a'}], 'b': [404], 'c': [403] * 6, 'd': [400]}
        results, errors = {}, {m: 403 for m in queues}
        gx.retry_each(lambda m: self.Request(queues[m]), errors, results, attempts=6, sleep=sleeps.append)
        self.assertEqual(results, {'a': {'id': 'a'}})
        self.assertEqual(errors, {'b': 404, 'c': 403, 'd': 400})
        self.assertEqual(sleeps[:2], [2, 4])

    def test_deleted_messages_are_left_alone(self):
        results, errors = {}, {'gone': 404}
        gx.retry_each(lambda m: self.fail('should not refetch'), errors, results)
        self.assertEqual(errors, {'gone': 404})


class Collect(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cache = Path(self.tmp.name) / 'gmail.json'
        self.messages = {
            'm1': msg(ME, 'Ada Example <ada@example.com>', 1_100_000, ['SENT'], message_id='<1@x>'),
            'm2': msg('Ada Example <ada@example.com>', ME, 1_200_000, message_id='<2@x>'),
            'm3': msg('news@example.com', ME, 1_300_000, extra={'List-Id': 'news'}),
        }

    def tearDown(self):
        self.tmp.cleanup()

    def run_collect(self, fetcher):
        return gx.collect(fetcher, START, END, 'acct', self.cache, [ME], pause=0)

    def test_dataset_has_both_directions_and_feeds_the_ranker(self):
        data = self.run_collect(FakeFetcher(self.messages))
        self.assertEqual(sorted((e[3], e[4]) for e in data['events']), [(0, 'Email'), (1, 'Email')])
        self.assertEqual(list(data['peers']), ['email:ada@example.com'])
        rows, _, _, _ = rr.rank([data], [], START, END)
        self.assertEqual([r['n'] for r in rows], ['Ada Example'])
        self.assertEqual(data['coverage']['listed'], 3)

    def test_second_run_fetches_only_new_messages_and_drops_deleted_ones(self):
        first = FakeFetcher(self.messages)
        self.run_collect(first)
        self.assertEqual(first.fetched, ['m1', 'm2', 'm3'])
        del self.messages['m2']
        self.messages['m4'] = msg(ME, 'bob@example.com', 1_400_000, ['SENT'])
        second = FakeFetcher(self.messages)
        data = self.run_collect(second)
        self.assertEqual(second.fetched, ['m4'])
        self.assertEqual(sorted(data['peers']), ['email:ada@example.com', 'email:bob@example.com'])
        self.assertEqual(len(data['events']), 2)

    def test_unreadable_messages_stop_the_run_but_progress_is_kept_for_resume(self):
        flaky = FakeFetcher(self.messages, errors={'m2': 500})
        with self.assertRaisesRegex(RuntimeError, '1 messages could not be read'):
            self.run_collect(flaky)
        resumed = FakeFetcher(self.messages)
        data = self.run_collect(resumed)
        self.assertEqual(resumed.fetched, ['m2'])
        self.assertEqual(len(data['events']), 2)

    def test_message_deleted_between_list_and_fetch_is_not_a_failure(self):
        data = self.run_collect(FakeFetcher(self.messages, errors={'m3': 404}))
        self.assertTrue(data['coverage']['complete'])

    def test_query_excludes_spam_trash_and_drafts_and_cache_is_private(self):
        fetcher = FakeFetcher(self.messages)
        self.run_collect(fetcher)
        self.assertIn('-in:spam', fetcher.queries[0])
        self.assertIn('-in:trash', fetcher.queries[0])
        self.assertIn('-in:drafts', fetcher.queries[0])
        self.assertEqual(self.cache.stat().st_mode & 0o777, 0o600)
        text = self.cache.read_text()
        self.assertNotIn('Subject', text)
        self.assertEqual(set(json.loads(text)), {'version', 'account', 'messages', 'peers'})

    def test_cache_for_another_account_is_not_reused(self):
        self.run_collect(FakeFetcher(self.messages))
        other = FakeFetcher(self.messages)
        gx.collect(other, START, END, 'different-account', self.cache, [ME], pause=0)
        self.assertEqual(other.fetched, ['m1', 'm2', 'm3'])


if __name__ == '__main__':
    unittest.main()
