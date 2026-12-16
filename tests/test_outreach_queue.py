import sqlite3, unittest

import test_zeitgeist  # exposes scripts
import outreach_queue as q


class Queue(unittest.TestCase):
    def test_only_single_unambiguous_contact_route(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.executescript('''CREATE TABLE threads(threadID,thread); CREATE TABLE participants(room_id,account_id,id,full_name,is_self,has_exited,is_pending,is_network_bot); CREATE TABLE participant_identifiers(account_id,participant_id,identifier,identifier_type);''')
        db.execute('INSERT INTO threads VALUES (?,?)', ('!test:beeper.local','{"type":"single","lastReadMessageSortKey":"4321"}'))
        db.execute('INSERT INTO participants VALUES (?,?,?,?,0,0,0,0)', ('!test:beeper.local','sh-imessage_a','ada','Ada Example'))
        self.assertEqual(q.resolve(db, {'ada example'})['ada example']['beeper'], 'beeper://open/!test:beeper.local/4321')
        db.execute("UPDATE participants SET full_name='Nickname', account_id='signal.example'")
        self.assertEqual(q.resolve(db, {'ada example'}, {'ada example': '!test:beeper.local'})['ada example']['beeper'], 'beeper://open/!test:beeper.local/4321')
        db.execute('INSERT INTO participants VALUES (?,?,?,?,0,0,0,0)', ('!test:beeper.local','sh-imessage_a','bob','Bob Example'))
        self.assertEqual(q.resolve(db, {'ada example'}), {})

    def test_person_contact_links_open_a_blank_draft(self):
        h = q.contact_links({'email':'ada@example.com'})
        self.assertIn('href="mailto:ada@example.com"',h)
        self.assertNotIn('body=',h)
        self.assertIn('>Open email</a>', h)
        fallback = q.contact_links(None)
        self.assertIn('href="beeper://focus">Open Beeper</a>', fallback)
        with_route = q.contact_links({'beeper': 'beeper://open/!example:beeper.local/1'})
        self.assertIn('href="beeper://focus">Open Beeper</a>', with_route)
        self.assertNotIn('beeper://open/', with_route)
        self.assertIn('href="mailto:">Open email</a>', fallback)

    def test_post_controls_only_contain_post_actions(self):
        h = q.post_controls()
        self.assertNotIn('href=', h)
        for action in ('Reached out','Snooze','Not relevant'):
            self.assertIn(action,h)
