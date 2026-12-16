import sys, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import stories  # noqa: E402

ACK = {'mode': 'on_demand', 'acknowledged_seen_receipt': True}


class Policy(unittest.TestCase):
    def test_default_is_tray_and_never_opens(self):
        cfg = {'people': [{'id': 'a'}]}
        self.assertEqual(stories.effective_mode(cfg, cfg['people'][0]), 'tray')
        for trigger in stories.TRIGGERS:
            self.assertFalse(stories.may_open(cfg, cfg['people'][0], trigger))

    def test_open_modes_without_acknowledgement_fall_back_to_tray(self):
        for mode in ('on_demand', 'default_open'):
            cfg = {'stories': {'mode': mode}, 'people': [{'id': 'a'}]}
            self.assertEqual(stories.effective_mode(cfg, cfg['people'][0]), 'tray')
            self.assertFalse(stories.may_open(cfg, cfg['people'][0], 'manual'))
            self.assertIn('acknowledgement missing', stories.describe(cfg, cfg['people'][0]))

    def test_on_demand_opens_only_when_asked(self):
        cfg = {'stories': ACK, 'people': [{'id': 'a'}]}
        self.assertTrue(stories.may_open(cfg, cfg['people'][0], 'manual'))
        self.assertFalse(stories.may_open(cfg, cfg['people'][0], 'scheduled'))

    def test_default_open_allows_scheduled_runs(self):
        cfg = {'stories': {'mode': 'default_open', 'acknowledged_seen_receipt': True}, 'people': [{'id': 'a'}]}
        self.assertTrue(stories.may_open(cfg, cfg['people'][0], 'scheduled'))

    def test_per_person_override_both_directions(self):
        cfg = {'stories': {'mode': 'default_open', 'acknowledged_seen_receipt': True},
               'people': [{'id': 'quiet', 'stories': 'tray'}, {'id': 'close', 'stories': 'default_open'}]}
        self.assertFalse(stories.may_open(cfg, cfg['people'][0], 'manual'))
        self.assertTrue(stories.may_open(cfg, cfg['people'][1], 'scheduled'))
        loose = {'stories': {'mode': 'tray', 'acknowledged_seen_receipt': True}, 'people': [{'id': 'x', 'stories': 'on_demand'}]}
        self.assertTrue(stories.may_open(loose, loose['people'][0], 'manual'))
        self.assertFalse(stories.may_open(loose, loose['people'][0], 'scheduled'))

    def test_bad_values_fail_loudly(self):
        bad = [{'stories': {'mode': 'always'}}, {'stories': {'acknowledged_seen_receipt': 'yes'}},
               {'stories': {'mode': 'tray', 'extra': 1}}, {'people': [{'id': 'a', 'stories': 'open'}]}]
        for cfg in bad:
            with self.assertRaises(stories.StoryConfigError):
                stories.validate(cfg)
        with self.assertRaises(stories.StoryConfigError):
            stories.may_open({}, {}, 'cron')


class Disclosure(unittest.TestCase):
    def cfg(self, **disclosure):
        return {'stories': {'mode': 'default_open', 'acknowledged_seen_receipt': True, 'disclosure': disclosure}, 'people': [{'id': 'a'}]}

    def act(self, cfg, **kw):
        return stories.disclosure_action(cfg, cfg['people'][0], **{'opened': True, 'trigger': 'manual', **kw})

    def test_off_by_default_and_nothing_for_tray_reads(self):
        self.assertIsNone(self.act({'people': [{'id': 'a'}]}))
        self.assertIsNone(self.act(self.cfg(mode='send', acknowledged_auto_send=True), opened=False))

    def test_draft_prepares_text_without_sending(self):
        self.assertEqual(self.act(self.cfg(mode='draft')), {'action': 'draft', 'text': 'I had my AI read this story.'})

    def test_send_needs_its_own_acknowledgement(self):
        self.assertEqual(self.act(self.cfg(mode='send'))['action'], 'draft')
        self.assertEqual(self.act(self.cfg(mode='send', acknowledged_auto_send=True))['action'], 'send')

    def test_at_most_once_per_story(self):
        self.assertIsNone(self.act(self.cfg(mode='send', acknowledged_auto_send=True), already_disclosed=True))

    def test_per_person_override_and_text_rules(self):
        cfg = self.cfg(mode='send', acknowledged_auto_send=True)
        cfg['people'][0]['story_disclosure'] = 'off'
        self.assertIsNone(self.act(cfg))
        for bad in ({'mode': 'shout'}, {'text': ''}, {'text': 'a\nb'}, {'text': 'x' * 141}, {'bogus': 1}):
            with self.assertRaises(stories.StoryConfigError):
                stories.validate(self.cfg(**bad))


if __name__ == '__main__':
    unittest.main()
