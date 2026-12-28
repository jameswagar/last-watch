"""Last Watch settings: every tunable value, defined once, kept in one owner-only file the runs read at start.

Precedence: a command-line flag > the settings file > the field default here. An invalid file stops a run; it never
falls back to defaults. The Matching Settings tab edits the file through save(), which keeps a history for undo."""
from dataclasses import dataclass
from datetime import timezone
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from last_watch import DEFAULT_WINDOW_DAYS, ADDRESS

SCHEMA_VERSION = 1
KEEP_HISTORY = 50


@dataclass(frozen=True)
class Field:
    key: str
    group: str
    label: str
    kind: str
    default: object
    help: str
    lo: int = None
    hi: int = None


def _f(*a, **k):
    f = Field(*a, **k)
    return f.key, f


FIELDS = dict((
    _f('self_names', 'You', 'Your names', 'names', [], 'How your name appears in contacts. You are never listed, looked up or suggested.'),
    _f('own_addresses', 'You', 'Your email addresses', 'emails', [], 'Your own mail and calendar addresses, so the audit knows which side is you.'),
    _f('contact_window_weeks', 'People', 'Contact window', 'int', 260, 'Weeks of messages, mail and meetings that count. Rolling.', 4, 1040),
    _f('new_contact_days', 'People', '"New contact" period', 'int', 30, 'Someone counts as new this many days after first contact.', 1, 365),
    _f('post_window_days', 'Dashboard', 'Post window', 'int', DEFAULT_WINDOW_DAYS, 'Days of posts collected and shown.', 7, 730),
    _f('dismiss_days', 'Dashboard', 'Dismissed posts kept', 'int', 30, 'Days a dismissed post stays findable before it is forgotten.', 1, 365),
    _f('not_now_days', 'Dashboard', 'Ask again after Not now', 'int', 45,
       'Days before someone you answered Not now is offered again under People you message but don\'t watch.', 1, 365),
    _f('display_timezone', 'Dashboard', 'Time zone', 'timezone', 'America/Los_Angeles', 'Time zone for post dates.'),
    _f('dashboard_url', 'Dashboard', 'Dashboard link', 'url', '', 'Link printed at the top of the email (https).'),
    _f('email_exclusions', 'Email', 'Exclude mailboxes from the relationship audit', 'emails', [],
       'These addresses still identify you. Exclusions apply to email history.'),
    _f('send_email', 'Email', 'Send the daily email', 'bool', False, 'Email the digest as the last step of each refresh.'),
    _f('email_to', 'Email', 'Send to', 'email', '', 'Address the daily email goes to.'),
    _f('facebook', 'Networks', 'Facebook', 'bool', True, 'Read your Facebook feed in the Last Watch browser.'),
    _f('instagram', 'Networks', 'Instagram', 'bool', True, 'Read your Instagram Following feed in the Last Watch browser.'),
    _f('hub', 'Networks', 'Hub', 'bool', False, 'Read the signed-in Hub lobby.'),
    _f('mastodon', 'Networks', 'Mastodon', 'bool', False, 'Read public posts of matched Mastodon accounts.'),
    _f('youtube', 'Networks', 'YouTube', 'bool', False, 'Read uploads of watched and confirmed YouTube channels.'),
    _f('bluesky_feed', 'Networks', 'Bluesky feed', 'bool', False, "Read matched contacts' public Bluesky posts."),
    _f('bluesky_actor', 'Networks', 'Bluesky account', 'text', '', 'Your Bluesky handle or DID; enables Bluesky follows and the feed.'),
    _f('youtube_channels', 'Networks', 'Watched YouTube channels', 'channels', [], 'One per line: @handle = Person Name (or a UC… channel id).'),
    _f('per_network', 'Networks', 'Profiles sampled per network per run', 'int', 10, 'Watched profiles opened per network each run.', 1, 20),
    _f('connection_days', 'Networks', 'Re-read connection lists every', 'int', 7,
       'Days between reads of your LinkedIn, X, Instagram and TikTok connection lists. They are long; 1 reads them every run.', 1, 30),
    _f('judge_new', 'Networks', 'Score new posts with Jev', 'bool', False, 'Send new eligible posts to the Jev labeling model.'),
    _f('discover_cap', 'Discovery', 'People looked up per network per week', 'int', 50, 'Upper bound on lookups per network each run.', 1, 200),
    _f('discover_recheck_days', 'Discovery', 'Recheck someone after', 'int', 28, 'Days before a person is looked up again on a network.', 7, 365),
    _f('discover_pause_seconds', 'Discovery', 'Pause between browser lookups', 'int', 20, 'Seconds between lookups, plus up to 10 s of jitter.', 10, 120),
    _f('beeper_exclusions', 'Sources (advanced)', 'Exclude Beeper services or accounts', 'beeper_exclusions', [],
       'Select a service to exclude all its accounts, or select individual accounts.'),
    _f('beeper_index', 'Sources (advanced)', 'Beeper index', 'file', '', 'Path to BeeperTexts/index.db.'),
    _f('gmail_identities', 'Sources (advanced)', 'Gmail identities', 'gmail', [], 'One per line: address = Hermes home folder with Gmail access.'),
    _f('calendar_required', 'Sources (advanced)', 'Calendars (required)', 'dirs', [], 'Hermes home folders whose calendar must be read. One per line.'),
    _f('calendar_optional', 'Sources (advanced)', 'Calendars (best effort)', 'dirs', [], 'Hermes home folders whose calendar is read when available.'),
    _f('calendar_python', 'Sources (advanced)', 'Calendar Python', 'exe', '', 'Python with the Google libraries, for calendar reads.'),
    _f('godwit', 'Sources (advanced)', 'Read local Godwit mail', 'bool', True, 'Use the local Godwit mail database in the audit.'),
    _f('remote_hosts', 'Sources (advanced)', 'Other Macs to read from', 'hosts', [], 'ssh host names whose Beeper and mail the audit includes. One per line.'),
))
GROUPS = list(dict.fromkeys(f.group for f in FIELDS.values()))


class SettingsError(ValueError):
    def __init__(self, errors):
        self.errors = errors
        super().__init__('; '.join(f'{k}: {v}' for k, v in errors.items()))


NAME = re.compile(r'[^\x00-\x1f<>]{1,120}')
HOST = re.compile(r'[A-Za-z0-9][A-Za-z0-9.-]{0,252}')
CHANNEL = re.compile(r'UC[\w-]{22}|@[\w.-]{1,100}', re.ASCII)
TEXT = re.compile(r'[^\x00-\x1f]{0,300}')


def _strings(v):
    if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
        raise ValueError('expected a list of text')
    return v


def _check(f, v):
    """The value if it fits field f, else ValueError with a reason a person can act on."""
    k = f.kind
    if k == 'int':
        if type(v) is not int:
            raise ValueError('expected a whole number')
        if not f.lo <= v <= f.hi:
            raise ValueError(f'must be between {f.lo} and {f.hi}')
    elif k == 'bool':
        if type(v) is not bool:
            raise ValueError('expected on or off')
    elif k in ('text', 'email', 'url', 'timezone', 'file', 'exe'):
        if not isinstance(v, str) or not TEXT.fullmatch(v):
            raise ValueError('expected one line of text')
        if v and k == 'email' and not ADDRESS.fullmatch(v):
            raise ValueError('not an email address')
        if v and k == 'url' and not re.fullmatch(r'https://[^\s/]+(/\S*)?', v):
            raise ValueError('must be an https:// link')
        if k == 'timezone':
            try:
                ZoneInfo(v)
            except (ZoneInfoNotFoundError, ValueError):
                raise ValueError('unknown time zone') from None
        if v and k == 'file' and not Path(v).is_file():
            raise ValueError('no such file')
        if v and k == 'exe' and not (Path(v).is_file() and os.access(v, os.X_OK)):
            raise ValueError('no such program')
    elif k == 'names':
        if not all(NAME.fullmatch(x) for x in _strings(v)):
            raise ValueError('each name must be one line, up to 120 characters, without < or >')
    elif k == 'beeper_exclusions':
        from relationship_extract import beeper_exclusions
        beeper_exclusions(_strings(v))
    elif k == 'emails':
        bad = [x for x in _strings(v) if not ADDRESS.fullmatch(x)]
        if bad:
            raise ValueError('not an email address: ' + bad[0])
    elif k == 'dirs':
        bad = [x for x in _strings(v) if not Path(x).is_dir()]
        if bad:
            raise ValueError('no such folder: ' + bad[0])
    elif k == 'hosts':
        bad = [x for x in _strings(v) if not HOST.fullmatch(x)]
        if bad:
            raise ValueError('not a host name: ' + bad[0])
    elif k == 'channels':
        if not isinstance(v, list) or not all(isinstance(c, dict) and set(c) == {'channel', 'name'} for c in v):
            raise ValueError('expected lines of "@handle = Person Name"')
        for c in v:
            if not (isinstance(c['channel'], str) and CHANNEL.fullmatch(c['channel'])):
                raise ValueError(f'"{c["channel"]}" is not an @handle or a UC… channel id')
            if not (isinstance(c['name'], str) and NAME.fullmatch(c['name'])):
                raise ValueError(f'{c["channel"]} needs a person\'s name')
    elif k == 'gmail':
        if not isinstance(v, list) or not all(isinstance(c, dict) and set(c) == {'address', 'home'} for c in v):
            raise ValueError('expected lines of "address = folder"')
        for c in v:
            if not (isinstance(c['address'], str) and ADDRESS.fullmatch(c['address'])):
                raise ValueError(f'not an email address: {c["address"]}')
            if not (isinstance(c['home'], str) and Path(c['home']).is_dir()):
                raise ValueError(f'no such folder: {c["home"]}')
    return v


def validate(raw):
    """Complete, checked values: defaults fill what raw leaves out. Raises SettingsError naming every bad key."""
    if not isinstance(raw, dict):
        raise SettingsError({'settings': 'expected an object of settings'})
    errors = {k: 'not a Last Watch setting' for k in raw if k not in FIELDS}
    values = {}
    for key, f in FIELDS.items():
        v = raw.get(key, f.default)
        try:
            values[key] = _check(f, v)
        except ValueError as exc:
            errors[key] = str(exc)
    if values.get('send_email'):
        for key in ('email_to', 'dashboard_url'):
            if not values.get(key) and key not in errors:
                errors[key] = 'required when the daily email is on'
    if errors:
        raise SettingsError(errors)
    return values


def _path(data):
    return Path(data) / 'Settings' / 'settings.json'


def load(data):
    path = _path(data)
    if not path.exists():
        return validate({})
    try:
        doc = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError) as exc:
        raise SettingsError({'settings': f'{path} is not readable JSON ({exc})'}) from None
    if not isinstance(doc, dict) or doc.get('schema_version') != SCHEMA_VERSION or not isinstance(doc.get('values'), dict):
        raise SettingsError({'settings': f'{path} is not a version {SCHEMA_VERSION} Last Watch settings file'})
    return validate(doc['values'])


def version(data):
    path = _path(data)
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else 'none'


def _write(path, doc):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix='.tmp-')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(doc, f, indent=2, ensure_ascii=False)
            f.write('\n')
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def save(data, values, now):
    """Validate and store values. Returns {key: [before, after]} for what changed; nothing changed writes nothing."""
    new = validate(values)
    old = load(data)
    changed = {k: [old[k], new[k]] for k in FIELDS if old[k] != new[k]}
    if not changed:
        return {}
    stamp = now.astimezone(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    hist = _path(data).parent / 'history'
    hist.mkdir(mode=0o700, parents=True, exist_ok=True)
    _write(hist / f'{stamp}.json', {'at': now.astimezone(timezone.utc).isoformat(), 'previous': old, 'changed': changed})
    for stale in sorted(hist.glob('*.json'))[:-KEEP_HISTORY]:
        stale.unlink()
    _write(_path(data), {'schema_version': SCHEMA_VERSION, 'values': new})
    return changed


def history(data):
    hist = _path(data).parent / 'history'
    return [json.loads(p.read_text(encoding='utf-8')) for p in sorted(hist.glob('*.json'), reverse=True)] if hist.is_dir() else []


def undo(data, now):
    """Restore the values from before the last change; the undo is itself a change in the history."""
    past = history(data)
    if not past:
        raise ValueError('Nothing to undo.')
    return save(data, past[0]['previous'], now)


def bind(parser, mapping):
    """Mapped options default to None, so resolve() can tell 'not given' from any real value."""
    parser.set_defaults(**{dest: None for dest in mapping})


def resolve(parser, args, data, mapping):
    """Fill each mapped option left unset from the settings file. mapping: dest -> key, or dest -> (key, transform)."""
    try:
        values = load(data)
    except SettingsError as exc:
        parser.error(f'settings file: {exc}')
    for dest, spec in mapping.items():
        key, transform = spec if isinstance(spec, tuple) else (spec, None)
        if getattr(args, dest) is None:
            setattr(args, dest, transform(values[key]) if transform else values[key])
    return args


LISTS = ('names', 'emails', 'dirs', 'hosts', 'beeper_exclusions')


def to_text(f, v):
    """The value as the Settings form shows it."""
    if f.kind == 'bool':
        return 'on' if v else 'off'
    if f.kind in LISTS:
        return '\n'.join(v)
    if f.kind == 'channels':
        return '\n'.join(f"{c['channel']} = {c['name']}" for c in v)
    if f.kind == 'gmail':
        return '\n'.join(f"{c['address']} = {c['home']}" for c in v)
    return str(v)


def from_text(f, text):
    """Form text back to a value of the field's type; ValueError says what is wrong. Checks happen in validate()."""
    text = text.replace('\r\n', '\n').strip()
    lines = [line.strip() for line in text.split('\n') if line.strip()]
    if f.kind == 'int':
        try:
            return int(text)
        except ValueError:
            raise ValueError('expected a whole number') from None
    if f.kind == 'bool':
        if text not in ('on', 'off'):
            raise ValueError('expected on or off')
        return text == 'on'
    if f.kind in LISTS:
        return lines
    if f.kind in ('channels', 'gmail'):
        pairs = []
        for line in lines:
            left, sep, right = line.partition('=')
            if not sep:
                raise ValueError(f'"{line}" needs " = " between its two parts')
            pairs.append({'channel': left.strip(), 'name': right.strip()} if f.kind == 'channels'
                         else {'address': left.strip(), 'home': right.strip()})
        return pairs
    return text


def display(f, v):
    """One line for listings and the review of changes."""
    if f.kind == 'bool':
        return 'On' if v else 'Off'
    shown = to_text(f, v).replace('\n', ', ')
    return shown or '(none)'


def main(argv=None):
    import argparse
    from refresh import default_data
    ap = argparse.ArgumentParser(prog='last-watch settings', description='Print the Last Watch settings in effect and check them.')
    ap.add_argument('--data', type=Path, default=default_data(), help='Private Last Watch data directory (default: %(default)s)')
    ap.add_argument('--check', action='store_true', help='Only check the file; exit 1 if it is invalid')
    a = ap.parse_args(argv)
    try:
        values = load(a.data)
    except SettingsError as exc:
        for key, why in exc.errors.items():
            label = FIELDS[key].label if key in FIELDS else key
            print(f'{label} ({key}): {why}')
        return 1
    source = _path(a.data) if _path(a.data).exists() else 'defaults (no settings file yet)'
    if a.check:
        print(f'Settings OK: {source}')
        return 0
    print(f'Settings from {source}')
    for f in FIELDS.values():
        print(f'{f.group} · {f.label}: {display(f, values[f.key])}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
