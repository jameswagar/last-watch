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

    def test_missing_store_fails_loudly(self):
        with self.assertRaisesRegex(SystemExit, 'Missing data store'):
            x.db('/nonexistent/app.db')


if __name__ == '__main__':
    unittest.main()
