#!/usr/bin/env python3
"""Story access policy for Last Watch. Pure functions, no network.

On Facebook and Instagram, opening a story marks it seen and shows the poster who viewed it. So there are
three explicit modes, and anything other than `tray` needs a recorded acknowledgement:

  tray         read only the story tray (who has an active story, when, what type). Nothing is opened. Default.
  on_demand    stories may be opened, but only when a person explicitly asks (a manual trigger).
  default_open stories may be opened by scheduled runs too, for the people this applies to.

A per-person `stories` value overrides the global mode. Tightening (to `tray`) is always allowed; loosening
a single person beyond the global mode is allowed but still needs the acknowledgement.
"""
MODES = ('tray', 'on_demand', 'default_open')
TRIGGERS = ('scheduled', 'manual')
DISCLOSURE_MODES = ('off', 'draft', 'send')
DEFAULT_DISCLOSURE_TEXT = 'I had my AI read this story.'
MAX_DISCLOSURE_CHARS = 140


def _disclosure(raw):
    raw = raw or {}
    unknown = set(raw) - {'mode', 'text', 'acknowledged_auto_send'}
    if unknown:
        raise StoryConfigError(f'unknown stories.disclosure settings: {sorted(unknown)}')
    mode = raw.get('mode', 'off')
    text = raw.get('text', DEFAULT_DISCLOSURE_TEXT)
    ack = raw.get('acknowledged_auto_send', False)
    if mode not in DISCLOSURE_MODES:
        raise StoryConfigError(f'stories.disclosure.mode must be one of {DISCLOSURE_MODES}, got {mode!r}')
    if not isinstance(text, str) or not text.strip() or len(text) > MAX_DISCLOSURE_CHARS or '\n' in text:
        raise StoryConfigError(f'stories.disclosure.text must be one line of 1-{MAX_DISCLOSURE_CHARS} characters')
    if ack is not True and ack is not False:
        raise StoryConfigError('stories.disclosure.acknowledged_auto_send must be true or false')
    return {'mode': mode, 'text': text.strip(), 'acknowledged_auto_send': ack}


class StoryConfigError(ValueError):
    pass


def validate(config):
    """Fail loudly on bad values; returns the normalized global settings."""
    cfg = config.get('stories') or {}
    unknown = set(cfg) - {'mode', 'acknowledged_seen_receipt', 'disclosure'}
    if unknown:
        raise StoryConfigError(f'unknown stories settings: {sorted(unknown)}')
    mode = cfg.get('mode', 'tray')
    ack = cfg.get('acknowledged_seen_receipt', False)
    if mode not in MODES:
        raise StoryConfigError(f'stories.mode must be one of {MODES}, got {mode!r}')
    if ack is not True and ack is not False:
        raise StoryConfigError('stories.acknowledged_seen_receipt must be true or false')
    for person in config.get('people', []):
        override = person.get('stories')
        if override is not None and override not in MODES:
            raise StoryConfigError(f'people[{person.get("id")}].stories must be one of {MODES}, got {override!r}')
        if person.get('story_disclosure') is not None and person['story_disclosure'] not in DISCLOSURE_MODES:
            raise StoryConfigError(f'people[{person.get("id")}].story_disclosure must be one of {DISCLOSURE_MODES}')
    return {'mode': mode, 'acknowledged_seen_receipt': ack, 'disclosure': _disclosure(cfg.get('disclosure'))}


def effective_mode(config, person):
    """The mode that applies to one person, downgraded to `tray` if the acknowledgement is missing."""
    base = validate(config)
    mode = person.get('stories') or base['mode']
    if mode != 'tray' and not base['acknowledged_seen_receipt']:
        return 'tray'
    return mode


def may_open(config, person, trigger):
    """True only when opening this person's story is both permitted and appropriate for this trigger."""
    if trigger not in TRIGGERS:
        raise StoryConfigError(f'trigger must be one of {TRIGGERS}, got {trigger!r}')
    mode = effective_mode(config, person)
    if mode == 'default_open':
        return True
    if mode == 'on_demand':
        return trigger == 'manual'
    return False


def describe(config, person):
    mode = effective_mode(config, person)
    wanted = person.get('stories') or validate(config)['mode']
    note = ' (acknowledgement missing, treated as tray)' if wanted != mode else ''
    return {'tray': 'Tray only: nothing is opened, nothing is marked seen',
            'on_demand': 'Open on demand: opened only when you ask; the poster will see you viewed it',
            'default_open': 'Open by default: scheduled runs open it; the poster will see you viewed it'}[mode] + note


def disclosure_action(config, person, opened, trigger, already_disclosed=False):
    """What to do about telling the poster an AI read their story. Pure; the caller performs any action.

    Never anything unless a story was actually opened (tray reads are invisible, so nothing to disclose).
    `draft` prepares text for you to send yourself; `send` posts it automatically and needs its own
    acknowledgement, otherwise it degrades to `draft`. At most once per story (caller passes already_disclosed).
    """
    if trigger not in TRIGGERS:
        raise StoryConfigError(f'trigger must be one of {TRIGGERS}, got {trigger!r}')
    base = validate(config)['disclosure']
    mode = person.get('story_disclosure') or base['mode']
    if not opened or already_disclosed or mode == 'off':
        return None
    if mode == 'send' and not base['acknowledged_auto_send']:
        mode = 'draft'
    return {'action': mode, 'text': base['text']}
