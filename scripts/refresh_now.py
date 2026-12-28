"""Status and start of an on-demand refresh, for the dashboard's Refresh now button (served by matching_view.py)."""
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import shlex
import subprocess

import refresh

NOT_A_POSTS_STEP = ('bluesky follows', 'crossref', 'email')  # with 'connections *': the steps a posts-only refresh skips


def stamp(value):
    return datetime.fromisoformat(value)


def _iso(seconds):
    return datetime.fromtimestamp(seconds, timezone.utc).isoformat(timespec='seconds')


def _report(data):
    try:
        return json.loads((data / 'Pilot/refresh-report.json').read_text())
    except (FileNotFoundError, ValueError):
        return None


def status(data, alive, pressed):
    """running: the refresh lock is fresh, or the process this listener started (alive) has not taken it yet.
    since: when that run began. last: the latest finished run. typical_minutes: how long its posts steps took."""
    lock = data / 'Pilot/refresh.lock'
    since = None
    if alive:
        since = pressed
    elif refresh.lock_is_fresh(lock):
        try:
            since = _iso(lock.stat().st_mtime)
        except FileNotFoundError:  # released between the two looks
            pass
    report = _report(data)
    last = typical = None
    if report is not None:
        steps = report.get('steps', [])
        last = {'started': report.get('started'), 'finished': report.get('finished'), 'ok': bool(report.get('ok')),
                'failed': [s['step'] for s in steps if not refresh.passed(s)], 'skipped': list(report.get('skipped', [])),
                'problems': [p for s in steps for p in s.get('problems', [])]}
        posts = [s['seconds'] for s in steps if not s['step'].startswith('connections ') and s['step'] not in NOT_A_POSTS_STEP]
        typical = math.ceil(sum(posts) / 60) if posts else None
    return {'running': since is not None, 'since': since, 'last': last, 'typical_minutes': typical}


def start(command, data, cwd):
    """Run the configured refresh command in its own session, so a listener restart leaves it running."""
    log = data / 'Pilot/refresh-now.log'
    with os.fdopen(os.open(log, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600), 'ab') as out:
        return subprocess.Popen(shlex.split(command), stdin=subprocess.DEVNULL, stdout=out, stderr=out,
                                start_new_session=True, cwd=cwd)
