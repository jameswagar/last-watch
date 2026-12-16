"""Qualifying scheduled meetings from every readable Google calendar, as JSON on stdout.

usage: calendar_audit.py START END OWN_EMAIL [OWN_EMAIL ...]

Needs the Hermes Google API wrapper (path in LAST_WATCH_GOOGLE_API, default
~/.hermes/skills/productivity/google-workspace/scripts/google_api.py) and the identity chosen by
HERMES_HOME. Reads event times and attendee addresses only; never descriptions or bodies.
A meeting counts when it is timed, not cancelled, not declined by the owner, and the owner organised
or accepted it. Calendar entries do not prove attendance.
"""
import hashlib
import importlib.util
import json
import os
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from googleapiclient.errors import HttpError

api_path = Path(os.environ.get('LAST_WATCH_GOOGLE_API', Path.home() / '.hermes/skills/productivity/google-workspace/scripts/google_api.py'))
spec = importlib.util.spec_from_file_location('gw', api_path)
gw = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gw)
start, end = map(int, sys.argv[1:3])
own = {s.casefold() for s in sys.argv[3:]}
format_time = lambda n: datetime.fromtimestamp(n, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
svc = gw.build_service('calendar', 'v3')


def page_list(resource, **args):
    seen = set()
    cursor = None
    while True:
        data = resource(**args, **({'pageToken': cursor} if cursor else {})).execute(num_retries=2)
        yield from data.get('items', [])
        cursor = data.get('nextPageToken')
        if not cursor:
            return
        if cursor in seen:
            raise ValueError('calendar repeated a cursor')
        seen.add(cursor)


def email(x):
    return (x.get('email') or '').casefold()


def key(ical, day):
    return hashlib.sha256((ical + '\0' + day).encode()).hexdigest()[:32]


calendars = list(page_list(svc.calendarList().list, maxResults=250, fields='nextPageToken,items(id,summary,primary,accessRole)'))
for address in sorted(own):
    if all(c['id'].casefold() != address for c in calendars):
        try:
            svc.calendars().get(calendarId=address, fields='id').execute()
            calendars.append({'id': address, 'accessRole': 'reader'})
        except HttpError:
            pass
counts = Counter()
meetings = []
errors = []
coverage = []
for c in calendars:
    if c.get('accessRole') not in ('owner', 'writer', 'reader'):
        counts['no_event_details'] += 1
        continue
    scanned = 0
    try:
        for e in page_list(svc.events().list, calendarId=c['id'], timeMin=format_time(start), timeMax=format_time(end),
                           singleEvents=True, showDeleted=False, maxResults=2500,
                           fields='nextPageToken,items(id,iCalUID,status,eventType,start(dateTime),end(dateTime),attendees(email,displayName,self,resource,responseStatus),organizer(email,self,displayName))'):
            counts['scheduled_rows'] += 1
            scanned += 1
            t = e.get('start', {}).get('dateTime')
            endt = e.get('end', {}).get('dateTime')
            if not t or not endt or e.get('eventType', 'default') != 'default' or e.get('status') == 'cancelled':
                continue
            ts = int(datetime.fromisoformat(t.replace('Z', '+00:00')).timestamp())
            te = int(datetime.fromisoformat(endt.replace('Z', '+00:00')).timestamp())
            if not start <= ts <= te <= end:
                continue
            att = e.get('attendees') or []
            org = e.get('organizer') or {}
            if any(a.get('responseStatus') == 'declined' for a in att if a.get('self') or email(a) in own):
                continue
            if not (email(org) in own or (c.get('primary') and org.get('self'))
                    or any((email(a) in own or (c.get('primary') and a.get('self'))) and a.get('responseStatus') in ('accepted', 'tentative') for a in att)):
                continue
            peers = {email(p): p.get('displayName') or '' for p in att + [org]
                     if email(p) and email(p) not in own and not email(p).endswith('calendar.google.com')
                     and not p.get('resource') and not (c.get('primary') and p.get('self'))
                     and p.get('responseStatus') != 'declined'
                     and (p.get('displayName') or '').casefold() != 'events calendar'}
            if not peers:
                continue
            counts['qualified_meeting_rows'] += 1
            uid = e.get('iCalUID') or e['id']
            meetings.append({'event': key(uid, str(ts)), 'series': key(uid, ''), 'at': ts, 'peers': peers, 'group': len(peers) > 4})
        counts['completed_calendars'] += 1
        coverage.append({'id': c['id'], 'rows': scanned})
    except HttpError as exc:
        errors.append({'primary': bool(c.get('primary')), 'code': exc.resp.status})
print(json.dumps({'counts': dict(counts), 'errors': errors, 'inventory': len(calendars), 'coverage': coverage, 'meetings': meetings}, ensure_ascii=False))
