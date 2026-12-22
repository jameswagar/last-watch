"""Direct two-way mail evidence for one Gmail account, read through the Gmail API (headers only).

usage: gmail_extract.py START END ACCOUNT CACHE_FILE OWN_EMAIL [OWN_EMAIL ...]

Prints one dataset (peers, events, coverage) shaped like relationship_extract.py so the ranker merges
Beeper and mail alike. Message bodies are never requested. A per-account cache keeps one small result
per message ID, so a weekly run only fetches mail it has not seen; the first run is the long one and
resumes where it stopped if interrupted. Needs the Hermes Google API wrapper (LAST_WATCH_GOOGLE_API,
default ~/.hermes/skills/productivity/google-workspace/scripts/google_api.py) and the account's
HERMES_HOME.
"""
import importlib.util
import json
import os
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import relationship_extract as shared  # noqa: E402

HEADERS = ['From', 'To', 'Cc', 'Bcc', 'Message-ID', 'List-Unsubscribe', 'List-Unsubscribe-Post', 'List-Id',
           'Auto-Submitted', 'Precedence']
BATCH = 50
VERSION = 1


def classify(headers, labels, own, account, mid):
    """Return (key, name, outbound, event_id) for a one-to-one human message, else None.

    Mirrors the Godwit rules: no bulk/list/auto mail, exactly one sender, exactly one other address
    among To/Cc/Bcc, and one side of the conversation must be the user.
    """
    h = {x['name'].lower(): x['value'] for x in headers}
    if any(h.get(x) for x in ('list-unsubscribe', 'list-unsubscribe-post', 'list-id')):
        return None
    if h.get('precedence', '').lower() in ('bulk', 'list', 'junk') or h.get('auto-submitted', 'no').lower() not in ('', 'no'):
        return None
    sender = [(n, shared.handle_email(a)) for n, a in shared.addresses(h.get('from', '')) if a]
    to = [(n, shared.handle_email(a)) for k in ('to', 'cc', 'bcc') for n, a in shared.addresses(h.get(k, '')) if a]
    if len(sender) != 1 or len({a for _, a in to}) != 1:
        return None
    (fname, faddr), (tname, taddr) = sender[0], to[0]
    outbound = faddr in own or 'SENT' in labels
    if outbound and taddr not in own:
        name, addr = tname, taddr
    elif not outbound and taddr in own:
        name, addr = fname, faddr
    else:
        return None
    if shared.generic(addr):
        return None
    message_id = h.get('message-id', '').strip().casefold()
    event = shared.digest('mail', message_id) if message_id else shared.digest('gmail', account, mid)
    return 'email:' + addr, name, outbound, event


def retry_each(get, errors, results, attempts=6, sleep=time.sleep):
    """Re-read messages a batch could not, one at a time, backing off on rate limits.

    A batch of 50 can trip Gmail's per-user rate limit (reported as 403/429) while every message is
    readable on its own, so those are retried with growing pauses. 404 means deleted and is final.
    """
    for mid in [m for m, code in errors.items() if code != 404]:
        for attempt in range(attempts):
            try:
                results[mid] = get(mid).execute(num_retries=2)
                del errors[mid]
                break
            except Exception as exc:  # googleapiclient.errors.HttpError carries the status on .resp
                status = getattr(getattr(exc, 'resp', None), 'status', None)
                if status is None:
                    raise
                errors[mid] = int(status)
                if errors[mid] not in (403, 429, 500, 502, 503, 504) or attempt == attempts - 1:
                    break
                sleep(min(60, 2 ** (attempt + 1)))
    return results, errors


class GmailFetcher:
    """The only code that touches the network; tests substitute a fake with the same two methods."""

    def __init__(self, service):
        self.api = service.users()
        self.service = service

    def list_ids(self, query):
        ids, cursor, seen = [], None, set()
        while True:
            args = {'pageToken': cursor} if cursor else {}
            data = self.api.messages().list(userId='me', q=query, maxResults=500, fields='nextPageToken,messages(id)',
                                            **args).execute(num_retries=4)
            ids.extend(m['id'] for m in data.get('messages', []))
            cursor = data.get('nextPageToken')
            if not cursor:
                return sorted(set(ids))
            if cursor in seen:
                raise RuntimeError('Gmail repeated a page cursor')
            seen.add(cursor)

    def fetch(self, ids):
        """Return ({id: message}, {id: http status}) for one batch."""
        results, errors = {}, {}

        def callback(request_id, response, exc):
            if exc is not None:
                errors[request_id] = getattr(getattr(exc, 'resp', None), 'status', 0)
            else:
                results[request_id] = response

        def get(mid):
            return self.api.messages().get(userId='me', id=mid, format='metadata', metadataHeaders=HEADERS,
                                           fields='id,internalDate,labelIds,payload(headers(name,value))')
        batch = self.service.new_batch_http_request(callback=callback)
        for mid in ids:
            batch.add(get(mid), request_id=mid)
        batch.execute()
        return retry_each(get, errors, results)


def load_cache(path, account):
    path = Path(path)
    if path.exists():
        data = json.loads(path.read_text())
        if data.get('version') == VERSION and data.get('account') == account:
            return data
    return {'version': VERSION, 'account': account, 'messages': {}, 'peers': {}}


def save_cache(path, cache):
    path = Path(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = path.with_name(path.name + '.tmp')
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8') as f:
        f.write(json.dumps(cache, ensure_ascii=False, separators=(',', ':')))
    os.replace(tmp, path)


def collect(fetcher, start, end, account, cache_path, own, pause=0.6, log=lambda *a: None, save_every=10):
    """Fetch only unseen message IDs, then return the dataset for everything still in the window."""
    own = {a.casefold() for a in own}
    cache = load_cache(cache_path, account)
    ids = fetcher.list_ids(f'after:{start} before:{end} -in:spam -in:trash -in:drafts -in:chats')
    listed = set(ids)
    for mid in list(cache['messages']):
        if mid not in listed:
            del cache['messages'][mid]
    todo = [m for m in ids if m not in cache['messages']]
    log(f'{account}: {len(ids)} messages in window, {len(todo)} new')
    failed = {}
    for n, offset in enumerate(range(0, len(todo), BATCH)):
        chunk = todo[offset:offset + BATCH]
        results, errors = fetcher.fetch(chunk)
        for mid in chunk:
            msg = results.get(mid)
            if msg is None:
                if errors.get(mid) == 404:
                    cache['messages'][mid] = None
                else:
                    failed[mid] = errors.get(mid, 0)
                continue
            ts = int(msg['internalDate']) // 1000
            found = classify(msg.get('payload', {}).get('headers', []), msg.get('labelIds', []), own, account, mid)
            if found is None or not start <= ts <= end:
                cache['messages'][mid] = None
                continue
            key, name, outbound, event = found
            peer = cache['peers'].setdefault(key, {'names': [], 'aliases': [key]})
            if name and name not in peer['names']:
                peer['names'].append(name)
            cache['messages'][mid] = [event, key, ts, int(outbound)]
        if n % save_every == 0:
            save_cache(cache_path, cache)
            log(f'{account}: {len(cache["messages"])} / {len(ids)}')
        if pause:
            time.sleep(pause)
    save_cache(cache_path, cache)
    if failed:
        raise RuntimeError(f'{account}: {len(failed)} messages could not be read (first status {next(iter(failed.values()))}); '
                           'progress is saved, run again to resume')
    events = [[e, k, t, d, 'Email'] for e, k, t, d in (v for v in cache['messages'].values() if v)]
    used = {e[1] for e in events}
    peers = {k: v for k, v in cache['peers'].items() if k in used}
    coverage = {'account': account, 'listed': len(ids), 'fetched_now': len(todo), 'complete': True}
    return {'host': 'gmail:' + account, 'peers': peers, 'events': events, 'coverage': coverage}


def service(api_name="gmail", version="v1", *, home=None):
    api = Path(os.environ.get('LAST_WATCH_GOOGLE_API', Path.home() / '.hermes/skills/productivity/google-workspace/scripts/google_api.py'))
    spec = importlib.util.spec_from_file_location('gw', api)
    gw = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gw)
    if home is not None:
        gw.TOKEN_PATH = home / 'google_token.json'
        gw.CLIENT_SECRET_PATH = home / 'google_client_secret.json'
    return gw.build_service(api_name, version)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    start, end = int(argv[0]), int(argv[1])
    account, cache = argv[2], argv[3]
    own = argv[4:] or [account]
    svc = service()
    seen = svc.users().getProfile(userId='me', fields='emailAddress').execute()['emailAddress']
    if seen.casefold() != account.casefold():
        raise SystemExit(f'Wrong Google identity: expected {account}, signed in as {seen}.')
    data = collect(GmailFetcher(svc), start, end, account, cache, own, log=lambda m: print(m, file=sys.stderr, flush=True))
    print(json.dumps(data, ensure_ascii=False, separators=(',', ':')))


if __name__ == '__main__':
    main()
