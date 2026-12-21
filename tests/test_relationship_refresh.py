import json
import sqlite3
import sys
import tempfile
import time
import unittest
from contextlib import closing, redirect_stderr
import io
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import graph_store as g
import relationship_rank as rr
import relationship_refresh as rf
import build_private_review as review

END = 1_800_000_000
START = END - 5 * 365 * 86400
DAY = 86400


def dataset(host, people):
    """people: {key: (names, aliases)}; every person gets a sent and a received event on different days."""
    ds = {'host': host, 'peers': {}, 'events': [], 'coverage': {}}
    for n, (key, (names, aliases)) in enumerate(sorted(people.items())):
        ds['peers'][key] = {'names': list(names), 'aliases': list(aliases)}
        ds['events'].append([f'{host}{n}a', key, END - 10 * DAY, 1, 'iMessage'])
        ds['events'].append([f'{host}{n}b', key, END - 20 * DAY, 0, 'iMessage'])
    return ds


def meeting(event, email, name='', group=False, series=None):
    return {'event': event, 'series': series or event, 'at': END - 30 * DAY, 'peers': {email: name}, 'group': group}


def calendar(*meetings):
    return {'counts': {'completed_calendars': 1}, 'errors': [], 'meetings': list(meetings)}


class RankTest(unittest.TestCase):
    def test_two_hosts_merge_through_shared_alias_into_one_person(self):
        a = dataset('a', {'beeper:1': (['Ada Example'], ['tel:+12065550101'])})
        b = dataset('b', {'beeper:9': (['Ada Example'], ['tel:+12065550101'])})
        rows, _, _, _ = rr.rank([a, b], [], START, END)
        self.assertEqual([r['n'] for r in rows], ['Ada Example'])
        self.assertEqual(rows[0]['identity_count'], 2)

    def test_one_way_contact_is_not_a_relationship(self):
        ds = dataset('a', {'beeper:1': (['Ada Example'], [])})
        ds['events'] = [e for e in ds['events'] if e[3] == 1]
        rows, _, _, _ = rr.rank([ds], [], START, END)
        self.assertEqual(rows, [])

    def test_email_role_inboxes_are_excluded_even_with_replies(self):
        ds = dataset('a', {
            'email:person@shop.example': (['Pat Agent'], []),
            'email:tickets-182@shop.example': (['Pat Agent'], []),
            'email:brand@shop.example': (['Shop Customer Support'], []),
            'email:support@example.org': (['Ada Help'], []),
            'email:billing@shop.example': (['Billing Team'], []),
            'email:robot@shop.example': (['Shop Systems Inc.'], []),
        })
        for event in ds['events']:
            event[4] = 'Email'
        rows, _, _, _ = rr.rank([ds], [], START, END)
        self.assertEqual([r['n'] for r in rows], ['Pat Agent'])

    def test_role_mail_does_not_override_a_persons_messaging_identity(self):
        role = 'email:agent@vendor.example'
        ds = dataset('a', {role: (['Vendor Help Desk'], []),
                           'beeper:1': (['Ada Example'], [role])})
        for event in ds['events']:
            if event[1] == role:
                event[2] -= 100 * DAY
                event[4] = 'Email'
        rows, _, _, _ = rr.rank([ds], [], START, END)
        self.assertEqual([(r['n'], r['first_source'], r['email_name']) for r in rows],
                         [('Ada Example', 'iMessage', None)])

    def test_review_id_stays_when_a_smaller_key_joins_the_person_later(self):
        first = dataset('a', {'beeper:5': (['Ada Example'], [])})
        rows, _, updates, _ = rr.rank([first], [], START, END)
        original = rows[0]['id']
        later = dataset('a', {'beeper:5': (['Ada Example'], ['beeper:1']), 'beeper:1': (['Ada Example'], [])})
        again, _, _, _ = rr.rank([later], [], START, END, ledger=updates)
        self.assertEqual([r['id'] for r in again], [original])
        fresh, _, _, _ = rr.rank([later], [], START, END)
        self.assertNotEqual(fresh[0]['id'], original)

    def test_merged_people_keep_the_id_that_carries_a_decision(self):
        a = dataset('a', {'beeper:1': (['Ada Example'], []), 'beeper:2': (['Ada E'], [])})
        rows, _, ledger, _ = rr.rank([a], [], START, END)
        ids = {r['n']: r['id'] for r in rows}
        merged = dataset('a', {'beeper:1': (['Ada Example'], ['beeper:2']), 'beeper:2': (['Ada E'], [])})
        out, _, _, notes = rr.rank([merged], [], START, END, ledger=ledger, decided=frozenset({ids['Ada E']}))
        self.assertEqual([r['id'] for r in out], [ids['Ada E']])
        self.assertEqual(notes, [])

    def test_calendar_only_person_and_direct_contact_share_one_id(self):
        ds = dataset('a', {'email:ada@example.com': (['Ada Example'], ['email:ada@example.com'])})
        cal = calendar(meeting('m1', 'ada@example.com', 'Ada Example'), meeting('m2', 'bob@example.com', 'Bob Only'))
        rows, cal_rows, _, _ = rr.rank([ds], [cal], START, END)
        by_name = {r['name']: r['id'] for r in cal_rows}
        self.assertEqual(by_name['Ada Example'], rows[0]['id'])
        self.assertEqual(rows[0]['meetings'], 1)
        self.assertIn('Bob Only', by_name)
        self.assertEqual(len(set(by_name.values())), 2)

    def test_group_meetings_do_not_count_as_small_meetings(self):
        cal = calendar(meeting('m1', 'ada@example.com', 'Ada Example', group=True))
        _, cal_rows, _, _ = rr.rank([], [cal], START, END)
        self.assertEqual((cal_rows[0]['meetings'], cal_rows[0]['small_meetings']), (1, 0))

    def test_ranking_is_deterministic(self):
        people = {f'beeper:{i}': ([f'Person Number{i}'], []) for i in range(8)}
        one = rr.rank([dataset('a', people)], [], START, END)[:2]
        two = rr.rank([dataset('a', dict(reversed(list(people.items()))))], [], START, END)[:2]
        self.assertEqual(one, two)


class CollectTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_remote_success_is_cached_then_reused_when_unreachable_for_a_while(self):
        data = dataset('wm', {'beeper:1': (['Ada Example'], [])})
        out, note = rf.collect_remote('wm', START, END, self.dir, 35, runner=lambda *a: data, now=1000)
        self.assertEqual((out, note), (data, None))

        def down(*a):
            raise RuntimeError('timed out')
        out, note = rf.collect_remote('wm', START, END, self.dir, 35, runner=down, now=1000 + 3 * DAY, sleep=lambda s: None)
        self.assertEqual(out, data)
        self.assertIn('unreachable', note)
        self.assertIn('timed out', note)
        with self.assertRaisesRegex(SystemExit, 'days old'):
            rf.collect_remote('wm', START, END, self.dir, 35, runner=down, now=1000 + 40 * DAY, sleep=lambda s: None)

    def test_flaky_remote_is_retried_before_falling_back(self):
        data = dataset('wm', {'beeper:1': (['Ada Example'], [])})
        calls = []

        def flaky(*a):
            calls.append(1)
            if len(calls) < 3:
                raise RuntimeError('timed out')
            return data
        out, note = rf.collect_remote('wm', START, END, self.dir, 35, runner=flaky, sleep=lambda s: None)
        self.assertEqual((out, note, len(calls)), (data, None, 3))

    def test_remote_without_any_saved_extract_fails_loudly(self):
        def down(*a):
            raise RuntimeError('no route')
        with self.assertRaisesRegex(SystemExit, 'no saved extract'):
            rf.collect_remote('wm', START, END, self.dir, 35, runner=down, sleep=lambda s: None)

    def test_required_calendar_failure_stops_but_optional_is_a_note(self):
        def runner(home, *a):
            if 'bad' in str(home):
                raise RuntimeError('invalid_grant')
            return calendar()
        with self.assertRaisesRegex(SystemExit, 'invalid_grant'):
            rf.collect_calendars([Path('bad')], [], START, END, {'me@x'}, 'python3', runner=runner)
        docs, notes = rf.collect_calendars([Path('good')], [Path('bad-optional')], START, END, {'me@x'}, 'python3', runner=runner)
        self.assertEqual(len(docs), 1)
        self.assertIn('skipped: invalid_grant', notes[0])


class GmailTest(unittest.TestCase):
    def test_every_account_must_succeed_and_failure_names_the_account(self):
        calls = []

        def runner(home, account, *a):
            calls.append(account)
            if account == 'bad@x':
                raise RuntimeError('invalid_grant')
            return dataset(account, {})
        with self.assertRaisesRegex(SystemExit, r'bad@x could not be read: invalid_grant'):
            rf.collect_gmail([(Path('h1'), 'good@x'), (Path('h2'), 'bad@x')], START, END, {'me@x'}, 'python3', '/tmp/c', runner=runner)
        self.assertEqual(calls, ['good@x', 'bad@x'])
        out = rf.collect_gmail([(Path('h1'), 'good@x')], START, END, {'me@x'}, 'python3', '/tmp/c', runner=runner)
        self.assertEqual([d['host'] for d in out], ['good@x'])


class PublishTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name)
        (self.data / 'Review').mkdir(mode=0o700)
        (self.data / 'Pilot').mkdir()
        self.people = {f'beeper:{i}': ([f'Person Number{i}'], []) for i in range(10)}
        self.people['beeper:rod'] = (['Roderick Fennimore'], [])
        self.argv = ['--data', str(self.data), '--own', 'me@example.com', '--calendar', 'cal-home', '--calendar-python', 'python3']
        patches = [mock.patch.object(rf.extractor, 'extract', side_effect=lambda *a: dataset('host-a', self.people)),
                   mock.patch.object(rf, 'run_calendar', side_effect=lambda *a, **k: calendar(meeting('m1', 'cal@example.com', 'Calendar Person')))]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def tearDown(self):
        self.tmp.cleanup()

    def run_main(self, *extra):
        rf.main(self.argv + list(extra))

    def graph(self):
        return closing(g.connect(self.data / 'graph.db'))

    def review(self):
        return json.loads((self.data / 'Review/relationship-review.json').read_text())

    def test_first_run_publishes_contacts_review_and_stable_ids(self):
        self.run_main()
        with self.graph() as db:
            ranked = dict(db.execute("SELECT id,name FROM contact WHERE source='ranked' AND id NOT LIKE '%:%'"))
            self.assertEqual(len(ranked), 11)
            self.assertEqual(db.execute("SELECT count(*) FROM contact WHERE source='calendar-ranked'").fetchone(), (1,))
            self.assertGreater(db.execute('SELECT count(*) FROM review_identity').fetchone()[0], 11)
        doc = self.review()
        self.assertEqual({p['id'] for p in doc['people']}, set(ranked) | {p['id'] for p in doc['people'] if p['name'] == 'Calendar Person'})
        self.assertEqual(sorted(p['name'] for p in doc['people'] if p['name'].startswith('Calendar')), ['Calendar Person'])
        before = {p['name']: p['id'] for p in doc['people']}
        self.run_main()
        self.assertEqual({p['name']: p['id'] for p in self.review()['people']}, before)

    def test_corrections_decisions_and_sign_ins_survive_a_rebuild(self):
        self.run_main()
        old = {p['name']: p['id'] for p in self.review()['people']}
        doc = self.review()
        doc['reported_sign_ins'] = ['bluesky']
        (self.data / 'Review/relationship-review.json').write_text(json.dumps(doc))
        (self.data / 'Pilot/watch-decisions.json').write_text(json.dumps({old['Roderick Fennimore']: 'watch'}))
        with self.graph() as db, db:
            db.execute("INSERT INTO contact_correction (from_norm, name) VALUES ('roderick fennimore','Roderick Fenimore')")
            db.execute("INSERT INTO identity_override VALUES ('linkedin','rod','roderick fennimore','confirm','Roderick Fenimore')")
        self.run_main()
        doc = self.review()
        self.assertEqual(doc['reported_sign_ins'], ['bluesky'])
        rod = [p for p in doc['people'] if p['name'].startswith('Roderick')]
        self.assertEqual([(p['name'], p['id']) for p in rod], [('Roderick Fenimore', old['Roderick Fennimore'])])
        with self.graph() as db:
            self.assertEqual(db.execute('SELECT contact_norm FROM identity_override').fetchall(), [('roderick fenimore',)])
            self.assertEqual(db.execute("SELECT count(*) FROM contact WHERE norm='roderick fennimore'").fetchone(), (0,))

    def test_google_mail_replaces_godwit_and_adds_people_who_only_mail_can_see(self):
        seen = {}

        def fake_extract(start, end, beeper, godwit, exclusions, email_exclusions):
            seen['godwit'] = godwit
            return dataset('host-a', self.people)
        mail = dataset('gmail:me@example.com', {'email:zed@example.com': (['Zed Mailonly'], ['email:zed@example.com'])})
        with mock.patch.object(rf.extractor, 'extract', side_effect=fake_extract), \
                mock.patch.object(rf, 'run_gmail', return_value=mail):
            self.run_main('--no-godwit', '--gmail', 'gmail-home', 'me@example.com')
        self.assertIsNone(seen['godwit'])
        names = {p['name'] for p in self.review()['people']}
        self.assertIn('Zed Mailonly', names)
        self.assertIn('gmail:me@example.com', self.review()['summary'][1])

    def test_excluded_gmail_account_stays_an_own_address(self):
        with mock.patch.object(rf, 'run_gmail') as run_gmail:
            self.run_main('--no-godwit', '--own', 'subs@example.com', '--gmail', 'gmail-home',
                          'SUBS@example.com', '--exclude-email', 'subs@example.com')
        run_gmail.assert_not_called()
        parsed = rf.parse(self.argv + ['--own', 'subs@example.com', '--exclude-email', 'subs@example.com'])
        self.assertIn('subs@example.com', parsed.own)

    def test_backup_is_taken_before_publishing(self):
        self.run_main()
        self.run_main()
        backups = list((self.data / 'Pilot/audit-backups').iterdir())
        self.assertTrue(backups)
        self.assertTrue((backups[-1] / 'graph.db').exists())

    def test_implausibly_small_rebuild_changes_nothing(self):
        self.run_main()
        before = (self.data / 'Review/relationship-review.json').read_text()
        self.people = {k: v for k, v in list(self.people.items())[:3]}
        with self.assertRaisesRegex(SystemExit, 'shrank'):
            self.run_main()
        self.assertEqual((self.data / 'Review/relationship-review.json').read_text(), before)
        with self.graph() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM contact WHERE source='ranked' AND id NOT LIKE '%:%'").fetchone(), (11,))

    def test_dry_run_writes_nothing(self):
        self.run_main('--dry-run')
        self.assertFalse((self.data / 'Review/relationship-review.json').exists())
        with self.graph() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM contact').fetchone(), (0,))

    def test_refresh_lock_blocks_publishing(self):
        import refresh
        self.assertTrue(refresh.take_lock(self.data / 'Pilot/refresh.lock'))
        with self.assertRaisesRegex(SystemExit, 'refresh is running'):
            self.run_main()
        self.assertFalse((self.data / 'Review/relationship-review.json').exists())

    def test_window_is_weeks(self):
        self.assertEqual(rf.window(260, now=1_000_000_000), (1_000_000_000 - 260 * 7 * DAY, 1_000_000_000))

    def test_parse_rejects_years_and_defaults_to_260_weeks(self):
        self.assertEqual(rf.parse(['--data', 'x', '--own', 'a@b', '--calendar', 'c']).window_weeks, 260)
        with mock.patch('sys.stderr'), self.assertRaises(SystemExit):
            rf.parse(['--data', 'x', '--own', 'a@b', '--calendar', 'c', '--years', '5'])

    def test_people_carry_first_contact(self):
        ds = dataset('a', {'beeper:1': (['Ada Example'], [])})
        ds['events'] = [['a1', 'beeper:1', END - 100 * DAY, 1, 'iMessage'], ['a2', 'beeper:1', END - 90 * DAY, 0, 'iMessage'],
                        ['a3', 'beeper:1', END - 10 * DAY, 1, 'iMessage']]
        cal = calendar(dict(meeting('m1', 'bob@x.org', 'Bob Calendar', group=True), at=END - 50 * DAY),
                       dict(meeting('m2', 'bob@x.org', 'Bob Calendar'), at=END - 40 * DAY),
                       dict(meeting('m3', 'cy@x.org', 'Cy Calendar', group=True), at=END - 20 * DAY),
                       dict(meeting('m4', 'cy@x.org', 'Cy Calendar', group=True), at=END - 30 * DAY))
        direct, cals, _, _ = rr.rank([ds], [cal], START, END)
        people = review.build_people(direct, cals, END)
        day = lambda n: time.strftime('%Y-%m-%d', time.gmtime(END - n * DAY))
        ada = people[direct[0]['id']]
        self.assertEqual((ada['first_contact'], ada['last_contact']), (day(100), day(10)))
        by = {p['name']: p for p in people.values()}
        self.assertEqual(by['Bob Calendar']['first_contact_source'], 'Calendar')
        self.assertEqual(by['Bob Calendar']['first_contact'], day(40))  # first small meeting
        self.assertEqual(by['Cy Calendar']['first_contact'], day(30))  # no small meeting: first meeting

    def test_first_contact_channel_and_email_display_name(self):
        ds = dataset('a', {'beeper:1': (['Handle Name'], ['email:ada@x.org']),
                           'email:ada@x.org': (['Ada Example'], [])})
        ds['events'] = [['a1', 'beeper:1', END - 100 * DAY, 1, 'iMessage'],
                        ['a2', 'email:ada@x.org', END - 80 * DAY, 0, 'Email']]
        direct, cals, _, _ = rr.rank([ds], [], START, END)
        person = review.build_people(direct, cals, END)[direct[0]['id']]
        self.assertEqual(person['first_contact_source'], 'iMessage')
        self.assertEqual(person['email_name'], 'Ada Example')

    def test_first_email_reports_own_mailboxes_from_duplicate_copies(self):
        key = 'email:ada@x.org'
        legacy = dataset('old', {key: (['Ada Example'], [])})
        legacy['events'] = [['first', key, END - 90 * DAY, 0, 'Email']]
        gmail = dataset('gmail', {key: (['Ada Example'], [])})
        gmail['coverage'] = {'account': 'work@example.org'}
        gmail['events'] = legacy['events']
        local = dataset('local', {key: (['Ada Example'], [])})
        local['events'] = [['first', key, END - 90 * DAY, 0, 'Email', 'alias@example.org'],
                           ['reply', key, END - 80 * DAY, 1, 'Email', 'other@example.org']]
        direct, cals, _, _ = rr.rank([legacy, gmail, local], [], START, END)
        person = review.build_people(direct, cals, END)[direct[0]['id']]
        self.assertEqual(person['first_contact_mailboxes'], ['alias@example.org', 'work@example.org'])

    def test_first_contact_is_the_earlier_of_direct_and_calendar(self):
        direct = lambda first: [{'id': 'p1', 'n': 'Pat Both', 'bilateral_months': 3, 'first': first, 'last': '2026-12-01', 'social': [], 'recent': 1}]
        cal = [{'id': 'p1', 'name': 'Pat Both', 'meetings': 4, 'small_series': 0, 'last_meeting': '2026-11-01', 'first_meeting': '2025-03-05'}]
        self.assertEqual(review.build_people(direct('2026-02-01'), cal, END)['p1']['first_contact'], '2025-03-05')
        self.assertEqual(review.build_people(direct('2024-02-01'), cal, END)['p1']['first_contact'], '2024-02-01')

    def test_your_own_name_is_never_listed(self):
        row = lambda i, name: {'id': i, 'n': name, 'bilateral_months': 3, 'first': '2026-01-01', 'last': '2026-12-01', 'social': [], 'recent': 1}
        cal = [{'id': 'c1', 'name': 'Sam Owner', 'meetings': 4, 'small_series': 0, 'last_meeting': '2026-11-01', 'first_meeting': '2025-03-05'}]
        direct = [row('p1', 'Pat Both'), row('p2', ' sam owner ')]
        self.assertEqual(len(review.build_people(direct, cal, END)), 3)
        self.assertEqual([p['name'] for p in review.build_people(direct, cal, END, ['Sam Owner']).values()], ['Pat Both'])

    def test_audit_options_come_from_settings_and_flags_win(self):
        import settings
        from datetime import datetime, timezone
        with tempfile.TemporaryDirectory() as d:
            home = Path(d) / 'home'
            home.mkdir()
            settings.save(Path(d), {'own_addresses': ['sam@example.org'], 'self_names': ['Sam Owner'], 'contact_window_weeks': 52, 'godwit': False,
                                    'gmail_identities': [{'address': 'sam@example.org', 'home': str(home)}], 'calendar_required': [str(home)],
                                    'remote_hosts': ['mac-two.local']}, datetime(2026, 12, 17, tzinfo=timezone.utc))
            a = rf.parse(['--data', d])
            self.assertEqual((a.own, a.self_name, a.window_weeks, a.no_godwit, a.gmail, a.calendar, a.remote),
                             (['sam@example.org'], ['Sam Owner'], 52, True, [[str(home), 'sam@example.org']], [home], ['mac-two.local']))
            self.assertEqual(a.calendar_python, sys.executable)
            self.assertEqual(rf.parse(['--data', d, '--window-weeks', '10', '--own', 'x@example.org']).own, ['x@example.org'])

    def test_audit_without_own_addresses_anywhere_is_refused(self):
        with tempfile.TemporaryDirectory() as d, self.assertRaises(SystemExit), redirect_stderr(io.StringIO()):
            rf.parse(['--data', d, '--calendar', 'c'])

    def test_self_name_reaches_the_review(self):
        self.assertEqual(rf.parse(['--data', 'x', '--own', 'a@b', '--calendar', 'c', '--self-name', 'Sam Owner']).self_name, ['Sam Owner'])

if __name__ == '__main__':
    unittest.main()
