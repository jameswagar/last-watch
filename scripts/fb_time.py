#!/usr/bin/env python3
"""Turn the age text Facebook shows ("11 hours ago", "December 3 at 3:53 AM", "Yesterday at 5:01 PM") into a timestamp.

Single source of truth for this parsing: collectors keep the raw text and this module interprets it, so a new
format is fixed in one place and covered by tests. Absolute times are in the viewer's local zone (what the page
displays); pass `tz` to override. Returns (datetime_utc, precision) or (None, None) when the text is not understood,
so unknown formats fail loudly instead of becoming "now".
"""
import re
from datetime import datetime, timedelta, timezone

UNITS = {'second': 1, 'minute': 60, 'hour': 3600, 'day': 86400, 'week': 604800, 'month': 2592000, 'year': 31536000}
SHORT = {'s': 'second', 'm': 'minute', 'h': 'hour', 'd': 'day', 'w': 'week', 'mo': 'month', 'y': 'year', 'yr': 'year'}
MONTHS = {m: i for i, m in enumerate(['january', 'february', 'march', 'april', 'may', 'june', 'july', 'august', 'september', 'october', 'november', 'december'], 1)}
MONTHS.update({k[:3]: v for k, v in list(MONTHS.items())})
WEEKDAYS = ['monday', 'tuesday', 'wednesday', 'thursday', 'friday', 'saturday', 'sunday']


def _clock(hour, minute, ampm):
    h = int(hour) % 12 + (12 if ampm.lower() == 'pm' else 0)
    return h, int(minute)


def parse_age(text, now, tz=None):
    """`now` is an aware datetime (when the page was read)."""
    tz = tz or now.astimezone().tzinfo
    local_now = now.astimezone(tz)
    t = ' '.join((text or '').lower().replace('\u202f', ' ').split())
    m = re.fullmatch(r'(an?|\d+) (second|minute|hour|day|week|month|year)s? ago', t)
    if m:
        n = 1 if m.group(1)[0] == 'a' else int(m.group(1))
        return (now - timedelta(seconds=n * UNITS[m.group(2)])).astimezone(timezone.utc), 'relative'
    m = re.fullmatch(r'(\d+) ?(mo|yr|s|m|h|d|w|y)', t)
    if m:
        return (now - timedelta(seconds=int(m.group(1)) * UNITS[SHORT[m.group(2)]])).astimezone(timezone.utc), 'relative'
    if t == 'just now':
        return now.astimezone(timezone.utc), 'relative'
    clock = r'(?: at (\d{1,2}):(\d{2}) ?([ap]m))?'
    m = re.fullmatch(r'yesterday' + clock, t)
    if m:
        d = local_now - timedelta(days=1)
        h, mi = _clock(*m.groups()[:3]) if m.group(1) else (12, 0)
        return d.replace(hour=h, minute=mi, second=0, microsecond=0).astimezone(timezone.utc), 'date' if m.group(1) else 'day'
    m = re.fullmatch(r'(?:(?:' + '|'.join(WEEKDAYS) + r'), )?([a-z]+) (\d{1,2})(?:, (\d{4}))?' + clock, t)
    if m and m.group(1) in MONTHS:
        year = int(m.group(3)) if m.group(3) else local_now.year
        h, mi = _clock(*m.groups()[3:6]) if m.group(4) else (12, 0)
        try:
            d = datetime(year, MONTHS[m.group(1)], int(m.group(2)), h, mi, tzinfo=tz)
        except ValueError:
            return None, None
        if not m.group(3) and d > local_now + timedelta(days=1):
            d = d.replace(year=year - 1)
        return d.astimezone(timezone.utc), 'minute' if m.group(4) else 'day'
    m = re.fullmatch(r'(' + '|'.join(WEEKDAYS) + r')' + clock, t)
    if m:
        back = (local_now.weekday() - WEEKDAYS.index(m.group(1))) % 7 or 7
        d = local_now - timedelta(days=back)
        h, mi = _clock(*m.groups()[1:4]) if m.group(2) else (12, 0)
        return d.replace(hour=h, minute=mi, second=0, microsecond=0).astimezone(timezone.utc), 'minute' if m.group(2) else 'day'
    return None, None
