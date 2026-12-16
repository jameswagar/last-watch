import sys, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import doctor  # noqa: E402

GOOD = {'python': (3, 12, 1), 'node': 'v22.1.0\n', 'browser': '/x/chrome', 'beeper_port': True,
        'beeper_cli': None, 'debug_port': True, 'judge_key': True}


def statuses(**override):
    return {n: s for n, s, _ in doctor.run_checks({**GOOD, **override})}


class Doctor(unittest.TestCase):
    def test_all_good(self):
        self.assertEqual(set(statuses().values()), {'pass'})

    def test_required_pieces_fail_loudly(self):
        self.assertEqual(statuses(python=(3, 9, 0))['python'], 'fail')
        self.assertEqual(statuses(node=None)['node'], 'fail')
        self.assertEqual(statuses(node='v20.11.0')['node'], 'fail')
        self.assertEqual(statuses(node='garbage')['node'], 'fail')
        self.assertEqual(statuses(browser=None)['browser'], 'fail')
        self.assertEqual(statuses(beeper_port=False)['beeper'], 'fail')

    def test_beeper_cli_is_an_acceptable_fallback(self):
        self.assertEqual(statuses(beeper_port=False, beeper_cli='/usr/local/bin/beeper')['beeper'], 'warn')

    def test_optional_pieces_only_warn(self):
        s = statuses(debug_port=False, judge_key=False)
        self.assertEqual((s['debug-browser'], s['judge-key']), ('warn', 'warn'))

    def test_messages_never_contain_secrets(self):
        text = ' '.join(m for _, _, m in doctor.run_checks({**GOOD, 'judge_key': 'sk-secret'}))
        self.assertNotIn('sk-secret', text)

    def test_node_version_parsing_and_browser_paths(self):
        self.assertEqual(doctor.parse_node_major('v26.15.0'), 26)
        self.assertIsNone(doctor.parse_node_major('x'))
        for system in ('Darwin', 'Linux', 'Windows'):
            self.assertTrue(doctor.chrome_candidates(system))


if __name__ == '__main__':
    unittest.main()
