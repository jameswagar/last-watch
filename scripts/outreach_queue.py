"""Local reach-out actions. Resolve from read-only direct-chat metadata; never send."""
import base64
from collections import defaultdict
import hashlib
from html import escape
import re
from urllib.parse import quote

from graph_store import norm
from last_watch import ADDRESS

TAG_TOGGLE = '<label><input id="show-tagged-people" type="checkbox" checked> Show tagged people</label>'

SCRIPT = '''(() => {
  const key = 'last-watch-outreach-v1';
  const cards = [...document.querySelectorAll('article[data-update]')];
  const groups = [...document.querySelectorAll('[data-person-posts]')];
  const show = document.getElementById('show-handled');
  const highlights = document.getElementById('highlights-only');
  const filters = [...document.querySelectorAll('[data-network-filter]')];
  const empty = document.getElementById('no-visible-posts');
  let network = '';
  const suggestions = document.getElementById('show-suggestions');
  const suggestionKey = 'last-watch-show-suggestions-v1';
  const notice = document.getElementById('queue-notice');
  const tagToggle = document.getElementById('show-tagged-people');
  const tags = document.querySelectorAll('[data-tagged-people]');
  const tagKey = 'last-watch-show-tagged-people-v1';
  try { tagToggle.checked = localStorage.getItem(tagKey) !== 'no'; }
  catch { tagToggle.checked = true; }
  const drawTags = () => { for (const list of tags) list.hidden = !tagToggle.checked; };
  tagToggle.addEventListener('change', () => {
    try { localStorage.setItem(tagKey, tagToggle.checked ? 'yes' : 'no'); }
    catch { notice.textContent = 'Could not save this preference beyond the current page.'; }
    drawTags();
  });
  drawTags();
  let state = {};
  try { state = JSON.parse(localStorage.getItem(key) || '{}') || {}; }
  catch { notice.textContent = 'This browser could not load saved queue actions.'; }
  try { suggestions.checked = localStorage.getItem(suggestionKey) === 'yes'; }
  catch { suggestions.checked = false; }
  const draw = () => {
    for (const card of cards) {
      const mark = state[card.dataset.update];
      const active = !!mark && (!mark.until || mark.until > Date.now());
      card.hidden = (active && !show.checked) || (network !== '' && card.dataset.network !== network)
        || (highlights.checked && card.dataset.highlight !== '1')
        || (card.hasAttribute('data-overflow') && card.closest('[data-person-posts]').querySelector('[data-show-more]')?.getAttribute('aria-expanded') !== 'true');
      card.querySelector('[data-state]').textContent = active ? mark.label : '';
      card.querySelector('[data-action="undo"]').hidden = !active;
      const suggestion = card.querySelector('[data-suggestion]');
      if (suggestion) suggestion.hidden = !suggestions.checked;
      const fold = card.closest('[data-person-posts]').querySelector(`[data-fold-network="${card.dataset.network}"]`);
      card.toggleAttribute('data-folded', !!fold && fold.getAttribute('aria-expanded') === 'false');
    }
    for (const group of groups) group.hidden = !group.querySelector('article[data-update]:not([hidden])');
    empty.hidden = groups.some(group => !group.hidden);
  };
  show.addEventListener('change', draw);
  const syncFoldAll = group => {
    const open = [...group.querySelectorAll('[data-fold-network]')].some(b => b.getAttribute('aria-expanded') === 'true');
    const all = group.querySelector('[data-fold-all]');
    all.setAttribute('aria-expanded', String(open));
    all.textContent = open ? 'Collapse all' : 'Expand all';
  };
  document.addEventListener('click', e => {
    const button = e.target.closest('[data-fold-network], [data-fold-all]');
    if (!button) return;
    const group = button.closest('[data-person-posts]');
    const networks = [...group.querySelectorAll('[data-fold-network]')];
    if (button.hasAttribute('data-fold-all')) {
      const next = button.getAttribute('aria-expanded') !== 'true';
      for (const b of networks) b.setAttribute('aria-expanded', String(next));
    } else {
      button.setAttribute('aria-expanded', String(button.getAttribute('aria-expanded') !== 'true'));
    }
    syncFoldAll(group);
    draw();
    if (group.getBoundingClientRect().top < 0) group.scrollIntoView({block: 'start'});
  });
  document.addEventListener('click', e => {
    const button = e.target.closest('[data-show-more]');
    if (!button) return;
    const open = button.getAttribute('aria-expanded') !== 'true';
    button.setAttribute('aria-expanded', String(open));
    button.textContent = open ? 'Show fewer posts' : button.dataset.label;
    draw();
  });
  highlights.addEventListener('change', draw);
  for (const filter of filters) filter.addEventListener('click', () => {
    network = filter.dataset.networkFilter;
    for (const other of filters) other.setAttribute('aria-pressed', String(other === filter));
    draw();
  });
  suggestions.addEventListener('change', () => {
    try { localStorage.setItem(suggestionKey, suggestions.checked ? 'yes' : 'no'); }
    catch { notice.textContent = 'Could not save this preference beyond the current page.'; }
    draw();
  });
  document.addEventListener('click', e => {
    const button = e.target.closest('button[data-action]');
    if (!button) return;
    const id = button.closest('[data-update]').dataset.update;
    const action = button.dataset.action;
    if (action === 'undo') delete state[id];
    else state[id] = {label: button.textContent.trim(), until: action === 'snooze' ? Date.now() + 86400000 : null};
    try { localStorage.setItem(key, JSON.stringify(state)); }
    catch { notice.textContent = 'Could not save this action beyond the current page.'; }
    draw();
  });
  draw();
})();'''


def script_hash():
    return base64.b64encode(hashlib.sha256(SCRIPT.encode()).digest()).decode()


def resolve(db, person_ids, overrides=None):
    routes = defaultdict(lambda: defaultdict(set))
    confirmed = {room: person for person, room in (overrides or {}).items() if person in person_ids}
    direct = {}
    sql = '''SELECT p.full_name,p.room_id,p.account_id,p.id,json_extract(t.thread,'$.lastReadMessageSortKey')
       FROM participants p JOIN threads t ON t.threadID=p.room_id
       WHERE p.is_self=0 AND NOT coalesce(p.has_exited,0) AND NOT coalesce(p.is_pending,0)
         AND NOT coalesce(p.is_network_bot,0) AND p.full_name IS NOT NULL
         AND json_extract(t.thread,'$.type')='single' AND NOT coalesce(json_extract(t.thread,'$.isReadOnly'),0)
         AND (SELECT count(*) FROM participants q WHERE q.room_id=p.room_id AND q.is_self=0
                        AND NOT coalesce(q.has_exited,0) AND NOT coalesce(q.is_pending,0))=1'''
    for name, room, account, participant, sort_key in db.execute(sql):
        identity = norm(name)
        if not account.startswith(('sh-imessage', 'sh-signal', 'signal.', 'sh-whatsapp', 'sh-telegram', 'telegram.', 'hungryserv')):
            continue
        if re.fullmatch(r'![A-Za-z0-9_.-]+:[A-Za-z0-9.-]+', room) and re.fullmatch(r'[0-9]+', str(sort_key)):
            link = 'beeper://open/' + quote(room, safe='!:') + '/' + str(sort_key)
            if room in confirmed:
                direct[confirmed[room]] = link
            if identity in person_ids:
                routes[identity]['beeper'].add(link)
        if identity not in person_ids:
            continue
        for address, in db.execute('SELECT identifier FROM participant_identifiers WHERE account_id=? AND participant_id=? AND identifier_type=\'email\'', (account, participant)):
            if ADDRESS.fullmatch(address):
                routes[identity]['email'].add(address)
    verified = {p: {kind: next(iter(values)) for kind, values in evidence.items() if len(values)==1} for p,evidence in routes.items()}
    for person, link in direct.items():
        verified.setdefault(person, {})['beeper'] = link
    return {p: links for p,links in verified.items() if links}


def contact_links(route):
    route = route or {}
    email = escape('mailto:' + quote(route.get('email') or '', safe='@'), quote=True)
    return f'<p><a href="beeper://focus">Open Beeper</a> · <a href="{email}">Open email</a></p>'


def post_controls():
    return ('<p><button type="button" data-action="reached">Reached out</button> '
            '<button type="button" data-action="snooze">Snooze 24 hours</button> '
            '<button type="button" data-action="irrelevant">Not relevant</button> '
            '<button type="button" data-action="undo" hidden>Undo</button> <small data-state aria-live="polite"></small></p>')
