"""Rebuild the relationship audit (Beeper + mail headers + calendars) and publish it to the graph.

Replaces the `ranked` and `calendar-ranked` contact sources and the saved relationship review in one
locked step, keeping review IDs, identity decisions and user name corrections. Collection happens first
and nothing is written unless every required source succeeded and the result is not implausibly small.
A required source that cannot be read stops the run; an unreachable remote Mac falls back to its last
good extract only if that extract is recent, and says so.
"""
import argparse
from contextlib import closing
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shlex
import shutil
import sqlite3
import subprocess
import sys
import time
from zoneinfo import ZoneInfo

import build_private_review as review_builder
import contact_sync as cs
import graph_store as g
import relationship_extract as extractor
import relationship_rank as ranker
import settings
from refresh import drop_lock, take_lock

HERE = Path(__file__).resolve().parent
SOURCES = ('ranked', 'calendar-ranked')
SECONDS = 86400


def window(weeks, now=None):
    end = int(now if now is not None else time.time())
    return end - int(weeks * 7 * SECONDS), end


def atomic_write(path, text):
    path = Path(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = path.with_name(path.name + '.tmp')
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8') as f:
        f.write(text)
    os.replace(tmp, path)


def run_remote(host, start, end, timeout=900, exclusions=(), email_exclusions=()):
    """Run the self-contained extractor on another Mac over ssh and return its dataset."""
    script = (HERE / 'relationship_extract.py').read_text()
    command = ['python3', '-', str(start), str(end)]
    for selector in exclusions:
        command.extend(('--exclude-beeper', selector))
    for address in email_exclusions:
        command.extend(('--exclude-email', address))
    proc = subprocess.run(['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=15', host, shlex.join(command)],
                          input=script, capture_output=True, text=True, timeout=timeout)
    if proc.returncode:
        raise RuntimeError((proc.stderr.strip().splitlines() or [f'ssh exited {proc.returncode}'])[-1])
    return json.loads(proc.stdout)


def collect_remote(host, start, end, cache_dir, max_cache_days, runner=None, now=None, attempts=3, pause=20, sleep=time.sleep, exclusions=(), email_exclusions=()):
    """Return (dataset, note). Retries a flaky link, then falls back to a recent cached extract; never to an old one."""
    if runner is None:
        def runner(host, start, end):
            return run_remote(host, start, end, exclusions=exclusions, email_exclusions=email_exclusions)
    selectors = sorted({*exclusions, *(f'email:{address}' for address in email_exclusions)})
    suffix = '-' + extractor.digest(*selectors) if selectors else ''
    cache = Path(cache_dir) / f'extract-{host}{suffix}.json'
    now = now if now is not None else time.time()
    try:
        for attempt in range(attempts):
            try:
                data = runner(host, start, end)
                break
            except (RuntimeError, OSError, subprocess.SubprocessError):
                if attempt == attempts - 1:
                    raise
                sleep(pause)
        atomic_write(cache, json.dumps({'fetched': int(now), 'data': data}, ensure_ascii=False, separators=(',', ':')))
        return data, None
    except (RuntimeError, OSError, ValueError, subprocess.SubprocessError) as exc:
        if cache.exists():
            saved = json.loads(cache.read_text())
            age = (now - saved['fetched']) / SECONDS
            if age <= max_cache_days:
                when = datetime.fromtimestamp(saved['fetched']).astimezone().date().isoformat()
                return saved['data'], f'{host} was unreachable ({exc}); used its extract from {when}.'
            raise SystemExit(f'{host} is unreachable ({exc}) and its last extract is {age:.0f} days old; refusing to rebuild.')
        raise SystemExit(f'{host} is unreachable ({exc}) and has no saved extract; refusing to rebuild.')


def run_calendar(home, start, end, own, python, script=HERE / 'calendar_audit.py', timeout=600):
    env = {k: v for k, v in os.environ.items() if k != 'PYTHONPATH'}
    env['HERMES_HOME'] = str(home)
    proc = subprocess.run([python, str(script), str(start), str(end), *sorted(own)], env=env,
                          capture_output=True, text=True, timeout=timeout)
    if proc.returncode:
        raise RuntimeError((proc.stderr.strip().splitlines() or [f'exit {proc.returncode}'])[-1][:300])
    return json.loads(proc.stdout)


def run_gmail(home, account, start, end, own, python, cache, script=HERE / 'gmail_extract.py', timeout=7200):
    env = {k: v for k, v in os.environ.items() if k != 'PYTHONPATH'}
    env['HERMES_HOME'] = str(home)
    proc = subprocess.run([python, str(script), str(start), str(end), account, str(cache), *sorted(own)], env=env,
                          capture_output=True, text=True, timeout=timeout)
    if proc.returncode:
        raise RuntimeError((proc.stderr.strip().splitlines() or [f'exit {proc.returncode}'])[-1][:300])
    return json.loads(proc.stdout)


def collect_gmail(accounts, start, end, own, python, cache_dir, runner=None):
    """Every listed account must be read completely: a smaller mail history would quietly shrink the audit."""
    runner = runner or run_gmail
    out = []
    for home, account in accounts:
        cache = Path(cache_dir) / f"gmail-{account.replace('@', '-at-')}.json"
        try:
            out.append(runner(home, account, start, end, own, python, cache))
        except (RuntimeError, OSError, ValueError, subprocess.SubprocessError) as exc:
            raise SystemExit(f'Gmail for {account} could not be read: {exc}')
    return out


def collect_calendars(required, optional, start, end, own, python, runner=None):
    runner = runner or run_calendar
    docs, notes = [], []
    for home in required:
        try:
            docs.append(runner(home, start, end, own, python))
        except (RuntimeError, OSError, ValueError, subprocess.SubprocessError) as exc:
            raise SystemExit(f'Required calendar source {Path(home).name} failed: {exc}')
    for home in optional:
        try:
            docs.append(runner(home, start, end, own, python))
        except (RuntimeError, OSError, ValueError, subprocess.SubprocessError) as exc:
            notes.append(f'Optional calendar source {Path(home).name} was skipped: {exc}')
    return docs, notes


def correct(rows, field, corrections):
    for r in rows:
        r[field] = corrections.get(g.norm(r[field]), r[field])
    return rows


def contact_rows(direct, calendar):
    """The exact (id, name) rows each graph source is built from."""
    named = lambda rows: {i: n for i, n in rows.items() if len(g.norm(n).split()) >= 2}
    ranked = {}
    for r in direct:
        ranked[r['id']] = r['n']
        for alias in r['aliases']:
            if isinstance(alias, str) and '@' not in alias:
                ranked.setdefault(f"{r['id']}:{alias}", alias)
    return {'ranked': named(ranked), 'calendar-ranked': named({r['id']: r['name'] for r in calendar})}


def summary_notes(start, end, calendar_docs, hosts, extra):
    day = lambda ts: datetime.fromtimestamp(ts, ZoneInfo('America/Los_Angeles')).date().isoformat()
    events = {m['event'] for d in calendar_docs for m in d['meetings']}
    calendars = sum(d['counts'].get('completed_calendars', 0) for d in calendar_docs)
    return [f'{day(start)} to {day(end)} Pacific. Snapshot of available archives over a {round((end - start) / (7 * SECONDS))}-week window, not guaranteed full history.',
            f'Beeper and mail headers from {", ".join(hosts)}. Only direct, two-way contact is shown as a relationship signal; no message bodies are included.',
            f'{len(events):,} qualifying scheduled meetings across {calendars} readable calendars. Calendar entries do not prove attendance.',
            'Facebook Messenger and Instagram DM evidence identifies a messaging account, not necessarily a readable feed or a verified cross-network identity.',
            'Related accounts not scanned: no verified following and interaction snapshot is available.',
            *extra]


def compute(a, now=None):
    start, end = window(a.window_weeks, now)
    corrections = {}
    with closing(g.connect(a.data / 'graph.db')) as db:
        corrections = dict(db.execute('SELECT from_norm, name FROM contact_correction'))
        ledger = dict(db.execute('SELECT member_key, id FROM review_identity'))
        old_counts = {s: db.execute('SELECT count(*) FROM contact WHERE source=?', (s,)).fetchone()[0] for s in SOURCES}
    decisions = Path(a.data) / 'Pilot/watch-decisions.json'
    decided = frozenset(json.loads(decisions.read_text())) if decisions.exists() else frozenset()
    own = set(a.own)
    godwit = None if a.no_godwit else (str(a.godwit_db) if a.godwit_db else 'Godwit/godwit.db')
    datasets, notes = [extractor.extract(start, end, str(a.beeper_index) if a.beeper_index else 'BeeperTexts/index.db',
                                         godwit, a.exclude_beeper, a.exclude_email)], []
    hosts = [datasets[0]['host']]
    excluded_mail = {extractor.handle_email(address) for address in a.exclude_email}
    gmail = [(Path(home), account) for home, account in a.gmail if extractor.handle_email(account) not in excluded_mail]
    for data in collect_gmail(gmail, start, end, own, a.calendar_python,
                              a.data / 'Review/audit-cache'):
        datasets.append(data)
        hosts.append(data['host'])
    for host in a.remote:
        data, note = collect_remote(host, start, end, a.data / 'Review/audit-cache', a.max_cache_days, exclusions=a.exclude_beeper,
                                    email_exclusions=a.exclude_email)
        datasets.append(data)
        hosts.append(data['host'])
        if note:
            notes.append(note)
    docs, cal_notes = collect_calendars(a.calendar, a.calendar_optional, start, end, own, a.calendar_python)
    notes += cal_notes
    direct, calendar, updates, rank_notes = ranker.rank(datasets, docs, start, end, ledger, decided)
    notes += rank_notes
    correct(direct, 'n', corrections)
    correct(calendar, 'name', corrections)
    for r in direct:
        r['aliases'] = [corrections.get(g.norm(x), x) for x in r['aliases']]
    return {'start': start, 'end': end, 'direct': direct, 'calendar': calendar, 'updates': updates, 'docs': docs,
            'hosts': hosts, 'notes': notes, 'decided': decided, 'old_counts': old_counts, 'corrections': corrections}


def check_plausible(result, min_ratio=cs.MIN_RATIO):
    new = contact_rows(result['direct'], result['calendar'])
    for source in SOURCES:
        cs.guard_shrink(source, result['old_counts'][source], len(new[source]), min_ratio)
    return new


def backup(data, keep=4):
    root = Path(data) / 'Pilot/audit-backups'
    stamp = datetime.now().strftime('%Y%m%dT%H%M%S%f')
    target = root / stamp
    target.mkdir(mode=0o700, parents=True)
    with closing(sqlite3.connect(Path(data) / 'graph.db')) as src, closing(sqlite3.connect(target / 'graph.db')) as dst:
        src.backup(dst)
    review = Path(data) / 'Review/relationship-review.json'
    if review.exists():
        shutil.copy2(review, target / 'relationship-review.json')
    for old in sorted(p for p in root.iterdir() if p.is_dir())[:-keep]:
        shutil.rmtree(old)
    return target


def publish(a, result, new_rows):
    review_path = Path(a.data) / 'Review/relationship-review.json'
    if not take_lock(Path(a.data) / 'Pilot/refresh.lock'):
        raise SystemExit('A refresh is running; try the relationship rebuild again after it finishes.')
    try:
        backup_dir = backup(a.data)
        renamed_all = []
        with closing(g.connect(Path(a.data) / 'graph.db')) as db:
            with db:
                db.executemany('INSERT OR REPLACE INTO review_identity VALUES (?,?)', sorted(result['updates'].items()))
            for source in SOURCES:
                _, renamed = cs.replace_source(db, source, new_rows[source])
                renamed_all += renamed
            orphaned = cs.settle(db, renamed_all)
        people = review_builder.build_people(result['direct'], result['calendar'], result['end'], a.self_name)
        review_builder.mark_uncertain(people)
        previous = json.loads(review_path.read_text()) if review_path.exists() else {}
        doc = {'schema_version': 1,
               'summary': summary_notes(result['start'], result['end'], result['docs'], result['hosts'], result['notes']),
               'reported_sign_ins': previous.get('reported_sign_ins', []), 'people': list(people.values())}
        review_builder.write_review(review_path.parent, doc)
        audit = review_path.parent / 'audit'
        atomic_write(audit / 'ranked.json', json.dumps(result['direct'], indent=2, ensure_ascii=False))
        atomic_write(audit / 'calendar-ranked.json', json.dumps(result['calendar'], indent=2, ensure_ascii=False))
        atomic_write(audit / 'window', f"{result['start']} {result['end']}\n")
    finally:
        drop_lock(Path(a.data) / 'Pilot/refresh.lock')
    return {'people': len(people), 'backup': str(backup_dir), 'orphaned': orphaned, 'renamed': sorted(set(renamed_all))}


def report(a, result, new_rows):
    review_path = Path(a.data) / 'Review/relationship-review.json'
    old = {p['id'] for p in json.loads(review_path.read_text())['people']} if review_path.exists() else set()
    ids = {r['id'] for r in result['direct']} | {r['id'] for r in result['calendar']}
    missing = sorted(result['decided'] - ids)
    return {'direct': len(result['direct']), 'calendar': len(result['calendar']), 'people_ids': len(ids),
            'kept_ids': len(old & ids), 'dropped_ids': len(old - ids), 'new_ids': len(ids - old),
            'decided_missing': missing, 'rows': {s: len(new_rows[s]) for s in SOURCES}, 'notes': result['notes']}


SETTINGS = {  # option -> setting; an option left off the command line takes the settings file's value
    'window_weeks': 'contact_window_weeks', 'own': 'own_addresses', 'self_name': 'self_names',
    'exclude_email': 'email_exclusions', 'exclude_beeper': 'beeper_exclusions', 'beeper_index': ('beeper_index', lambda v: Path(v) if v else None), 'no_godwit': ('godwit', lambda v: not v),
    'gmail': ('gmail_identities', lambda v: [[c['home'], c['address']] for c in v]), 'remote': 'remote_hosts',
    'calendar': ('calendar_required', lambda v: [Path(x) for x in v]),
    'calendar_optional': ('calendar_optional', lambda v: [Path(x) for x in v]),
    'calendar_python': ('calendar_python', lambda v: v or sys.executable)}


def parse(argv=None):
    p = argparse.ArgumentParser(description=__doc__, epilog='Options left out take their value from the Settings file (last-watch settings).')
    p.add_argument('--data', type=Path, required=True)
    p.add_argument('--window-weeks', type=float, help='Interaction window in weeks')
    p.add_argument('--own', action='append', help='Own mail/calendar address (repeat)')
    p.add_argument('--self-name', action='append', help='Your own name as it appears in contacts; never listed (repeat)')
    p.add_argument('--beeper-index', type=Path)
    p.add_argument('--exclude-beeper', action='append')
    p.add_argument('--exclude-email', action='append')
    p.add_argument('--godwit-db', type=Path)
    p.add_argument('--no-godwit', action='store_true', help='Skip local Godwit mail (use --gmail instead)')
    p.add_argument('--gmail', nargs=2, action='append', metavar=('HERMES_HOME', 'ACCOUNT'),
                   help='Read this account over the Gmail API (repeat); every listed account must succeed')
    p.add_argument('--remote', action='append', help='ssh host whose Beeper and mail to include (repeat)')
    p.add_argument('--max-cache-days', type=float, default=35)
    p.add_argument('--calendar', action='append', type=Path, help='HERMES_HOME of a required calendar identity')
    p.add_argument('--calendar-optional', action='append', type=Path, help='HERMES_HOME of a best-effort calendar identity')
    p.add_argument('--calendar-python')
    p.add_argument('--dry-run', action='store_true', help='Collect and compare; write nothing')
    settings.bind(p, SETTINGS)
    a = p.parse_args(argv)
    settings.resolve(p, a, a.data, SETTINGS)
    try:
        extractor.beeper_exclusions(a.exclude_beeper)
        if any(not settings.ADDRESS.fullmatch(address) for address in a.exclude_email):
            raise ValueError('Expected an email address for --exclude-email')
    except ValueError as exc:
        p.error(str(exc))
    if not a.own:
        p.error('at least one --own address is required (or set Your email addresses in Settings)')
    if not a.calendar:
        p.error('at least one --calendar is required (or set Calendars (required) in Settings)')
    return a


def main(argv=None):
    a = parse(argv)
    result = compute(a)
    new_rows = check_plausible(result)
    rep = report(a, result, new_rows)
    for name in rep['decided_missing']:
        print(f'WARNING decided person {name} is absent from the rebuilt audit')
    print(json.dumps({k: v for k, v in rep.items() if k != 'notes'}))
    for note in rep['notes']:
        print('NOTE ' + note)
    if a.dry_run:
        return
    out = publish(a, result, new_rows)
    print(f"published {out['people']} people; renamed {len(out['renamed'])}; backup {out['backup']}")
    for row in out['orphaned']:
        print('WARNING decision has no matching contact: ' + ' '.join(row))
    try:  # people you message and are linked to a network but nobody watches: ask, never watch on your behalf
        import watch_candidates
        watch_candidates.main(['--data', str(a.data), '--new', *[x for n in a.self_name for x in ('--self-name', n)]])
    except Exception as exc:
        print(f'WARNING watch candidates could not be checked: {type(exc).__name__}: {exc}')


if __name__ == '__main__':
    main()
