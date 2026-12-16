import sqlite3, sys, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import profiles  # noqa: E402

PAGE = """Avery Example
312 friends
Lives in Springfield, Oregon
From Eugene, Oregon
Married to
Rowan Ibbet
Family
Laurel Example
Female
Work
Example Health
"""


class Profiles(unittest.TestCase):
    def test_parse_spouse_family_and_places(self):
        p = profiles.parse_profile(PAGE)
        self.assertEqual(p['relations'], [('spouse', 'Rowan Ibbet'), ('family', 'Laurel Example')])
        self.assertEqual((p['location'], p['hometown']), ('Springfield, Oregon', 'Eugene, Oregon'))

    def test_no_relations_and_unrelated_text(self):
        self.assertEqual(profiles.parse_profile('Casey Doe\nLives in Seattle\nWork\nBrighton Example')['relations'], [])
        self.assertEqual(profiles.parse_profile('')['relations'], [])

    def test_store_is_idempotent_and_lookup_is_exact(self):
        db = sqlite3.connect(':memory:')
        for _ in range(2): profiles.store(db, 'avery', profiles.parse_profile(PAGE), 'facebook-about')
        self.assertEqual(profiles.relatives_of(db, 'avery'), [('family', 'Laurel Example'), ('spouse', 'Rowan Ibbet')])
        self.assertEqual(profiles.related_to_watched(db, 'rowan ibbet', {'avery'}), ['avery'])
        self.assertEqual(profiles.related_to_watched(db, 'Rowan', {'avery'}), [])
        self.assertEqual(profiles.related_to_watched(db, 'Rowan Ibbet', {'someone'}), [])


if __name__ == '__main__':
    unittest.main()
