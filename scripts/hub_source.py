"""Read only the signed-in Hub lobby feed via the dedicated browser."""
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess

HOME = 'https://hub.thereal.care/'


def parse(payloads):
    sessions = [p for p in payloads if 'signedIn' in p]
    if not sessions or not sessions[-1]['signedIn']:
        raise ValueError('Hub sign-in not verified')
    batches = [p['lobby']['posts'] for p in payloads if isinstance(p.get('lobby', {}).get('posts'), list)]
    if not batches:
        raise ValueError('Hub lobby response missing')
    rows = {}
    for p in (row for batch in batches for row in batch):
        actor = p.get('member', {}).get('id')
        if not isinstance(actor, int) or actor == sessions[-1].get('self') or not isinstance(p.get('id'), int):
            continue
        text, created = p.get('text'), p.get('createdAt')
        if isinstance(text, str) and text.strip() and isinstance(created, (int, float)):
            rows[p['id']] = (str(actor), datetime.fromtimestamp(created / 1000, timezone.utc), text, f'{HOME}?post={p["id"]}', None)
    return list(rows.values())


def capture(port):
    proc = subprocess.run(['node', str(Path(__file__).with_name('cdp_capture.mjs')), '--port', str(port),
                           '--host', 'hub.thereal.care', '--url', HOME, '--match', HOME + 'actions',
                           '--scrolls', '0', '--hub-lobby', 'yes'], capture_output=True, text=True, timeout=35, check=True)
    return parse(json.loads(proc.stdout))
