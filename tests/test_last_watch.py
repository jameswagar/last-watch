import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from urllib.parse import parse_qs, urlsplit
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class Pipeline(unittest.TestCase):
    def test_dashboard_surfaces_verified_third_party_mentions_not_name_guesses(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = dict(id='social', network='bluesky', kind='social_json', file='social.json',
                          mention_sources={'did:plc:publisher': 'Local News', 'did:plc:peer': 'Peer'})
            (root/'config.json').write_text(json.dumps(dict(interactions=[], social=[source], people=[
                dict(id='maya', name='Maya Example', pin=True, social={'social':'did:plc:maya'})])))
            def post(id, actor, text, mentions):
                return dict(id=id, actor=f'did:plc:{actor}', text=text, mentions=mentions,
                            at='2026-12-12T00:00:00Z', url=f'https://example.org/{id}')
            (root/'social.json').write_text(json.dumps([
                post('award','publisher','Congratulations on winning the award!', ['did:plc:maya']),
                post('casual','peer','See you later!', ['did:plc:maya']),
                post('name-only','publisher','Maya Example won an award.', []),
                post('unapproved','outsider','Maya won an award!', ['did:plc:maya']),
                post('self','maya','I won an award!', ['did:plc:maya']),
            ]))
            subprocess.run([sys.executable, str(ROOT/'scripts/last_watch.py'), 'run', '--config', str(root/'config.json'),
                            '--state', str(root/'state'), '--as-of','2026-12-13T00:00:00Z'], check=True)
            html = (root/'state/index.html').read_text()
            self.assertIn('Mentioned by Local News', html)
            self.assertIn('https://example.org/award', html)
            for id in ('casual','name-only','unapproved','self'):
                self.assertNotIn(f'https://example.org/{id}', html)

    def test_related_accounts_require_followed_endpoint_and_direct_evidence(self):
        sys.path.insert(0, str(ROOT / 'scripts'))
        try:
            from build_private_review import apply_social_graph
        finally:
            sys.path.pop(0)
        people = {'p': {'social': []}, 'q': {'social': []}}
        accounts = [dict(platform='Bluesky', id=id, handle=handle) for id, handle in
                    [('p1','@p'), ('f','@friend'), ('u','@unfollowed'), ('x','@other')]]
        def event(actor, target, kind, platform='Bluesky'):
            return dict(platform=platform, actor=actor, target=target, kind=kind)
        apply_social_graph(people, dict(accounts=accounts,
            matches=[dict(person='p', platform='Bluesky', account='p1')],
            following=[dict(platform='Bluesky', account='f'), dict(platform='Instagram', account='u')],
            interactions=[event('f','p1','tagged'),event('p1','f','replied'),event('f','p1','replied'),
                          event('u','p1','tagged'),event('f','x','tagged'),event('p1','f','tagged'),
                          event('f','p1','liked'),event('f','p1','tagged','Instagram')]))
        self.assertEqual(people, {'p': {'social': ['Bluesky'], 'related': [
            {'platform':'Bluesky', 'account':'@friend', 'signals':['tagged','replied']}]}, 'q': {'social': []}})

    def test_api_traverses_opaque_cursor_and_collects_only_the_direct_peer(self):
        peer = '@peer:example.org'
        chat = '!room:example.org'
        requests = []

        class Beeper(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                u = urlsplit(self.path)
                q = parse_qs(u.query)
                requests.append((u.path, q, self.headers.get('Authorization')))
                if u.path == '/v1/chats':
                    data = {'items': [{'id': chat, 'type': 'single', 'title': 'Peer', 'network': 'Signal',
                                       'lastActivity': '2026-12-12T00:00:00Z',
                                       'participants': {'hasMore': False, 'items': [
                                           {'id': '@me:x', 'isSelf': True}, {'id': peer, 'isSelf': False}]}}],
                            'hasMore': False}
                else:
                    older = bool(q)
                    data = {'items': [{'id': 'in' if older else 'out', 'isSender': not older, 'senderID': peer,
                                       'timestamp': '2026-12-09T00:00:00Z', 'text': 'NOT_TO_PERSIST'}],
                            'hasMore': not older, 'oldestCursor': 'opaque+/='}
                    data['items'].append({'id': 'state', 'isSender': False, 'senderID': '@stranger:x',
                                          'timestamp': '2026-12-09T00:00:00Z'})
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps(data).encode())

        with ThreadingHTTPServer(('127.0.0.1', 0), Beeper) as http, tempfile.TemporaryDirectory() as tmp:
            thread = Thread(target=http.serve_forever, daemon=True)
            thread.start()
            p = Path(tmp)
            conf = {'people': [], 'social': [], 'interactions': [
                {'id': 'beeper', 'kind': 'beeper_api', 'origin': f'http://127.0.0.1:{http.server_port}', 'token_env': 'LW_TEST_TOKEN'}]}
            (p/'config.json').write_text(json.dumps(conf))
            try:
                cmd = [sys.executable, str(ROOT/'scripts'/'last_watch.py'), 'run', '--config', str(p/'config.json'),
                       '--state', str(p/'state'), '--as-of', '2026-12-13T00:00:00Z']
                out = subprocess.run(cmd, capture_output=True, text=True, env={**os.environ, 'LW_TEST_TOKEN': 'fixture-token'})
                self.assertEqual(out.returncode, 0, out.stderr)
            finally:
                http.shutdown()
                thread.join()
            self.assertEqual(requests[-1], ('/v1/chats/%21room%3Aexample.org/messages', {'direction': ['before'], 'cursor': ['opaque+/=']}, 'Bearer fixture-token'))
            with sqlite3.connect(p/'state'/'last-watch.sqlite3') as db:
                rows = db.execute('SELECT person, outbound FROM interactions ORDER BY outbound').fetchall()
                self.assertEqual(rows, [('beeper:Signal:'+peer, 0), ('beeper:Signal:'+peer, 1)])
                self.assertNotIn('NOT_TO_PERSIST', '\n'.join(db.iterdump()))

    @unittest.skipUnless(os.name == 'posix', 'fixture CLI uses a POSIX launcher')
    def test_cli_invokes_read_only_raw_api_with_explicit_target(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            cli = p/'beeper'
            cli.write_text('#!/usr/bin/env python3\nimport json,sys\n'
                           'assert sys.argv[1:] == ["api", "get", "/v1/chats", "--json", "--read-only", "--target", "fixture"]\n'
                           'print(json.dumps({"items": [], "hasMore": False}))\n')
            cli.chmod(0o700)
            conf = {'people': [], 'social': [], 'interactions': [
                {'id': 'beeper', 'kind': 'beeper_cli', 'binary': str(cli), 'target': 'fixture'}]}
            (p/'config.json').write_text(json.dumps(conf))
            cmd = [sys.executable, str(ROOT/'scripts'/'last_watch.py'), 'run', '--config', str(p/'config.json'),
                   '--state', str(p/'state'), '--as-of', '2026-12-13T00:00:00Z']
            out = subprocess.run(cmd, capture_output=True, text=True)
            self.assertEqual(out.returncode, 0, out.stderr)
            with sqlite3.connect(p/'state'/'last-watch.sqlite3') as db:
                self.assertEqual(db.execute('SELECT error FROM status WHERE source = ?', ('beeper',)).fetchone(), (None,))

    def test_mbox_counts_only_personal_direct_headers(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            emails = [
                ('<out@example.org>', 'me@example.org', 'Peer <peer@example.org>', ''),
                ('<in@example.org>', 'Peer <peer@example.org>', 'me@example.org', ''),
                ('<list@example.org>', 'Peer <peer@example.org>', 'me@example.org', 'List-Id: <list.example.org>\n'),
                ('<group@example.org>', 'me@example.org', 'peer@example.org, other@example.org', ''),
            ]
            (p/'mail.mbox').write_text(''.join(
                f'From sender Sun Dec 6 00:00:00 2026\nFrom: {sender}\nTo: {to}\nDate: Sun, 6 Dec 2026 00:00:00 +0000\nMessage-ID: {msgid}\n{extra}\nPRIVATE_EMAIL_BODY\n\n'
                for msgid, sender, to, extra in emails))
            conf = {'people': [], 'social': [], 'interactions': [
                {'id': 'mail', 'kind': 'mbox', 'file': 'mail.mbox', 'self_addresses': ['me@example.org']}]}
            (p/'config.json').write_text(json.dumps(conf))
            out = subprocess.run([sys.executable, str(ROOT/'scripts'/'last_watch.py'), 'run',
                                  '--config', str(p/'config.json'), '--state', str(p/'state'),
                                  '--as-of', '2026-12-13T00:00:00Z'], capture_output=True, text=True)
            self.assertEqual(out.returncode, 0, out.stderr)
            with sqlite3.connect(p/'state'/'last-watch.sqlite3') as db:
                self.assertEqual(db.execute('SELECT person, outbound FROM interactions ORDER BY outbound').fetchall(),
                                 [('email:peer@example.org', 0), ('email:peer@example.org', 1)])
                self.assertNotIn('PRIVATE_EMAIL_BODY', '\n'.join(db.iterdump()))

    def test_review_feed_is_idempotent_private_and_network_safe(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            (p/'messages.json').write_text(json.dumps([
                {'id': str(i), 'person': 'beeper:Signal:alice', 'name': 'Same Name',
                 'at': f'2026-12-{i+1:02d}T10:00:00Z', 'outbound': i != 5,
                 'text': 'PRIVATE_MESSAGE_BODY'} for i in range(1, 6)]))
            (p/'social.json').write_text(json.dumps([
                {'id': i, 'actor': actor, 'at': '2026-12-09T10:00:00Z', 'text': text,
                 'url': 'https://instagram.com/p/'+i, 'repost': repost}
                for i, actor, text, repost in [
                    ('a', 'alice', 'I started a new job. <script>alert(1)</script>', False),
                    ('b', 'alice', 'I adopted a dog!', True),
                    ('c', 'alice', 'Buy now! Use code WATCH', False),
                    ('d', 'alice', 'Happy Friday!', False),
                    ('e', 'unknown', 'I adopted a dog!', False),
                    ('f', 'bob', 'We welcomed our daughter this week.', False),
                    ('g', 'alice', 'I moved to the next slide.', False),
                    ('h', 'alice', 'I never started a new job.', False),
                ]]))
            (p/'config.json').write_text(json.dumps({
                'relationship_days': 90, 'backfill_days': 365, 'social_days': 30,
                'interactions': [{'id': 'demo', 'kind': 'interaction_json', 'file': 'messages.json'}],
                'social': [{'id': 'ig', 'kind': 'social_json', 'file': 'social.json', 'network': 'instagram'}],
                'people': [
                    {'id': 'alice', 'name': 'Same Name', 'aliases': ['beeper:Signal:alice'],
                     'social': {'ig': 'alice'}, 'routes': [{'network': 'instagram', 'chat_id': '!ig:x'},
                                                          {'network': 'signal', 'chat_id': '!dm:x'}]},
                    {'id': 'bob', 'name': 'Same Name', 'candidate': True,
                     'social': {'ig': 'bob'}, 'routes': [{'email': 'bob@example.com'}]},
                ]}))
            cmd = [sys.executable, str(ROOT/'scripts'/'last_watch.py'), 'run', '--config', str(p/'config.json'),
                   '--state', str(p/'state'), '--as-of', '2026-12-13T00:00:00Z']
            for _ in range(2):
                out = subprocess.run(cmd, capture_output=True, text=True)
                self.assertEqual(out.returncode, 0, out.stderr)
            dashboard = (p/'state'/'index.html').read_text()
            self.assertIn('started a new job', dashboard)
            self.assertIn('welcomed our daughter', dashboard)
            self.assertIn('Likely worth following', dashboard)
            self.assertEqual(dashboard.count('aria-label="Instagram"'), 2)
            self.assertEqual(dashboard.count('<svg class="network-icon"'), 2)
            self.assertNotIn('>Instagram</span>', dashboard)
            self.assertNotIn(' · ig · ', dashboard)
            self.assertIn('Signal', dashboard)
            self.assertNotIn('!ig:x', dashboard)
            self.assertNotIn('mail'+'to:bob@example.com', dashboard)  # candidate isn't vetted for outreach yet
            for bad in ['<script>', 'Buy now', 'Happy Friday', 'adopted a dog', 'PRIVATE_MESSAGE_BODY',
                        'the next slide', 'never started']:
                self.assertNotIn(bad, dashboard)
            with sqlite3.connect(p/'state'/'last-watch.sqlite3') as db:
                self.assertEqual(db.execute('SELECT COUNT(*) FROM interactions').fetchone()[0], 5)
                self.assertNotIn('PRIVATE_MESSAGE_BODY', '\n'.join(db.iterdump()))
            (p/'social.json').unlink()
            failed = subprocess.run(cmd, capture_output=True, text=True)
            self.assertEqual(failed.returncode, 2, failed.stderr)
            dashboard = (p/'state'/'index.html').read_text()
            self.assertIn('Stale', dashboard)
            self.assertIn('started a new job', dashboard)


if __name__ == '__main__':
    unittest.main()
