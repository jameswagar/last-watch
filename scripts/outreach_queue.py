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
  const showDismissed = document.getElementById('show-dismissed');
  const dismissedCount = document.getElementById('dismissed-count');
  let dismissToken = null;
  const postKey = card => card.dataset.network + ' ' + card.dataset.url;
  const unconnected = [...document.querySelectorAll('[data-unconnected-person]')];
  const dismissButtons = enabled => { for (const b of document.querySelectorAll('[data-dismiss], [data-restore], [data-dismiss-all]')) b.disabled = !enabled; };
  const showSnoozed = document.getElementById('show-snoozed');
  const snoozedCount = document.getElementById('snoozed-count');
  const snoozeButtons = enabled => { for (const b of document.querySelectorAll('[data-snooze-days], [data-unsnooze]')) b.disabled = !enabled; };
  const snoozedUntil = group => { const t = Date.parse(group.dataset.snoozedUntil || ''); return t > Date.now() ? t : 0; };
  const day = t => new Date(t).toLocaleDateString([], {month: 'short', day: 'numeric'});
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
    for (const group of groups) {
      const t = snoozedUntil(group);
      group.querySelector('[data-snooze-menu]').hidden = !!t;
      group.querySelector('[data-snoozed-note]').hidden = !t;
      group.querySelector('[data-snoozed-note]').textContent = t ? 'Snoozed until ' + day(t) : '';
      group.querySelector('[data-unsnooze]').hidden = !t;
    }
    for (const card of cards) {
      const mark = state[card.dataset.update];
      const active = !!mark && (!mark.until || mark.until > Date.now());
      const gone = card.hasAttribute('data-dismissed');
      card.hidden = gone !== showDismissed.checked || (network !== '' && card.dataset.network !== network)
        || !!snoozedUntil(card.closest('[data-person-posts]')) !== showSnoozed.checked
        || (!gone && ((active && !show.checked) || (highlights.checked && card.dataset.highlight !== '1')
          || (card.hasAttribute('data-overflow') && card.closest('[data-person-posts]').querySelector('[data-show-more]')?.getAttribute('aria-expanded') !== 'true')));
      card.querySelector('[data-dismiss]').hidden = gone;
      card.querySelector('[data-restore]').hidden = !gone;
      card.querySelector('[data-state]').textContent = active ? mark.label : '';
      card.querySelector('[data-action="undo"]').hidden = !active;
      const suggestion = card.querySelector('[data-suggestion]');
      if (suggestion) suggestion.hidden = !suggestions.checked;
      const fold = card.closest('[data-person-posts]').querySelector(`[data-fold-network="${card.dataset.network}"]`);
      card.toggleAttribute('data-folded', !!fold && fold.getAttribute('aria-expanded') === 'false');
    }
    dismissedCount.textContent = String(cards.filter(card => card.hasAttribute('data-dismissed')).length);
    snoozedCount.textContent = String(groups.filter(snoozedUntil).length);
    for (const group of groups) group.hidden = !group.querySelector('article[data-update]:not([hidden])');
    empty.hidden = groups.some(group => !group.hidden);
  };
  show.addEventListener('change', draw);
  showDismissed.addEventListener('change', draw);
  showSnoozed.addEventListener('change', draw);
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
  const post = (path, fields) => fetch('/matching/' + path, {method: 'POST', credentials: 'same-origin',
      body: new URLSearchParams({token: dismissToken, ...fields})})
    .then(async r => {
      if (r.ok) return r.json();
      let reason = 'Could not save. Try again.';
      try { reason = (await r.json()).error || reason; } catch {}
      throw new Error(reason);
    }, () => { throw new Error('Could not reach Matching. Try again.'); });
  const send = (card, action) => post('dismiss', {action, platform: card.dataset.network, url: card.dataset.url, name: card.dataset.name});
  const say = (text, undo) => {
    notice.textContent = text;
    if (!undo) return;
    const button = document.createElement('button');
    button.type = 'button';
    button.textContent = 'Undo';
    button.addEventListener('click', undo);
    notice.append(button);
  };
  document.addEventListener('click', e => {
    const button = e.target.closest('[data-dismiss-contact]');
    if (!button || !dismissToken) return;
    const row = button.closest('[data-unconnected-person]');
    const contact = row.dataset.unconnectedPerson;
    button.disabled = true;
    post('dismiss', {action: 'dismiss_person', contact})
      .then(() => {
        for (const item of unconnected) if (item.dataset.unconnectedPerson === contact) item.hidden = true;
        const next = unconnected.slice(unconnected.indexOf(row) + 1).find(item => !item.hidden)
          || unconnected.find(item => !item.hidden);
        if (next) next.querySelector('[data-dismiss-contact]').focus({preventScroll: true});
        say('Person dismissed. You can restore them in Matching.');
      })
      .catch(err => say(err.message))
      .finally(() => { button.disabled = false; });
  });

  // People you message but don't watch: a few at a time; the next one moves up as you decide.
  const maybe = [...document.querySelectorAll('[data-watch-candidate]')];
  const decided = new Set();
  const watching = new Set();
  const markWatching = (row, value) => {
    const buttons = [...row.querySelectorAll('[data-watch-decision]')];
    const details = row.querySelector('details');
    let status = row.querySelector('[data-watch-pending]');
    if (value) {
      watching.add(row);
      if (!status) {
        status = document.createElement('span');
        status.dataset.watchPending = '';
        status.textContent = ' · Watching · next refresh';
        details.querySelector('summary').append(status);
      }
    } else {
      watching.delete(row);
      status?.remove();
    }
    details.open = !value;
    buttons[0].parentElement.hidden = value;
    for (const button of buttons) button.hidden = value;
  };
  const drawWatch = () => {
    const box = document.getElementById('watch-candidates');
    if (!box) return;
    let shown = 0;
    for (const row of maybe) row.hidden = !watching.has(row) && (decided.has(row) || ++shown > Number(box.dataset.shown));
    box.hidden = shown === 0 && watching.size === 0;
  };
  const watchSaid = {
    watch: name => 'Watching ' + name + '. Their profiles are read from the next refresh. ',
    later: name => 'Not now: ' + name + '. You will be asked about them again in ' + document.getElementById('watch-candidates').dataset.laterDays + ' days. ',
    skip: name => 'You will not be asked about ' + name + ' again. ',
  };
  document.addEventListener('click', e => {
    const button = e.target.closest('[data-watch-decision]');
    if (!button || !dismissToken) return;
    const row = button.closest('[data-watch-candidate]');
    const buttons = [...row.querySelectorAll('[data-watch-decision]')];
    const fields = {contact: row.dataset.watchCandidate, decision: button.dataset.watchDecision};
    for (const b of buttons) b.disabled = true;
    post('dismiss', {action: 'watch_decide', ...fields}).then(() => {
      if (fields.decision === 'watch') markWatching(row, true);
      else decided.add(row);
      drawWatch();
      const next = maybe.slice(maybe.indexOf(row) + 1).find(r => !r.hidden && !watching.has(r)) || maybe.find(r => !r.hidden && !watching.has(r));
      if (next) next.querySelector('[data-watch-decision]').focus({preventScroll: true});
      say(watchSaid[fields.decision](row.dataset.name), () => post('dismiss', {action: 'watch_undo', ...fields}).then(() => {
        decided.delete(row);
        markWatching(row, false);
        drawWatch();
        say('Undone for ' + row.dataset.name + '.');
      }).catch(err => say(err.message)));
    }).catch(err => say(err.message)).finally(() => { for (const b of buttons) b.disabled = false; });
  });
  // Dismiss all: every post of this person's not yet dismissed, on the network filtered to, in one request.
  const dismissMany = (list, action) => post('dismiss', {action, posts: JSON.stringify(list.map(c => [c.dataset.network, c.dataset.url, c.dataset.name]))})
    .then(() => {
      for (const c of list) action === 'dismiss' ? c.setAttribute('data-dismissed', new Date().toISOString()) : c.removeAttribute('data-dismissed');
      draw();
    });
  document.addEventListener('click', e => {
    const button = e.target.closest('[data-dismiss-all]');
    if (!button || !dismissToken) return;
    const group = button.closest('[data-person-posts]');
    const list = [...group.querySelectorAll('article[data-update]')]
      .filter(c => !c.hasAttribute('data-dismissed') && (network === '' || c.dataset.network === network));
    if (!list.length) { say('Nothing of ' + group.dataset.personName + "'s left to dismiss."); return; }
    button.disabled = true;
    dismissMany(list, 'dismiss')
      .then(() => say('Dismissed ' + list.length + ' of ' + group.dataset.personName + "'s posts. ",
        () => dismissMany(list, 'restore').then(() => say('Restored ' + list.length + ' of ' + group.dataset.personName + "'s posts."), err => say(err.message))))
      .catch(err => say(err.message)).finally(() => { button.disabled = false; });
  });
  // Snooze: the person is hidden everywhere until the date the listener answers; when it passes, everything comes back.
  const unsnooze = group => post('snooze', {action: 'unsnooze', person: group.dataset.person})
    .then(() => { delete group.dataset.snoozedUntil; draw(); });
  document.addEventListener('click', e => {
    const button = e.target.closest('[data-snooze-days], [data-unsnooze]');
    if (!button || !dismissToken) return;
    const group = button.closest('[data-person-posts]');
    const name = group.dataset.personName;
    button.disabled = true;
    const done = button.hasAttribute('data-unsnooze')
      ? unsnooze(group).then(() => say('Unsnoozed ' + name + '.'))
      : post('snooze', {action: 'snooze', person: group.dataset.person, name, days: button.dataset.snoozeDays}).then(body => {
          group.dataset.snoozedUntil = body.until;
          draw();
          say('Snoozed ' + name + ' until ' + day(Date.parse(body.until)) + '. ',
            () => unsnooze(group).then(() => say('Unsnoozed ' + name + '.'), err => say(err.message)));
        });
    done.catch(err => say(err.message)).finally(() => { button.disabled = false; });
  });
  document.addEventListener('click', e => {
    const button = e.target.closest('[data-dismiss], [data-restore], [data-undo-dismiss]');
    if (!button || !dismissToken) return;
    const card = button.hasAttribute('data-undo-dismiss') ? cards.find(c => postKey(c) === button.dataset.undoDismiss) : button.closest('article[data-update]');
    if (!card) return;
    const dismissing = button.hasAttribute('data-dismiss');
    button.disabled = true;
    send(card, dismissing ? 'dismiss' : 'restore').then(() => {
      if (dismissing) card.setAttribute('data-dismissed', new Date().toISOString());
      else card.removeAttribute('data-dismissed');
      notice.textContent = (dismissing ? 'Dismissed ' : 'Restored ') + card.dataset.name + "'s post. ";
      if (dismissing) {
        const undo = document.createElement('button');
        undo.type = 'button';
        undo.textContent = 'Undo';
        undo.dataset.undoDismiss = postKey(card);
        notice.append(undo);
      }
      draw();
    }).catch(err => { notice.textContent = err.message; }).finally(() => { button.disabled = false; });
  });
  dismissButtons(false);
  snoozeButtons(false);
  fetch('/matching/snooze', {credentials: 'same-origin'})
    .then(r => r.ok ? r.json() : Promise.reject(new Error(String(r.status))))
    .then(data => {
      dismissToken = dismissToken || data.token;
      const until = new Map(data.snoozed);
      for (const group of groups) {
        if (until.has(group.dataset.person)) group.dataset.snoozedUntil = until.get(group.dataset.person);
        else delete group.dataset.snoozedUntil;  // unsnoozed since the last run
      }
      snoozeButtons(true);
      draw();
    })
    .catch(() => { notice.textContent = 'Snooze is unavailable: Matching could not be reached. Reload to try again.'; });
  fetch('/matching/dismiss', {credentials: 'same-origin'})
    .then(r => r.ok ? r.json() : Promise.reject(new Error(String(r.status))))
    .then(data => {
      dismissToken = data.token;
      const keys = new Set(data.dismissed.map(([platform, url]) => platform + ' ' + url));
      for (const card of cards) {
        if (keys.has(postKey(card))) { if (!card.hasAttribute('data-dismissed')) card.setAttribute('data-dismissed', ''); }
        else card.removeAttribute('data-dismissed');  // restored since the last run
      }
      const dismissedPeople = new Set(data.people || []);
      for (const row of unconnected) {
        row.hidden = dismissedPeople.has(row.dataset.unconnectedPerson);
        row.querySelector('[data-dismiss-contact]').disabled = !Array.isArray(data.people);
      }
      if (Array.isArray(data.watchable)) {
        const open = new Set(data.watchable);
        const watched = new Set(data.watched || []);
        for (const row of maybe) {
          if (watched.has(row.dataset.watchCandidate)) markWatching(row, true);
          else if (!open.has(row.dataset.watchCandidate)) decided.add(row);  // decided since the last run
          for (const b of row.querySelectorAll('[data-watch-decision]')) b.disabled = false;
        }
        drawWatch();
      }
      dismissButtons(true);
      draw();
    })
    .catch(() => { notice.textContent = 'Dismiss is unavailable: Matching could not be reached. Reload to try again.'; });
  draw();
})();
(() => {
  // Refresh now: the Matching listener starts its configured posts-only refresh; the page reloads when it ends cleanly.
  const box = document.getElementById('refresh-now');
  if (!box) return;
  const button = box.querySelector('button');
  const status = box.querySelector('[role=status]');
  const POLL = 15000;
  let token = null, watching = null, mine = false;
  const hhmm = iso => new Date(iso).toLocaleTimeString([], {hour: 'numeric', minute: '2-digit'});
  const get = () => fetch('/matching/refresh', {credentials: 'same-origin'})
    .then(r => r.ok ? r.json() : Promise.reject(new Error(String(r.status))));
  const show = state => {
    token = state.token || token;
    if (!state.configured) { button.hidden = true; status.textContent = ''; return; }
    if (state.running) {
      watching = watching || state.since;
      button.hidden = true;
      const usual = state.typical_minutes ? ', usually about ' + state.typical_minutes + (state.typical_minutes === 1 ? ' minute' : ' minutes') : '';
      status.textContent = mine ? 'Refreshing… started ' + hhmm(state.since) + usual : 'A refresh is running (started ' + hhmm(state.since) + ')';
      setTimeout(poll, POLL);
      return;
    }
    button.hidden = false;
    button.disabled = false;
    if (!watching) return;
    const last = state.last;
    const ended = last && last.finished && new Date(last.finished) >= new Date(watching);
    watching = null; mine = false;
    if (ended && last.ok) { location.reload(); return; }
    if (!ended) { status.textContent = 'The refresh stopped without finishing. Its output is in Pilot/refresh-now.log.'; return; }
    const parts = [];
    const unread = last.problems || [];   // named only once the page has been rebuilt, so the pilot step did its work
    if (unread.length) parts.push('could not read: ' + unread.join(', '));
    const failed = last.failed.filter(step => !(unread.length && step === 'pilot'));
    if (failed.length) parts.push('failed: ' + failed.join(', '));
    if (last.skipped.length) parts.push('skipped: ' + last.skipped.join(', '));
    status.textContent = 'The refresh finished with problems' + (parts.length ? ' (' + parts.join('; ') + ')' : '') + '. ' + (unread.length ? 'Reload to see the new page.' : 'This page still shows the previous run.');
  };
  const unreachable = () => { button.hidden = true; status.textContent = 'Refresh now is unavailable: Matching could not be reached.'; };
  const poll = () => get().then(show).catch(() => { status.textContent = 'Lost touch with Matching; checking again shortly.'; setTimeout(poll, POLL); });
  button.addEventListener('click', () => {
    button.disabled = true;
    status.textContent = '';
    fetch('/matching/refresh', {method: 'POST', credentials: 'same-origin', body: new URLSearchParams({token})})
      .then(r => r.json().then(body => ({r, body})))
      .then(({r, body}) => {
        if (r.status === 202) { mine = true; watching = body.since; return show({...body, configured: true}); }
        if (r.status === 409) return get().then(show);
        button.disabled = false;
        status.textContent = body.error || 'Could not start the refresh.';
      })
      .catch(() => { button.disabled = false; unreachable(); });
  });
  get().then(show).catch(unreachable);
})();'''

PERSON_CONTROLS = ('<p data-person-controls><button type="button" data-dismiss-all>Dismiss all</button> '
                   '<span data-snooze-menu>Snooze: <button type="button" data-snooze-days="7">1 week</button> '
                   '<button type="button" data-snooze-days="14">2 weeks</button> <button type="button" data-snooze-days="30">1 month</button></span>'
                   '<span data-snoozed-note hidden></span> <button type="button" data-unsnooze hidden>Unsnooze</button></p>')
REFRESH_NOW = ' <span id="refresh-now"><button type="button" hidden>Refresh now</button> <span role="status"></span></span>'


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
            '<button type="button" data-dismiss>Dismiss</button> <button type="button" data-restore hidden>Restore</button> '
            '<button type="button" data-action="undo" hidden>Undo</button> <small data-state aria-live="polite"></small></p>')
