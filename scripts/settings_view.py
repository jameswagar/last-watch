"""The Settings tab in Matching: form, review of changes, recent changes. HTML only; settings.py owns the values."""
from contextlib import closing
from datetime import datetime
from html import escape as e
import json
import sqlite3

import relationship_extract as beeper

import settings

ACTIONS = ('settings_review', 'settings_save', 'settings_undo')
LONG = settings.LISTS + ('channels', 'gmail')
STYLE = ('fieldset{border:1px solid GrayText;border-radius:.55rem;margin:1rem 0;padding:.5rem 1rem}'
         'fieldset label{display:block;margin:.8rem 0 .2rem;font-weight:600}fieldset small{display:block}'
         'textarea,select,fieldset input{font:inherit;width:100%;max-width:36rem;box-sizing:border-box}'
         '.error{color:#c00;font-weight:600}table{border-collapse:collapse}td,th{border-bottom:1px solid GrayText;padding:.35rem .6rem;text-align:left;vertical-align:top}')


def current_texts(data):
    """(texts, errors) for the form. An invalid file still shows what it holds, with every problem named."""
    try:
        values = settings.load(data)
        return {k: settings.to_text(f, values[k]) for k, f in settings.FIELDS.items()}, {}
    except settings.SettingsError as exc:
        try:
            raw = json.loads((data / 'Settings/settings.json').read_text(encoding='utf-8')).get('values', {})
        except (OSError, ValueError, AttributeError):
            raw = {}
        texts = {}
        for k, f in settings.FIELDS.items():
            try:
                texts[k] = settings.to_text(f, raw.get(k, f.default))
            except (TypeError, KeyError, AttributeError):
                texts[k] = json.dumps(raw.get(k))
        return texts, exc.errors


def parse(form):
    """Posted form fields -> (values, errors). errors maps a setting to why its text was refused."""
    values, errors = {}, {}
    for k, f in settings.FIELDS.items():
        try:
            values[k] = settings.from_text(f, form.get(k, ''))
        except ValueError as exc:
            errors[k] = str(exc)
    if not errors:
        try:
            values = settings.validate(values)
        except settings.SettingsError as exc:
            errors = exc.errors
    return values, errors


def _field(f, text, error):
    name = e(f.key)
    if f.kind == 'bool':
        control = (f'<select id="{name}" name="{name}">' + ''.join(
            f'<option value="{v}"{" selected" if text == v else ""}>{v.title()}</option>' for v in ('on', 'off')) + '</select>')
    elif f.kind in LONG:
        control = f'<textarea id="{name}" name="{name}" rows="{max(2, text.count(chr(10)) + 2)}">{e(text)}</textarea>'
    else:
        kind = 'number' if f.kind == 'int' else 'text'
        bounds = f' min="{f.lo}" max="{f.hi}"' if f.kind == 'int' else ''
        control = f'<input id="{name}" name="{name}" type="{kind}"{bounds} value="{e(text)}">'
    default = settings.display(f, f.default)
    why = f'<small class="error" id="{name}-error">{e(error)}</small>' if error else ''
    return (f'<label for="{name}">{e(f.label)}</label>{control}{why}'
            f'<small class="muted">{e(f.help)} Default: {e(default)}.</small>')


def form(texts, errors, token, path, notice=''):
    groups = []
    for group in settings.GROUPS:
        fields = ''.join(_field(f, texts[f.key], errors.get(f.key)) for f in settings.FIELDS.values() if f.group == group)
        body = f'<fieldset><legend>{e(group)}</legend>{fields}</fieldset>'
        groups.append(f'<details><summary>{e(group)}</summary>{body}</details>' if group == 'Sources (advanced)' else body)
    stray = ''.join(f'<li>{e(k)}: {e(v)}</li>' for k, v in errors.items() if k not in settings.FIELDS)
    problems = (f'<p class="error" role="alert">{len(errors)} setting{"s" if len(errors) != 1 else ""} need attention.</p>'
                + (f'<ul>{stray}</ul>' if stray else '')) if errors else ''
    return (f'<h2>Settings</h2><p>Changes apply from the next run of each job. Saving does not start a run.</p>{notice}{problems}'
            f'<form method="post" action="{e(path)}"><input type="hidden" name="token" value="{e(token)}">'
            f'<input type="hidden" name="action" value="settings_review">{"".join(groups)}'
            f'<div><button>Review changes</button></div></form>')


def beeper_accounts(texts):
    """List local account selectors in the owner-only Settings view."""
    index = texts.get('beeper_index')
    if not index:
        return ''
    try:
        with closing(beeper.db(index)) as db:
            platforms = beeper.beeper_platforms(db)
            accounts = {account for account, in db.execute(
                "SELECT DISTINCT accountID FROM threads WHERE accountID IS NOT NULL AND accountID <> ''")}
        rows = sorted((beeper.beeper_service(account, platforms.get(account)), account)
                      for account in accounts | set(platforms) if account and not account.startswith('$'))
    except (OSError, sqlite3.Error, SystemExit):
        return '<p>Could not read the local Beeper account list.</p>'
    if not rows:
        return ''
    entries = ''.join(f'<li>{e(service)} · <code>account:{e(account)}</code></li>' for service, account in rows)
    return f'<details><summary>Local Beeper account IDs</summary><ul>{entries}</ul></details>'


def review(changes, values, base, token, path):
    rows = ''.join(f'<tr><th scope="row">{e(settings.FIELDS[k].label)}</th><td>{e("(invalid)" if before is None else settings.display(settings.FIELDS[k], before))}</td>'
                   f'<td>{e(settings.display(settings.FIELDS[k], after))}</td></tr>' for k, (before, after) in changes.items())
    hidden = (f'<input type="hidden" name="token" value="{e(token)}"><input type="hidden" name="base" value="{e(base)}">'
              f'<input type="hidden" name="values" value="{e(json.dumps(values, ensure_ascii=False))}">')
    return (f'<h2>Review changes</h2><p>{len(changes)} setting{"s" if len(changes) != 1 else ""} will change from the next run.</p>'
            f'<table><thead><tr><th>Setting</th><th>Now</th><th>After saving</th></tr></thead><tbody>{rows}</tbody></table>'
            f'<form method="post" action="{e(path)}">{hidden}<div><button name="action" value="settings_save">Save</button> '
            f'<a href="{e(path)}?view=settings">Back</a></div></form>')


def recent(history, token, path, zone):
    if not history:
        return '<h3>Recent changes</h3><p>No changes yet.</p>'
    items = []
    for h in history[:10]:
        when = datetime.fromisoformat(h['at']).astimezone(zone).strftime('%Y-%m-%d %H:%M')
        labels = ', '.join(settings.FIELDS[k].label if k in settings.FIELDS else k for k in h['changed'])
        items.append(f'<li><time datetime="{e(h["at"])}">{e(when)}</time> · {e(labels)}</li>')
    return (f'<h3>Recent changes</h3><form method="post" action="{e(path)}"><input type="hidden" name="token" value="{e(token)}">'
            f'<button name="action" value="settings_undo">Undo last change</button></form><ul>{"".join(items)}</ul>')
