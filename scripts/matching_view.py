"""Owner-only Last Watch identity review, backed by the daily graph's overrides."""
import argparse
import base64
import hashlib
from contextlib import closing
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
import json
from html import escape as e
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import re
import secrets
import sqlite3
import threading
from urllib.parse import parse_qs, quote, urlsplit

import connected
import corrections
import discovery
import dismissals
import snoozes
import watch_candidates
import reading_edition
import relationship_extract as beeper
import refresh_now
import settings
import settings_view
import graph_store as g
from watchlist import account_key
from network_names import network_name, network_mark
from refresh import take_lock, drop_lock

PATH = '/matching'
DISMISS = PATH + '/dismiss'  # called by the dashboard page on the same origin
DISMISS_PATHS = (DISMISS, '/dismiss')  # tailscale serve strips its /matching mount, as it does for '/'
REFRESH = PATH + '/refresh'  # the dashboard's Refresh now button
REFRESH_PATHS = (REFRESH, '/refresh')
SNOOZE = PATH + '/snooze'
SNOOZE_PATHS = (SNOOZE, '/snooze')
ROOT = Path(__file__).resolve().parents[1]
VIEWS = ('suggested','watch','unconnected','pending','confirm','reject','names','settings','dismissed')


DISMISS_SCROLL_SCRIPT = """(() => {
  const key = 'last-watch-matching-dismiss-scroll';
  document.addEventListener('submit', event => {
    const button = event.submitter;
    const target = event.target.elements.namedItem('return_to');
    if (!target || !button || button.value !== 'dismiss_person') return;
    try {
      sessionStorage.setItem(key, JSON.stringify({
        target: target.value, top: button.getBoundingClientRect().top
      }));
    } catch {} // The redirect still has an anchor when browser storage is unavailable.
  });
  window.addEventListener('pageshow', () => {
    let saved;
    try {
      saved = JSON.parse(sessionStorage.getItem(key));
      sessionStorage.removeItem(key);
    } catch {
      return;
    }
    if (!saved || !Number.isFinite(saved.top)
        || new URLSearchParams(location.search).get('saved') !== '1'
        || location.hash !== '#' + encodeURIComponent(saved.target)) return;
    const button = document.getElementById(saved.target)?.querySelector('button[value="dismiss_person"]');
    if (!button) return;
    requestAnimationFrame(() => {
      window.scrollBy(0, button.getBoundingClientRect().top - saved.top);
      button.focus({preventScroll: true});
    });
  });
})();"""
DISMISS_SCROLL_HASH = base64.b64encode(hashlib.sha256(DISMISS_SCROLL_SCRIPT.encode()).digest()).decode()


EVIDENCE = {
    'name_fuzzy': 'One spelling edit; all other name tokens match. Not identity proof.',
    'name_1to1': 'Same full name as one of your contacts, and this account has posts on your dashboard. Not identity proof.',
    'name_alias': 'Known nickname of one of your contacts, other name parts identical, and this account has posts on your dashboard. Not identity proof.',
}


def active_accounts(history):
    """(platform, actor) of every post kept on the dashboard; empty before the first pilot run."""
    if not history.is_file():
        return set()
    with closing(sqlite3.connect(history.resolve().as_uri() + '?mode=ro', uri=True)) as db:
        return set(db.execute('SELECT DISTINCT platform, actor FROM history'))


def recent_post_snippets(history):
    """Latest saved nonblank post for each dashboard account."""
    if not history.is_file():
        return {}
    with closing(sqlite3.connect(history.resolve().as_uri() + '?mode=ro', uri=True)) as db:
        return {(platform, actor): text for platform, actor, text in db.execute(
            """SELECT platform, actor, text FROM (
                SELECT platform, actor, substr(trim(text), 1, 281) AS text,
                    row_number() OVER (PARTITION BY platform, actor ORDER BY at DESC, url) AS position
                FROM history WHERE trim(text) <> ''
            ) WHERE position = 1""")}


def network_status(platform, relations):
    labels = {'connection': 'Already connected', 'friend': 'Already friends',
              'following': 'You follow this account', 'follower': 'Follows you',
              'mutual': 'Mutual follow'}
    seen = set((relations or '').split(','))
    return ' · '.join([network_name(platform), *(label for relation, label in labels.items() if relation in seen)])


def profile_snippet(text, label):
    text = ' '.join(text.split())
    if not text:
        return ''
    excerpt = text[:280].rstrip() + ('…' if len(text) > 280 else '')
    return f'<p class="muted"><strong>{label}</strong><br>{e(excerpt)}</p>'


def is_active(link, active):
    platform, account = link
    return (platform, account_key(platform, account)) in active


def rows(db, active=frozenset()):
    """Pairs to review: one-edit spellings always, and name-only matches whose account has posts on the dashboard."""
    named = json.dumps([[p, a] for p, a in db.execute("SELECT DISTINCT platform, account FROM link WHERE tier IN ('name_1to1','name_alias')")
                        if is_active((p, a), active)])
    return db.execute('''WITH pairs AS (
        SELECT l.platform,l.account,c.norm,'pending' decision,NULL display_name,l.tier
        FROM link l JOIN contact c ON c.id=l.contact_id WHERE l.tier='name_fuzzy'
        UNION SELECT l.platform,l.account,c.norm,'pending',NULL,l.tier
        FROM link l JOIN contact c ON c.id=l.contact_id
        JOIN json_each(?) j ON json_extract(j.value,'$[0]')=l.platform AND json_extract(j.value,'$[1]')=l.account
        WHERE l.tier IN ('name_1to1','name_alias')
        UNION SELECT platform,account,contact_norm,decision,display_name,'override' FROM identity_override
      ) SELECT p.platform,p.account,p.norm,p.decision,p.display_name,
        COALESCE(MIN(c.name),p.norm),COALESCE(MIN(s.name),p.account),
        GROUP_CONCAT(DISTINCT s.relation), MAX(s.collected_at), GROUP_CONCAT(DISTINCT c.source), p.tier
        FROM pairs p LEFT JOIN contact c ON c.norm=p.norm
        LEFT JOIN connection s ON s.platform=p.platform AND s.account=p.account
        GROUP BY p.platform,p.account,p.norm,p.decision,p.display_name,p.tier
        ORDER BY 1,6,2''', (named,)).fetchall()


def save(db, key, decision, display, active=frozenset()):
    display = display.strip()
    if decision not in ('confirm','reject','undo') or len(display) > 120 or any(ord(c)<32 for c in display):
        raise ValueError('Invalid decision or display name.')
    current = next((r for r in rows(db, active) if tuple(r[:3]) == key), None)
    if not current or (decision != 'undo' and not current[7]):
        raise ValueError('This pair is no longer available. Reload and try again.')
    if decision == 'confirm' and db.execute('''SELECT 1 FROM identity_override WHERE platform=? AND account=?
            AND contact_norm<>? AND decision='confirm' ''', key).fetchone():
        raise ValueError('This account is already confirmed for a different contact. Undo that decision first.')
    with db:
        if decision == 'undo':
            db.execute('DELETE FROM identity_override WHERE platform=? AND account=? AND contact_norm=?', key)
            discovery.forget_discovered(db, key[2], key[0], key[1])
        else:
            db.execute('INSERT OR REPLACE INTO identity_override VALUES (?,?,?,?,?)',
                       (*key, decision, display or None if decision == 'confirm' else None))
        g.crossref(db)


def names_section(db, token, fixes):
    tok = f'<input type="hidden" name="token" value="{e(token)}">'
    listed = ''.join(f'<option value="{e(n)}">' for n in corrections.names(db))
    form = (f'<form method="post" action="{PATH}">{tok}<input type="hidden" name="view" value="names">'
            '<input type="hidden" name="action" value="correct">'
            '<p><label>Name as Last Watch shows it <input name="wrong" list="known-names" maxlength="120" required></label></p>'
            '<p><label>Correct name <input name="right" maxlength="120" required></label></p>'
            f'<datalist id="known-names">{listed}</datalist>'
            '<p><button>Save correction</button></p></form>')
    rows = ''.join(f'<article><dl><div><dt>Was</dt><dd>{e(shown)}</dd></div><div><dt>Now</dt><dd>{e(new)}</dd></div></dl>'
                   f'<p class="muted">{"Still in the graph under the old spelling." if live else "No source uses the old spelling now; kept in case a source restores it."}</p>'
                   f'<form method="post" action="{PATH}">{tok}<input type="hidden" name="view" value="names">'
                   f'<input type="hidden" name="action" value="remove"><input type="hidden" name="from" value="{e(old)}">'
                   '<button>Remove correction</button></form></article>' for old, new, live, shown in fixes)
    return ('<p>Fixed a spelling in Contacts? Save it here and every rebuild keeps it, even while Beeper still has the old spelling. '
            'Saving renames the contact now, keeps its confirmed matches, and updates the saved review. It never merges two people.</p>'
            + form + (rows or '<p>No corrections yet.</p>'))


def read_review(data):
    path = data / 'Review/relationship-review.json'
    return json.loads(path.read_text()) if path.is_file() else None


def matching_review(data, selections):
    """Hide excluded first contacts while the saved audit still contains them."""
    review = read_review(data)
    if review is None or not selections:
        return review
    excluded = beeper.beeper_exclusions(selections)

    def visible(person):
        source = person.get('first_contact_source')
        if not source or source in ('Calendar', 'Email'):
            return True
        return not excluded(source, beeper.beeper_service(source, source))

    return {**review, 'people': [person for person in review.get('people', []) if visible(person)]}


def save_person_dismissal(db, action, norm, review):
    if not norm or norm != g.norm(norm) or len(norm) > 240:
        raise ValueError('Invalid person.')
    with db:
        if action == 'dismiss_person':
            known = db.execute('SELECT 1 FROM contact WHERE norm=?', (norm,)).fetchone()
            if not known and not any(g.norm(p['name']) == norm for p in (review or {}).get('people', [])):
                raise ValueError('This person is no longer available.')
            db.execute('INSERT OR IGNORE INTO matching_dismissal VALUES (?)', (norm,))
        else:
            db.execute('DELETE FROM matching_dismissal WHERE contact_norm=?', (norm,))


def person_form(norm, token, view, restore=False, return_to=""):
    action, label = ('restore_person', 'Restore person') if restore else ('dismiss_person', 'Dismiss person')
    fields = ''.join(f'<input type="hidden" name="{key}" value="{e(value)}">'
                     for key, value in (('token', token), ('view', view), ('contact', norm)))
    if return_to:
        fields += f'<input type="hidden" name="return_to" value="{e(return_to)}">'
    return f'<form method="post" action="{PATH}">{fields}<button name="action" value="{action}">{label}</button></form>'


def unconnected_people(db, data, self_names, review=None):
    """Ranked people with no connection on any network, newest first contact first; None before the first relationship audit."""
    if review is None:
        review = read_review(data)
    if review is None:
        return None
    decisions = data / 'Pilot/watch-decisions.json'
    return connected.not_connected(db, review, json.loads(decisions.read_text()) if decisions.is_file() else {}, self_names)


def suggestion_card(s, token, view):
    url = discovery.profile_url(s['platform'], s['account'])
    handle = f'@{s["handle"]}' if not s['handle'].startswith('@') else s['handle']
    link = f'<a href="{e(url)}" target="_blank" rel="noopener noreferrer">{e(handle)} ↗</a>' if url else e(handle)
    hidden = ''.join(f'<input type="hidden" name="{k}" value="{e(v)}">' for k, v in
                     (('token',token),('action','suggest'),('platform',s['platform']),('account',s['account']),
                      ('contact',s['contact_norm']),('view',view)))
    bio = profile_snippet(s['bio'], 'Profile bio')
    return (f'<article><small><span role="img" aria-label="{e(network_status(s['platform'], s.get('relations')))}" title="{e(network_status(s['platform'], s.get('relations')))}">{network_mark(s['platform'])}</span> · {link}</small>'
            f'<dl><div><dt>Profile name</dt><dd>{e(s["display_name"] or s["handle"])}</dd></div></dl>{bio}'
            f'<p class="muted">{e(s["evidence"])}</p>'
            f'<form method="post" action="{PATH}">{hidden}<div><button name="decision" value="confirm">Confirm and watch</button> '
            '<button name="decision" value="reject">Not them</button></div></form></article>')


def watch_section(token, found, review):
    """People you message and are linked to a network but are not watching: you decide, nothing is watched for you."""
    if found is None:
        return '<p>No people list yet. It appears after the first weekly relationship audit.</p>'
    out = []
    for c in found:
        links = ' · '.join((f'<a href="{e(url)}" target="_blank" rel="noopener noreferrer">{e(network_name(p))} ↗</a>' if (url := discovery.profile_url(p, a)) else e(network_name(p)))
                           for p, a in c['accounts'])
        hidden = ''.join(f'<input type="hidden" name="{k}" value="{e(v)}">' for k, v in
                         (('token', token), ('action', 'watch_decide'), ('contact', c['norm']), ('view', 'watch')))
        note = ' · already suggested by the audit' if c['already_suggested'] else ''
        split = f' · messages split across {c["records"]} records' if c['records'] > 1 else ''
        out.append(f'<article id="watch-{e(c["id"])}"><h3>{e(c["name"])}</h3>'
                   f'<p class="muted">{c["direct_months"]} months of messages both ways · last {e(c["last_contact"])}{split}{note}</p>'
                   f'<p>{links}</p>'
                   f'<form method="post" action="{PATH}">{hidden}<div><button name="decision" value="watch">Watch</button> '
                   '<button name="decision" value="later">Not now</button> <button name="decision" value="skip">Never</button></div></form></article>')
    return ('<p class="muted">Same-name records can be different people. Nothing is watched until you choose Watch. Not now asks again after the number of days chosen under Settings; Never does not ask again.</p>'
            + (''.join(out) or '<p>No candidates.</p>'))


def contact_context(person):
    day = person.get('first_contact')
    if not day:
        return ''
    source = person.get('first_contact_source')
    if source == 'Beeper':
        return f'<p class="muted">First recorded contact {e(day)} · Messaging service unavailable</p>'
    via = f' via {e(source)}' if source else ' · Source unavailable'
    if source == 'Facebook Messenger':
        via += ' ' + network_mark(source)
    if source == 'Email':
        accounts = person.get('first_contact_mailboxes') or []
        via += ' · ' + (e(', '.join(accounts)) if accounts else 'Mailbox unavailable')
    return f'<p class="muted">First recorded contact {e(day)}{via}</p>'


def contact_name(name, person):
    email_name = person.get('email_name')
    if email_name and g.norm(email_name) != g.norm(name):
        return f'{e(email_name)} <small>({e(name)})</small>'
    return e(email_name or name)


def suggestions_section(db, token, suggestions, contacts, view='suggested'):
    names = {n: c for n, c in db.execute("SELECT norm, MIN(name) FROM contact GROUP BY norm")}
    by_person = {}
    for s in suggestions:
        by_person.setdefault(s['contact_norm'], []).append(s)
    cards = []
    for norm, found in by_person.items():
        person = contacts.get(norm, {})
        name = contact_name(names.get(norm, norm), person)
        accounts = ''.join(suggestion_card(s, token, view) for s in found)
        cards.append(f'<section><h3>{name}</h3>{contact_context(person)}'
                     f'{person_form(norm, token, view)}{accounts}</section>')
    return ''.join(cards) or '<p>No suggested accounts.</p>'


def not_connected_section(token, people, suggestions, contacts):
    if people is None:
        return '<p>No people list yet. It appears after the first weekly relationship audit.</p>'
    by_person = {}
    for s in suggestions:
        by_person.setdefault(s['contact_norm'], []).append(s)
    out = []
    for i, p in enumerate(people):
        neighbor = people[i + 1] if i + 1 < len(people) else people[i - 1] if i else None
        return_to = f'person-{neighbor["id"]}' if neighbor else ''
        found = by_person.get(p['norm'])
        body = ''.join(suggestion_card(s, token, 'unconnected') for s in found) if found else '<p class="muted">Nothing found yet.</p>'
        person = contacts.get(p['norm'], p)
        name = contact_name(p['name'], person)
        out.append(f'<section id="person-{e(p["id"])}"><h3>{name}</h3>{contact_context(person)}'
                   f'{person_form(p["norm"], token, "unconnected", return_to=return_to)}{body}</section>')
    return ''.join(out) or '<p>Everyone you talk to is connected somewhere.</p>'


def matching_filter(db, review, dismissed):
    eligible = None if review is None else connected.matching_norms(db, review)
    return lambda norm: norm not in dismissed and (eligible is None or norm in eligible)


def page(db, token='', section='pending', saved=False, active=frozenset(), people=None, settings_html='', warning='', look=('classic', '1'), review=None, snippets=None, candidates=None):
    """One Matching view, wearing `look` = (edition, text size) from reading_edition.prefs."""
    contacts = {}
    ambiguous = set()
    for person in (review or {}).get('people', []):
        norm = g.norm(person['name'])
        if norm in contacts:
            ambiguous.add(norm)
        contacts[norm] = person
    for norm in ambiguous:
        del contacts[norm]
    dismissed = connected.dismissed_norms(db)
    eligible = matching_filter(db, review, dismissed)
    relations = {(platform, account): value for platform, account, value in db.execute(
        'SELECT platform, account, GROUP_CONCAT(DISTINCT relation) FROM connection GROUP BY platform, account')}
    suggestions = [dict(s, relations=relations.get((s['platform'], s['account'])))
                   for s in discovery.pending(db) if eligible(s['contact_norm'])]
    bios = {(platform, account): bio for platform, account, bio in db.execute(
        "SELECT platform, account, MIN(bio) FROM suggestion WHERE trim(bio) <> '' GROUP BY platform, account")}
    snippets = snippets or {}
    records = [r for r in rows(db, active) if r[3] != 'pending' or eligible(r[2])]
    fixes = corrections.listing(db)
    tabs = [('pending','Needs review'),('confirm','Confirmed'),('reject','Not a match')]
    tab = lambda k, label: f'<a href="{PATH}?view={k}"'+(' aria-current="page"' if k==section else '')+f'>{label}</a>'
    nav = (tab('suggested', f'Suggested accounts ({len(suggestions)})') + ' '
           + tab('watch', f'Watch candidates ({len(candidates) if candidates is not None else 0})') + ' '
           + tab('unconnected', f'Not yet connected ({len(people) if people is not None else 0})') + ' '
           + ' '.join(tab(k, f'{label} ({sum(r[3]==k for r in records)})') for k,label in tabs))
    nav += ' ' + tab('dismissed', f'Dismissed people ({len(dismissed)})')
    nav += f' <a href="{PATH}?view=names"'+(' aria-current="page"' if section=='names' else '')+f'>Name corrections ({len(fixes)})</a>'
    nav += f' <a href="{PATH}?view=settings"'+(' aria-current="page"' if section=='settings' else '')+'>Settings</a>'
    cards = []
    for site, account, norm, decision, display, contact, social, relation, observed, sources, tier in records:
        if decision != section:
            continue
        url = discovery.profile_url(site, account)
        link = f'<a href="{e(url)}" target="_blank" rel="noopener noreferrer">{e(social)} ↗</a>' if url else e(social)
        hidden = ''.join(f'<input type="hidden" name="{k}" value="{e(v)}">' for k,v in
                         zip(('token','platform','account','contact','view'),(token,site,account,norm,section)))
        actions = ('<button name="decision" value="confirm">Confirm match</button> <button name="decision" value="reject">Not the same person</button>'
                   if section=='pending' else '<button name="decision" value="undo">Undo decision</button>')
        name = (f'<label>Display name (optional) <input name="display" maxlength="120" value="{e(display or "")}" placeholder="{e(contact)}"></label>'
                if section=='pending' else f'<p>Display name: {e(display or contact)}</p>')
        evidence = EVIDENCE.get(tier, '') if section=='pending' else 'Saved decision.'
        bio = profile_snippet(bios.get((site, account), ''), 'Profile bio')
        post = profile_snippet(snippets.get((site, account_key(site, account)), ''), 'Recent post')
        cards.append(f'<article><small>{e(network_status(site, relation))}</small><dl>'
                     f'<div><dt>Your contact</dt><dd>{contact_name(contact, contacts.get(norm, {}))}</dd></div><div><dt>Social profile</dt><dd>{link}</dd></div></dl>'
                     f'{bio or post}{contact_context(contacts.get(norm, {}))}'
                     f'<p class="muted">{e(evidence)}<br>Contact source: {e(sources or "not in current graph")} · Social snapshot: {e((observed or "unknown")[:10])}</p>'
                     f'<form method="post" action="{PATH}">{hidden}{name}<div>{actions}</div></form>'
                     f'{person_form(norm, token, section) if section == "pending" else ""}</article>')
    notice = ('<p role="status">Saved.</p>' if saved else '') + (f'<p class="error" role="alert">{e(warning)}</p>' if warning else '')
    content = ''.join(cards) or '<p>No pairs in this view.</p>'
    if section == 'names':
        content = names_section(db, token, fixes)
    elif section == 'suggested':
        content = suggestions_section(db, token, suggestions, contacts)
    elif section == 'watch':
        content = watch_section(token, candidates, review)
    elif section == 'unconnected':
        content = not_connected_section(token, people, suggestions, contacts)
    elif section == 'dismissed':
        names = dict(db.execute('SELECT norm, MIN(name) FROM contact GROUP BY norm'))
        content = ''.join(f'<article><h3>{e(contacts.get(norm, {}).get("name") or names.get(norm, norm))}</h3>'
                          f'{person_form(norm, token, section, restore=True)}</article>'
                          for norm in sorted(dismissed)) or '<p>No dismissed people.</p>'
    elif section == 'settings':
        content = settings_html
    scroll_script = f'<script>{DISMISS_SCROLL_SCRIPT}</script>' if section == 'unconnected' else ''
    html_class, body_class = reading_edition.classes(*look)
    return f'''<!doctype html><html lang="en" class="{html_class}"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Matching · Last Watch</title><style>{reading_edition.STYLE}
:root{{color-scheme:light dark}}body{{font:1rem system-ui;max-width:54rem;margin:2rem auto;padding:0 1rem;line-height:1.55}}a{{color:LinkText}}nav{{display:flex;flex-wrap:wrap;gap:.8rem}}[aria-current]{{font-weight:bold}}article{{border:1px solid GrayText;border-radius:.55rem;margin:1rem 0;padding:1rem}}dl{{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,12rem),1fr));gap:.8rem}}dt,small,.muted{{color:GrayText}}dd{{margin:0;font-size:1.15rem;font-weight:600}}form div{{margin-top:.55rem}}input,button{{font:inherit;padding:.35rem .65rem;margin:.15rem}}input{{max-width:90%}}{settings_view.STYLE}.paper-edition main article:nth-of-type(n),.paper-edition fieldset{{padding:1rem;border:1px solid var(--rule);border-radius:2px;max-width:none}}.paper-edition small,.paper-edition dt,.paper-edition .muted,.paper-edition label,.paper-edition legend,.paper-edition table,.paper-edition form{{font-family:system-ui}}.paper-edition input:not([type=checkbox]):not([type=radio]),.paper-edition textarea,.paper-edition select{{background:transparent;color:var(--ink);border:1px solid var(--rule);border-radius:2px}}.paper-edition td,.paper-edition th{{border-color:var(--rule)}}
</style><body class="{body_class}"><main>{reading_edition.nav(*look, keep=f'view={section}')}<p><a href="/">← Last Watch feed</a></p><h1>Matching</h1><p>Review suggested accounts, spelling matches and names here. Confirming a suggested account also adds the person to Watch.</p>
<nav aria-label="Matching status">{nav}</nav>{notice}{content}</main>{scroll_script}</body></html>'''


def handler(graph, lock, owner, origin, self_names=frozenset(), refresh_command=None):
    """self_names given on the command line win; otherwise they are read from Settings at each request.
    refresh_command, given only on the command line, is what the dashboard's Refresh now button starts."""
    token = secrets.token_urlsafe(32)
    data = graph.parent
    history = graph.parent / 'Pilot/history.sqlite3'
    decisions_path = graph.parent / 'Pilot/watch-decisions.json'
    started = {'proc': None, 'at': None}  # the refresh this listener started, until it exits
    starting = threading.Lock()

    def refresh_state():
        proc = started['proc']
        return {'configured': bool(refresh_command), 'token': token,
                **refresh_now.status(data, proc is not None and proc.poll() is None, started['at'])}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def respond(self, status, body='', location=None, kind='text/html; charset=utf-8', cookies=(), dismiss_scroll=False):
            data = body.encode()
            self.send_response(status)
            self.send_header('Content-Type',kind)
            for cookie in cookies:
                self.send_header('Set-Cookie', cookie)
            self.send_header('Cache-Control','private, no-store')
            policy = "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'"
            if dismiss_scroll:
                policy += f"; script-src 'sha256-{DISMISS_SCROLL_HASH}'"
            self.send_header('Content-Security-Policy', policy)
            self.send_header('X-Content-Type-Options','nosniff')
            self.send_header('Referrer-Policy','same-origin')
            self.send_header('Content-Length',str(len(data)))
            if location:
                self.send_header('Location', location)
            self.end_headers()
            if self.command != 'HEAD':
                self.wfile.write(data)

        def allowed(self):
            if self.headers.get_all('Tailscale-User-Login') != [owner]:
                self.respond(403, 'Sign in to Tailscale as the Last Watch owner.')
                return False
            if urlsplit(self.path).path not in (PATH, PATH+'/', '/', *DISMISS_PATHS, *REFRESH_PATHS, *SNOOZE_PATHS):
                self.respond(404, 'Not found.')
                return False
            return True

        def answer(self, status, **body):
            self.respond(status, json.dumps(body), kind='application/json')

        def read_history(self, read, what):
            """Answer read(db) from the history database, read-only; no database yet means nothing saved yet."""
            try:
                with closing(sqlite3.connect(history.resolve().as_uri()+'?mode=ro', uri=True)) as db:
                    return read(db)
            except sqlite3.OperationalError:
                if history.exists():
                    self.answer(503, error=f'Could not read {what}.')
                    return None
                with closing(sqlite3.connect(':memory:')) as db:
                    return read(db)

        def dismissed_list(self):
            rows = self.read_history(dismissals.listed, 'dismissed posts')
            if rows is not None:
                try:
                    with closing(sqlite3.connect(graph.resolve().as_uri() + '?mode=ro', uri=True)) as db:
                        people = sorted(connected.dismissed_norms(db))
                except sqlite3.Error:
                    return self.answer(503, error='Could not read dismissed people.')
                self.answer(200, token=token, dismissed=[list(key) for key in rows], people=people, **self.watch_status())

        def watch_status(self):
            """Current decisions for candidate cards in the last published dashboard."""
            try:
                names, exclusions, _, later_days = self.matching_settings()
                review = matching_review(data, exclusions)
                decided = json.loads(decisions_path.read_text()) if decisions_path.is_file() else {}
                with closing(sqlite3.connect(graph.resolve().as_uri() + '?mode=ro', uri=True)) as db:
                    watchable = [c['norm'] for c in watch_candidates.candidates(db, review or {}, decided, names, later_days=later_days)]
                watched = sorted({g.norm(p['name']) for p in (review or {}).get('people', [])
                                  if decided.get(p['id']) == 'watch'})
                return {'watchable': watchable, 'watched': watched}
            except (OSError, ValueError, sqlite3.Error):
                return {'watchable': None}

        def snoozed_list(self):
            rows = self.read_history(lambda db: snoozes.active(db, datetime.now(timezone.utc)), 'snoozed people')
            if rows is not None:
                self.answer(200, token=token, snoozed=[list(row) for row in rows.items()])

        def form(self, actions, limit=4096):
            """The posted form as a dict of single values, or None after answering 400/403. Checks the token and action."""
            try:
                size = int(self.headers.get('Content-Length',''))
                if not 0 < size <= limit:
                    raise ValueError()
                data = {k: v[0] for k, v in parse_qs(self.rfile.read(size).decode(), max_num_fields=8).items() if len(v) == 1}
            except ValueError:
                self.answer(400, error='Invalid request.')
                return None
            if not secrets.compare_digest(data.get('token',''), token):
                self.answer(403, error='Reload the page, then try again.')
                return None
            if data.get('action') not in actions:
                self.answer(400, error='Invalid request.')
                return None
            return data

        def save(self, write):
            """Run write(db) on the history database while no refresh runs; answers the error, or returns write's result."""
            if not take_lock(lock):
                return self.answer(409, error='A refresh is running. Try again in a few minutes.')
            try:
                new = not history.exists()
                with closing(sqlite3.connect(history)) as db:
                    if new:
                        history.chmod(0o600)
                    return {'ok': True, **(write(db) or {})}
            except ValueError:
                self.answer(400, error='Invalid request.')
            except sqlite3.Error:
                self.answer(503, error='Could not save. Try again.')
            finally:
                drop_lock(lock)

        def dismiss_contact(self, action, norm):
            if not take_lock(lock):
                return self.answer(409, error='A refresh is running. Try again in a few minutes.')
            try:
                with closing(g.connect(graph)) as db:
                    save_person_dismissal(db, action, norm, read_review(graph.parent))
            except ValueError as exc:
                return self.answer(400, error=str(exc))
            except sqlite3.Error:
                return self.answer(503, error='Could not save. Try again.')
            finally:
                drop_lock(lock)
            return self.answer(200, ok=True)

        def watch(self, action, norm, decision):
            """Record or take back one Watch / Not now / Never choice made on the dashboard."""
            if not take_lock(lock):
                return self.answer(409, error='A refresh is running. Try again in a few minutes.')
            try:
                _, exclusions, _, later_days = self.matching_settings()
                review = matching_review(data, exclusions) or {}
                if action == 'watch_undo':
                    watch_candidates.undo(decisions_path, review, norm, decision)
                else:
                    with closing(g.connect(graph)) as db:
                        watch_candidates.apply(db, decisions_path, review, [norm], decision, later_days=later_days)
            except ValueError:
                return self.answer(409, error='That choice is out of date. Reload the page.')
            except (OSError, sqlite3.Error):
                return self.answer(503, error='Could not save. Try again.')
            finally:
                drop_lock(lock)
            return self.answer(200, ok=True)

        def dismiss(self):
            """POST from the dashboard: dismiss or restore one post, or a JSON list of [platform, url, name] posts at once."""
            data = self.form(('dismiss', 'restore', 'dismiss_person', 'restore_person', 'watch_decide', 'watch_undo'), limit=65536)
            if data is None:
                return
            if data['action'] in ('dismiss_person', 'restore_person'):
                return self.dismiss_contact(data['action'], data.get('contact', ''))
            if data['action'] in ('watch_decide', 'watch_undo'):
                return self.watch(data['action'], data.get('contact', ''), data.get('decision', ''))
            try:
                posts = json.loads(data['posts']) if 'posts' in data else [[data['platform'], data['url'], data.get('name','')]]
                if not (isinstance(posts, list) and 0 < len(posts) <= 200
                        and all(isinstance(p, list) and len(p) == 3 and all(isinstance(x, str) for x in p) for p in posts)):
                    raise ValueError()
            except (ValueError, KeyError):
                return self.answer(400, error='Invalid request.')
            now = datetime.now(timezone.utc)
            done = self.save(lambda db: dismissals.dismiss_many(db, posts, now) if data['action'] == 'dismiss'
                             else dismissals.restore_many(db, posts))
            if done:
                self.answer(200, **done)

        def snooze(self):
            """POST from the dashboard: snooze a person for 7, 14 or 30 days, or unsnooze them."""
            data = self.form(('snooze', 'unsnooze'))
            if data is None:
                return
            person = data.get('person', '')
            if data['action'] == 'snooze':
                try:
                    days = int(data.get('days', ''))
                except ValueError:
                    return self.answer(400, error='Invalid request.')
                now = datetime.now(timezone.utc)
                done = self.save(lambda db: {'until': snoozes.snooze(db, person, data.get('name', ''), days, now)})
            else:
                done = self.save(lambda db: snoozes.unsnooze(db, person))
            if done:
                self.answer(200, **done)

        def refresh(self):
            """POST from the dashboard: start the configured refresh unless one is running."""
            try:
                size = int(self.headers.get('Content-Length',''))
                if not 0 < size <= 4096:
                    raise ValueError()
                data_ = {k: v[0] for k, v in parse_qs(self.rfile.read(size).decode(), max_num_fields=4).items() if len(v) == 1}
            except ValueError:
                return self.answer(400, error='Invalid request.')
            if not secrets.compare_digest(data_.get('token',''), token):
                return self.answer(403, error='Reload the page, then try again.')
            if not refresh_command:
                return self.answer(404, error='Refresh now is not set up on this listener.')
            with starting:
                if refresh_state()['running']:
                    return self.answer(409, error='A refresh is already running.')
                try:
                    proc = refresh_now.start(refresh_command, data, ROOT)
                except OSError as exc:
                    return self.answer(503, error=f'Could not start the refresh: {exc.strerror or exc}')
                started.update(proc=proc, at=datetime.now(timezone.utc).isoformat(timespec='seconds'))
                threading.Thread(target=proc.wait, daemon=True).start()  # reap it when it exits
                self.answer(202, **{k: v for k, v in refresh_state().items() if k != 'token'})

        def do_GET(self):
            if not self.allowed():
                return
            if urlsplit(self.path).path in DISMISS_PATHS:
                return self.dismissed_list()
            if urlsplit(self.path).path in SNOOZE_PATHS:
                return self.snoozed_list()
            if urlsplit(self.path).path in REFRESH_PATHS:
                return self.answer(200, **refresh_state())
            q = parse_qs(urlsplit(self.path).query)
            section = q.get('view',['suggested'])[0]
            if section not in VIEWS:
                section = 'suggested'
            self.show(section, saved=q.get('saved')==['1'], query=q)

        def matching_settings(self):
            try:
                values = settings.load(data)
                return self_names or frozenset(values['self_names']), values['beeper_exclusions'], '', values['not_now_days']
            except settings.SettingsError:
                return self_names, (), 'The settings file is invalid. Fix it under Settings.', watch_candidates.LATER_DAYS

        def show(self, section, status=200, saved=False, settings_html=None, query=None):
            # The look picked on the feed (cookies), or here through the switch's links (query), which is remembered.
            edition, size, cookies = reading_edition.prefs(self.headers.get('Cookie'), query or {})
            if section == 'settings' and settings_html is None:
                texts, errors = settings_view.current_texts(data)
                settings_html = settings_view.form(texts, errors, token, PATH) + self.recent()
            names, exclusions, warning, later_days = self.matching_settings()
            with closing(sqlite3.connect(graph.resolve().as_uri()+'?mode=ro', uri=True)) as db:
                review = matching_review(data, exclusions)
                people = unconnected_people(db, data, names, review)
                snippets = recent_post_snippets(history) if section == 'pending' else None
                decided = json.loads(decisions_path.read_text()) if decisions_path.is_file() else {}
                found = watch_candidates.candidates(db, review, decided, names, later_days=later_days) if review is not None else None
                html = page(db, token, section, saved, active_accounts(history), people, settings_html or '',
                            warning, (edition, size), review, snippets, found)
                self.respond(status, html, cookies=cookies, dismiss_scroll=section == 'unconnected')

        def recent(self):
            try:
                zone = ZoneInfo(settings.load(data)['display_timezone'])
            except settings.SettingsError:
                zone = timezone.utc
            return settings_view.recent(settings.history(data), token, PATH, zone)

        def settings_post(self, form):
            action = form['action']
            if action == 'settings_undo':
                try:
                    settings.undo(data, datetime.now(timezone.utc))
                except settings.SettingsError as exc:
                    return self.respond(409, e(f'The previous settings are no longer valid: {exc}'))
                except ValueError as exc:
                    return self.respond(409, e(str(exc)))
                return self.respond(303, location=f'{PATH}?saved=1&view=settings')
            if action == 'settings_save':
                try:
                    values = json.loads(form['values'])
                except (KeyError, ValueError):
                    return self.respond(400, 'Invalid form.')
                if form.get('base') != settings.version(data):
                    return self.respond(409, 'Settings changed meanwhile; review again.')
                try:
                    settings.save(data, values, datetime.now(timezone.utc))
                except settings.SettingsError as exc:
                    texts = {k: settings.to_text(f, values[k]) if k in values else '' for k, f in settings.FIELDS.items()}
                    return self.show('settings', 400, settings_html=settings_view.form(texts, exc.errors, token, PATH))
                return self.respond(303, location=f'{PATH}?saved=1&view=settings')
            texts = {k: form.get(k, '') for k in settings.FIELDS}
            values, errors = settings_view.parse(form)
            if errors:
                return self.show('settings', 400, settings_html=settings_view.form(texts, errors, token, PATH))
            try:
                current = settings.load(data)
            except settings.SettingsError:
                current = {k: None for k in settings.FIELDS}
            changes = {k: [current[k], values[k]] for k in settings.FIELDS if current[k] != values[k]}
            if not changes:
                return self.show('settings', settings_html=settings_view.form(texts, {}, token, PATH, '<p role="status">Nothing changed.</p>') + self.recent())
            self.show('settings', settings_html=settings_view.review(changes, values, settings.version(data), token, PATH))

        do_HEAD = do_GET

        def do_POST(self):
            if not self.allowed():
                return
            if self.headers.get_all('Origin') != [origin] or self.headers.get_content_type() != 'application/x-www-form-urlencoded':
                return self.respond(403,'Invalid form origin.')
            if urlsplit(self.path).path in DISMISS_PATHS:
                return self.dismiss()
            if urlsplit(self.path).path in SNOOZE_PATHS:
                return self.snooze()
            if urlsplit(self.path).path in REFRESH_PATHS:
                return self.refresh()
            try:
                size = int(self.headers.get('Content-Length',''))
                if not 0 < size <= 65536:
                    raise ValueError()
                data = parse_qs(self.rfile.read(size).decode(), max_num_fields=512, keep_blank_values=True)
                action = data.get('action', [''])[0]
                repeated = settings_view.CHECKBOX_LISTS if action == 'settings_review' else frozenset()
                if (any(len(values) != 1 for key, values in data.items() if key not in repeated)
                        or not secrets.compare_digest(data.get('token', [''])[0], token)):
                    return self.respond(403,'Reload the page before saving.')
                if action in settings_view.ACTIONS:
                    return self.settings_post({key: '\n'.join(values) if key in repeated else values[0]
                                               for key, values in data.items()})
                if size > 4096 or len(data) > 10:
                    raise ValueError()
                data = {k: v for k, v in data.items() if v != ['']}  # other forms never relied on blank fields
                if action == 'watch_decide':
                    person_norm = data['contact'][0]
                    decision = data['decision'][0]
                    if person_norm != g.norm(person_norm) or len(person_norm) > 240 or decision not in watch_candidates.DECIDED:
                        raise ValueError()
                elif action in ('dismiss_person', 'restore_person'):
                    person_norm = data['contact'][0]
                    if person_norm != g.norm(person_norm) or len(person_norm) > 240:
                        raise ValueError()
                elif action in ('correct','remove'):
                    key = None
                    decision = ''
                else:
                    key = tuple(data[k][0] for k in ('platform','account','contact'))
                    decision = data['decision'][0]
                    if action == 'suggest' and decision not in ('confirm','reject'):
                        raise ValueError()
            except (ValueError,KeyError):
                return self.respond(400,'Invalid form.')
            if not take_lock(lock):
                return self.respond(409,'A refresh is in progress. Wait for it to finish, then return and retry.')
            try:
                with closing(g.connect(graph)) as db:
                    if action == 'watch_decide':
                        watch_candidates.apply(db, decisions_path, matching_review(graph.parent, self.matching_settings()[1]), [person_norm], decision,
                                               later_days=self.matching_settings()[3])
                    elif action in ('dismiss_person', 'restore_person'):
                        save_person_dismissal(db, action, person_norm, read_review(graph.parent))
                    elif action == 'correct':
                        corrections.apply(db,data['wrong'][0],data['right'][0],corrections.review_path(graph))
                    elif action == 'remove':
                        corrections.remove(db,data['from'][0])
                    elif decision != 'undo' and not matching_filter(
                            db, matching_review(graph.parent, self.matching_settings()[1]), connected.dismissed_norms(db))(key[2]):
                        raise ValueError('This person is no longer eligible for matching.')
                    elif action == 'suggest':
                        if decision == 'confirm':
                            discovery.confirm(db,decisions_path,key[2],key[0],key[1])
                        else:
                            discovery.reject(db,key[2],key[0],key[1])
                    else:
                        save(db,key,decision,data.get('display',[''])[0],active_accounts(history))
            except KeyError:
                return self.respond(400,'Invalid form.')
            except ValueError as exc:
                return self.respond(409,e(str(exc)))
            except sqlite3.Error:
                return self.respond(503,'Could not save the decision. Retry from Matching.')
            finally:
                drop_lock(lock)
            section = data.get('view',['pending'])[0]
            section = section if section in ('suggested', 'watch', 'unconnected', 'confirm', 'reject', 'dismissed') else 'pending'
            target = data.get('return_to', [''])[0]
            fragment = '#' + quote(target, safe='') if section == 'unconnected' and action == 'dismiss_person' and target.startswith('person-') else ''
            self.respond(303, location=f'{PATH}?saved=1&view={section}{fragment}')

    return Handler


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--data', type=Path, required=True)
    p.add_argument('--owner', required=True)
    p.add_argument('--origin', required=True)
    p.add_argument('--port', type=int, default=9169)
    p.add_argument('--self-name', action='append', default=[], help='your own name; never listed as not connected (repeatable)')
    p.add_argument('--refresh-command', help="command the dashboard's Refresh now button starts, e.g. a posts-only refresh; no button without it")
    a = p.parse_args()
    graph = a.data/'graph.db'
    with closing(g.connect(graph)):
        pass
    with ThreadingHTTPServer(('127.0.0.1',a.port),handler(graph,a.data/'Pilot/refresh.lock',a.owner,a.origin,frozenset(a.self_name),a.refresh_command)) as server:  # empty: from Settings
        print(f'Matching on {server.server_address}',flush=True)
        server.serve_forever()


if __name__ == '__main__':
    main()
