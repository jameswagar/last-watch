import os
import sqlite3
import stat
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import relationship_extract as x


class OpenReadOnly(unittest.TestCase):
    def wal_db(self, tmp, pending):
        path = Path(tmp) / 'app.db'
        conn = sqlite3.connect(path)
        conn.execute('PRAGMA journal_mode=wal')
        conn.execute('CREATE TABLE t (a)')
        conn.execute('INSERT INTO t VALUES (1)')
        conn.commit()
        if not pending:
            conn.close()
        else:
            self.addCleanup(conn.close)
        return path

    def test_reads_a_wal_database_whose_app_is_not_running_and_directory_is_read_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self.wal_db(tmp, pending=False)
            os.chmod(tmp, stat.S_IRUSR | stat.S_IXUSR)
            try:
                self.assertEqual(x.db(str(path)).execute('SELECT a FROM t').fetchall(), [(1,)])
            finally:
                os.chmod(tmp, stat.S_IRWXU)

    def test_excluded_accounts_leave_no_events_or_peer_aliases(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'beeper.db'
            with sqlite3.connect(path) as db:
                db.executescript("""
                    CREATE TABLE accounts (accountID, platformName);
                    CREATE TABLE threads (threadID, accountID, thread);
                    CREATE TABLE participants (room_id, id, full_name, nickname, is_self, is_network_bot, has_exited);
                    CREATE TABLE participant_identifiers (account_id, participant_id, identifier_type, identifier);
                    CREATE TABLE mx_room_messages (roomID, eventID, senderContactID, timestamp, isSentByMe, echo_state, isDeleted, type);
                """)
                for room, account, name in [('d', 'discordgo.123', 'Discord Person'),
                                            ('x', 'sh-gvoice-29', 'Excluded Voice'),
                                            ('y', 'sh-gvoice-58', 'Included Voice')]:
                    db.execute('INSERT INTO threads VALUES (?, ?, ?)', (room, account, '{"type":"single"}'))
                    db.execute('INSERT INTO participants VALUES (?, ?, ?, NULL, 0, 0, 0)', (room, room, name))
                    db.execute('INSERT INTO participant_identifiers VALUES (?, ?, ?, ?)',
                               (account, room, 'email', f'{room}@example.org'))
                    db.execute('INSERT INTO mx_room_messages VALUES (?, ?, ?, 1000, 0, NULL, 0, ?)',
                               (room, room, room, 'TEXT'))
            data = x.extract(0, 2000, str(path), None, ['service:Discord', 'account:sh-gvoice-29'])
            self.assertEqual(list(data['peers']), ['beeper:y'])
            self.assertEqual(data['events'][0][4], 'Google Voice')
            self.assertEqual([row['key'] for row in data['coverage']['beeper']], ['sh-gvoice-58'])

    def test_missing_store_fails_loudly(self):
        with self.assertRaisesRegex(SystemExit, 'Missing data store'):
            x.db('/nonexistent/app.db')


if __name__ == '__main__':
    unittest.main()
