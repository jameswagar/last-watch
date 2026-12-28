import argparse, io, json, stat, tempfile, unittest
from contextlib import redirect_stderr
from datetime import datetime, timedelta, timezone
from pathlib import Path

import test_zeitgeist  # noqa: F401  exposes scripts on the import path
import settings as s

NOW = datetime(2026, 12, 17, 12, tzinfo=timezone.utc)
VALID = {'self_names': ['Sam Owner'], 'own_addresses': ['sam@example.org'], 'email_to': 'sam@example.org',
         'dashboard_url': 'https://dash.example/', 'send_email': True}


class Validate(unittest.TestCase):
    def test_no_file_means_defaults(self):
        with tempfile.TemporaryDirectory() as d:
            got = s.load(Path(d))
        self.assertEqual((got['contact_window_weeks'], got['post_window_days'], got['dismiss_days'], got['discover_pause_seconds']), (260, 120, 30, 20))
        self.assertEqual(got['self_names'], [])
        self.assertEqual(s.version(Path(d)), 'none')

    def test_ranges_hold_at_their_edges(self):
        for key, lo, hi in (('contact_window_weeks', 4, 1040), ('new_contact_days', 1, 365), ('post_window_days', 7, 730),
                            ('dismiss_days', 1, 365), ('not_now_days', 1, 365), ('per_network', 1, 20), ('discover_cap', 1, 200),
                            ('discover_recheck_days', 7, 365), ('discover_pause_seconds', 10, 120)):
            self.assertEqual(s.validate({key: lo})[key], lo)
            self.assertEqual(s.validate({key: hi})[key], hi)
            for bad in (lo - 1, hi + 1):
                with self.assertRaises(s.SettingsError, msg=(key, bad)) as e:
                    s.validate({key: bad})
                self.assertIn(key, e.exception.errors)

    def test_unknown_key_and_wrong_types_are_named(self):
        for raw, key in (({'window': 3}, 'window'), ({'dismiss_days': '30'}, 'dismiss_days'), ({'dismiss_days': True}, 'dismiss_days'),
                         ({'send_email': 'yes'}, 'send_email'), ({'self_names': 'Sam'}, 'self_names'),
                         ({'email_to': 'not-an-address'}, 'email_to'), ({'dashboard_url': 'http://dash.example/'}, 'dashboard_url'),
                         ({'display_timezone': 'Mars/Base'}, 'display_timezone'), ({'own_addresses': ['ok@example.org', 'bad']}, 'own_addresses'),
                         ({'youtube_channels': [{'channel': 'myhandle', 'name': 'Ann'}]}, 'youtube_channels'),
                         ({'youtube_channels': [{'channel': '@ann', 'name': ''}]}, 'youtube_channels'),
                         ({'gmail_identities': [{'address': 'a@example.org', 'home': '/no/such/folder'}]}, 'gmail_identities'),
                         ({'beeper_index': '/no/such/file.db'}, 'beeper_index'), ({'remote_hosts': ['bad host']}, 'remote_hosts'),
                         ({'self_names': ['<b>' * 100]}, 'self_names')):
            with self.assertRaises(s.SettingsError, msg=raw) as e:
                s.validate(raw)
            self.assertIn(key, e.exception.errors, raw)

    def test_sending_needs_a_recipient_and_a_dashboard_link(self):
        with self.assertRaises(s.SettingsError) as e:
            s.validate({'send_email': True})
        self.assertEqual(set(e.exception.errors), {'email_to', 'dashboard_url'})
        self.assertTrue(s.validate(VALID)['send_email'])

    def test_good_values_of_every_kind(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / 'index.db'
            f.write_text('')
            got = s.validate({**VALID, 'youtube_channels': [{'channel': '@Ann.Example', 'name': 'Ann Example'}, {'channel': 'UC' + 'a' * 22, 'name': 'Bo'}],
                              'gmail_identities': [{'address': 'sam@example.org', 'home': d}], 'calendar_required': [d], 'beeper_index': str(f),
                              'calendar_python': '/bin/sh', 'remote_hosts': ['mac-two.local'], 'display_timezone': 'Europe/Amsterdam'})
        self.assertEqual(got['youtube_channels'][0], {'channel': '@Ann.Example', 'name': 'Ann Example'})


class Store(unittest.TestCase):
    def test_save_is_private_keeps_history_and_undo_restores(self):
        with tempfile.TemporaryDirectory() as d:
            data = Path(d)
            first = s.save(data, VALID, NOW)
            self.assertEqual(first['self_names'], [[], ['Sam Owner']])
            path = data / 'Settings/settings.json'
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(path.parent.stat().st_mode), 0o700)
            self.assertEqual(json.loads(path.read_text())['schema_version'], 1)
            v1 = s.version(data)
            changed = s.save(data, {**s.load(data), 'dismiss_days': 14}, NOW + timedelta(minutes=1))
            self.assertEqual(changed, {'dismiss_days': [30, 14]})
            self.assertNotEqual(s.version(data), v1)
            self.assertEqual([h['changed'] for h in s.history(data)], [{'dismiss_days': [30, 14]}, first])
            s.undo(data, NOW + timedelta(minutes=2))
            self.assertEqual(s.load(data)['dismiss_days'], 30)
            self.assertEqual(s.history(data)[0]['changed'], {'dismiss_days': [14, 30]})

    def test_saving_nothing_new_writes_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            s.save(Path(d), VALID, NOW)
            self.assertEqual(s.save(Path(d), s.load(Path(d)), NOW + timedelta(seconds=1)), {})
            self.assertEqual(len(s.history(Path(d))), 1)

    def test_history_keeps_the_newest_fifty(self):
        with tempfile.TemporaryDirectory() as d:
            for i in range(55):
                s.save(Path(d), {**VALID, 'dismiss_days': 1 + i}, NOW + timedelta(seconds=i))
            hist = s.history(Path(d))
            self.assertEqual(len(hist), 50)
            self.assertEqual(hist[0]['changed'], {'dismiss_days': [54, 55]})

    def test_undo_with_no_history_is_refused(self):
        with tempfile.TemporaryDirectory() as d, self.assertRaises(ValueError):
            s.undo(Path(d), NOW)

    def test_an_invalid_file_is_refused_not_defaulted(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / 'Settings').mkdir()
            (Path(d) / 'Settings/settings.json').write_text(json.dumps({'schema_version': 1, 'values': {'dismiss_days': 0}}))
            with self.assertRaises(s.SettingsError) as e:
                s.load(Path(d))
            self.assertIn('dismiss_days', str(e.exception))
            (Path(d) / 'Settings/settings.json').write_text('{not json')
            with self.assertRaises(s.SettingsError):
                s.load(Path(d))


class Bind(unittest.TestCase):
    def parser(self):
        ap = argparse.ArgumentParser()
        ap.add_argument('--data', type=Path)
        ap.add_argument('--dismiss-days', type=int)
        ap.add_argument('--self-name', action='append')
        ap.add_argument('--youtube', action='store_true')
        ap.add_argument('--youtube-channel', action='append')
        mapping = {'dismiss_days': 'dismiss_days', 'self_name': 'self_names', 'youtube': 'youtube',
                   'youtube_channel': ('youtube_channels', lambda v: [f"{c['channel']}={c['name']}" for c in v])}
        s.bind(ap, mapping)
        return ap, mapping

    def test_unset_options_take_the_file_and_flags_win(self):
        with tempfile.TemporaryDirectory() as d:
            s.save(Path(d), {**VALID, 'dismiss_days': 14, 'youtube': True, 'youtube_channels': [{'channel': '@ann', 'name': 'Ann'}]}, NOW)
            ap, mapping = self.parser()
            a = s.resolve(ap, ap.parse_args(['--data', d]), Path(d), mapping)
            self.assertEqual((a.dismiss_days, a.self_name, a.youtube, a.youtube_channel), (14, ['Sam Owner'], True, ['@ann=Ann']))
            a = s.resolve(ap, ap.parse_args(['--data', d, '--dismiss-days', '3', '--self-name', 'Other']), Path(d), mapping)
            self.assertEqual((a.dismiss_days, a.self_name), (3, ['Other']))

    def test_an_invalid_file_stops_the_command_naming_the_key(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / 'Settings').mkdir()
            (Path(d) / 'Settings/settings.json').write_text(json.dumps({'schema_version': 1, 'values': {'dismiss_days': 999}}))
            ap, mapping = self.parser()
            err = io.StringIO()
            with self.assertRaises(SystemExit), redirect_stderr(err):
                s.resolve(ap, ap.parse_args(['--data', d]), Path(d), mapping)
            self.assertIn('dismiss_days', err.getvalue())


if __name__ == '__main__':
    unittest.main()


class FormText(unittest.TestCase):
    def test_round_trip_of_every_kind(self):
        with tempfile.TemporaryDirectory() as d:
            values = s.validate({**VALID, 'youtube_channels': [{'channel': '@ann', 'name': 'Ann Example'}],
                                 'gmail_identities': [{'address': 'sam@example.org', 'home': d}], 'remote_hosts': ['mac-two.local']})
            for f in s.FIELDS.values():
                self.assertEqual(s.from_text(f, s.to_text(f, values[f.key])), values[f.key], f.key)

    def test_form_text_mistakes_are_explained(self):
        for key, text, why in (('dismiss_days', 'thirty', 'whole number'), ('send_email', 'maybe', 'on or off'),
                               ('youtube_channels', '@ann Ann', '" = "')):
            with self.assertRaises(ValueError) as e:
                s.from_text(s.FIELDS[key], text)
            self.assertIn(why, str(e.exception))
        self.assertEqual(s.from_text(s.FIELDS['self_names'], ' Sam Owner \r\n\r\n Sam O. \n'), ['Sam Owner', 'Sam O.'])


class Command(unittest.TestCase):
    def run_cli(self, *argv):
        out = io.StringIO()
        from contextlib import redirect_stdout
        with redirect_stdout(out):
            code = s.main(list(argv))
        return code, out.getvalue()

    def test_prints_values_and_checks(self):
        with tempfile.TemporaryDirectory() as d:
            code, out = self.run_cli('--data', d)
            self.assertEqual(code, 0)
            self.assertIn('defaults (no settings file yet)', out)
            self.assertIn('People · Contact window: 260', out)
            s.save(Path(d), VALID, NOW)
            code, out = self.run_cli('--data', d, '--check')
            self.assertEqual((code, out.startswith('Settings OK:')), (0, True))
            (Path(d) / 'Settings/settings.json').write_text(json.dumps({'schema_version': 1, 'values': {'dismiss_days': 0}}))
            code, out = self.run_cli('--data', d, '--check')
            self.assertEqual(code, 1)
            self.assertIn('Dismissed posts kept (dismiss_days): must be between 1 and 365', out)
