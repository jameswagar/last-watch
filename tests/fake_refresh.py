"""Stand-in for a posts-only refresh in test_refresh_browser.mjs: waits a moment, then writes a run report.

usage: fake_refresh.py DATA_DIR -> reads DATA_DIR/outcome ('ok', 'fail' or 'unread'), writes DATA_DIR/Pilot/refresh-report.json."""
from datetime import datetime, timezone
import json, sys, time
from pathlib import Path

data = Path(sys.argv[1])
started = datetime.now(timezone.utc).isoformat(timespec='seconds')
time.sleep(1)
outcome = (data / 'outcome').read_text().strip()
ok = outcome == 'ok'
(data / 'Pilot/refresh-report.json').write_text(json.dumps({
    'started': started, 'finished': datetime.now(timezone.utc).isoformat(timespec='seconds'), 'skipped': [], 'ok': ok,
    'steps': [{'step': 'watchlist', 'ok': True, 'seconds': 1.0}, {'step': 'pilot', 'ok': ok, 'seconds': 0.5,
                                                                      **({'problems': ['Facebook (no posts)']} if outcome == 'unread' else {})}]}))
