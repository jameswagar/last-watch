import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from test_zeitgeist import NOW, QUAKE

ROOT = Path(__file__).resolve().parents[1]


class DigestTrending(unittest.TestCase):
    def render(self, history, *flags):
        with tempfile.TemporaryDirectory() as tmp:
            items = Path(tmp) / 'items.json'
            items.write_text('[]')
            cmd = [sys.executable, str(ROOT / 'last-watch'), 'digest', '--items', str(items), '--as-of', NOW.isoformat()]
            if history is not None:
                posts = Path(tmp) / 'history.json'
                posts.write_text(json.dumps(history))
                cmd += ['--contact-post-history', str(posts)]
            result = subprocess.run(cmd + list(flags), text=True, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            return result.stdout

    def test_trend_appears_even_without_personal_updates(self):
        text = self.render(QUAKE)
        self.assertIn('Trending among people you know', text)
        self.assertIn('earthquake', text)
        self.assertIn('3 people', text)
        self.assertIn('https://x/a', text)
        self.assertEqual(json.loads(self.render(QUAKE, '--json'))['trending'][0]['people'], 3)

    def test_no_empty_section_or_json_key(self):
        for history in (None, QUAKE[:1], QUAKE[1:]):
            with self.subTest(history=history):
                self.assertEqual(self.render(history), 'Nothing important today.\n')
                self.assertNotIn('trending', json.loads(self.render(history, '--json')))
