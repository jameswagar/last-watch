#!/usr/bin/env python3
"""Daily Last Watch email, sent as the last step of a refresh run.

It reads the result the run's pilot step just wrote (pilot --result) and never collects on its own, so the
email and the dashboard always describe the same run. No model or inbound mail processing."""
import argparse
from contextlib import closing
from datetime import datetime
from html import escape
import json
import os
from pathlib import Path
import shlex
import sqlite3
import subprocess
import sys
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from zoneinfo import ZoneInfo

from last_watch import stamp
from network_names import network_name
from pilot import coverage_summary, read_check_lines

PT = ZoneInfo('America/Los_Angeles')


def deliver_once(db, day, sender):
    db.execute('CREATE TABLE IF NOT EXISTS daily_mail (day TEXT PRIMARY KEY, message_id TEXT)')
    with db:
        acquired = db.execute('INSERT OR IGNORE INTO daily_mail VALUES (?, NULL)', (day,)).rowcount
    if not acquired:
        message_id, = db.execute('SELECT message_id FROM daily_mail WHERE day=?', (day,)).fetchone()
        if message_id is None:
            raise RuntimeError('Daily digest send pending; reconcile with the sent mailbox before retrying')
        return None
    message_id = sender()
    with db:
        db.execute('UPDATE daily_mail SET message_id=? WHERE day=?', (message_id, day))
    return message_id


def load_credential(env_file):
    # Read only the sender credential, not arbitrary shell commands or other settings.
    for line in env_file.read_text().splitlines():
        name, sep, raw = line.strip().removeprefix('export ').partition('=')
        if sep and name.strip() == 'AGENTMAIL_API_KEY':
            parts = shlex.split(raw, comments=True)
            if len(parts) == 1 and parts[0].startswith('am_'):
                os.environ['AGENTMAIL_API_KEY'] = parts[0]
                return
    raise RuntimeError('AgentMail credential not configured')


def load_result(path, since):
    """The pilot result of this run. An older file means the pilot step did not finish: refuse, never resend it."""
    result = json.loads(path.read_text())
    if stamp(result['generated_at']) < since:
        raise RuntimeError(f"Last Watch result {result['generated_at']} is older than this run ({since.isoformat()}); not sending")
    return result


def paper_link(url):
    """The dashboard link opening the paper edition, keeping any other query parameters."""
    parts = urlsplit(url)
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k != 'edition']
    query.append(('edition', 'paper'))
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))


def message(result, dashboard):
    lines = [f'Last Watch dashboard: {paper_link(dashboard)}', '', 'Important updates']
    if not result['items']:
        lines.append('No qualifying updates in the sources successfully checked.')
    for p in result['items']:
        flag = ' · matched by name only' if p.get('name_match') else ''
        lines += [f"- {p['name']}: {p['label']} ({network_name(p['platform'])}){flag}", f"  {p['url']}"]
    lines += ['', 'Trending among people you know']
    if result.get('trending'):
        lines.append('Discussion, not independently verified news.')
        for t in result['trending']:
            lines.append(f"- {t['topic']} ({t['people']} people)")
    else:
        lines.append(result['trending_status'])
    lines += ['', 'Source coverage']
    lines += [f"- {row['network']}: {row['status']}" for row in coverage_summary(result)]
    checks = read_check_lines(result)
    if checks:
        lines += ['', 'Read checks'] + [f'- {line}' for line in checks]
    new = result.get('newly_flagged') or []
    if new:
        lines += ['', f"{len(new)} new contact{'s' if len(new) != 1 else ''} you're not connected with yet: {', '.join(new)}"]
    lines += ['', 'Feeds and profiles are bounded samples. Older highlights stay on the dashboard.']
    return '\n'.join(lines)


def message_html(result, dashboard, style):
    """The same content as message(), in the house style of Hermes's other emails (style: FONT, CODE, STYLES from
    hermes_deps_release_watch, so the look is defined in one place). Every dynamic value is escaped; links are http(s) only."""
    S, a = style['STYLES'], f'style="{style["STYLES"]["a"]}"'
    muted = 'color:#5f6368;font-size:13px'
    link = lambda url, label: (f'<a href="{escape(url, quote=True)}" {a}>{escape(label)}</a>' if url.startswith(('https://', 'http://')) else escape(label))
    h2 = lambda t: f'<h2 style="{S["h2"]};font-size:19px;margin:26px 0 6px">{escape(t)}</h2>'
    out = [f'<div style="font-family:{style["FONT"]};font-size:15px;line-height:1.55;color:#202124;max-width:720px;margin:0 auto;padding:8px">',
           '<h1 style="font-size:24px;margin:0 0 6px">Last Watch daily digest</h1>',
           f'<p style="margin:0 0 14px">{link(paper_link(dashboard), "Open the dashboard")}</p>', h2('Important updates')]
    if not result['items']:
        out.append(f'<p style="{S["p"]}">No qualifying updates in the sources successfully checked.</p>')
    for p in result['items']:
        flag = f' <span style="{muted}">· matched by name only</span>' if p.get('name_match') else ''
        out.append(f'<p style="margin:0 0 12px"><b>{escape(p["name"])}</b>: {escape(p["label"])} '
                   f'<span style="{muted}">({escape(network_name(p["platform"]))})</span>{flag}<br>{link(p["url"], "Original post")}</p>')
    out.append(h2('Trending among people you know'))
    if result.get('trending'):
        out.append(f'<p style="{muted};margin:0 0 6px">Discussion, not independently verified news.</p><ul style="{S["ul"]}">'
                   + ''.join(f'<li style="{S["li"]}">{escape(t["topic"])} <span style="{muted}">({t["people"]} people)</span></li>' for t in result['trending']) + '</ul>')
    else:
        out.append(f'<p style="{S["p"]}">{escape(result["trending_status"])}</p>')
    rows = ''.join(f'<tr><td style="padding:3px 12px 3px 0;white-space:nowrap"><b>{escape(r["network"])}</b></td><td style="padding:3px 0">{escape(r["status"])}</td></tr>'
                   for r in coverage_summary(result))
    out.append(h2('Source coverage') + f'<table style="border-collapse:collapse;font-size:14px;margin:0 0 8px">{rows}</table>')
    checks = read_check_lines(result)
    if checks:
        out.append(h2('Read checks') + f'<ul style="{S["ul"]}">' + ''.join(f'<li style="{S["li"]}">{escape(c)}</li>' for c in checks) + '</ul>')
    new = result.get('newly_flagged') or []
    if new:
        out.append(f'<p style="{S["p"]}"><b>{len(new)} new contact{"s" if len(new) != 1 else ""}</b> you\'re not connected with yet: {escape(", ".join(new))}</p>')
    out.append(f'<p style="margin:24px 0 0;padding-top:12px;border-top:1px solid #dadce0;{muted}">Feeds and profiles are bounded samples. Older highlights stay on the dashboard.</p></div>')
    return ''.join(out)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--result', type=Path, required=True, help='Result file written by this run\'s pilot --result')
    ap.add_argument('--since', type=stamp, required=True, help='When this run started; an older result is refused')
    ap.add_argument('--to', required=True, help='Address the digest is sent to')
    ap.add_argument('--dashboard', required=True, help='Dashboard link printed at the top of the email')
    ap.add_argument('--dry-run', action='store_true', help='Verify the sender and print the email; send nothing')
    args = ap.parse_args()
    now = datetime.now(PT)
    if not args.dry_run and now.hour < 8:
        raise SystemExit('Refusing to send before 8 a.m. Pacific')
    os.umask(0o077)
    result = load_result(args.result, args.since)
    hermes = Path.home() / '.hermes'
    load_credential(hermes / '.env')
    sys.path.insert(0, str(hermes / 'scripts'))
    from hermes_deps_release_watch import AGENTMAIL, FONT, INBOX, STYLES, send_email

    day = now.date().isoformat()
    subject = 'Last Watch daily digest — ' + day
    text = message(result, args.dashboard)
    if args.dry_run:
        auth = subprocess.run([AGENTMAIL, 'inboxes', 'get', '--inbox-id', INBOX, '--format', 'json'],
                              check=True, capture_output=True, text=True, timeout=30)
        if json.loads(auth.stdout).get('inbox_id') != INBOX:
            raise RuntimeError('AgentMail inbox readback mismatch')
        message_html(result, args.dashboard, {'FONT': FONT, 'STYLES': STYLES})  # fail now, not at send time, if the HTML cannot be built
        print(f'DRY RUN: verified sender {INBOX}; no email sent. Recipient: {args.to}.\n\n{subject}\n\n{text}')
        return
    html = message_html(result, args.dashboard, {'FONT': FONT, 'STYLES': STYLES})
    data = Path.home() / 'Library/Application Support/Last Watch'
    with closing(sqlite3.connect(data / 'Pilot/daily-mail.sqlite3')) as db:
        mid = deliver_once(db, day, lambda: send_email(subject, html, text, f'last-watch-{day}', recipient=args.to))
    print(f'{day}: sent and verified {mid}' if mid else f'{day}: already delivered')


if __name__ == '__main__':
    main()
