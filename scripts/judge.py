#!/usr/bin/env python3
"""Bounded post judge for Last Watch using a System One decision model (Jev via OpenCode Go).

The model only labels. It never decides what is collected or sent. Every answer is cached under a hash of
(model, prompt version, questions, state), so a post is judged once and history never shifts. If the service
is unavailable the post is marked "unjudged" and the deterministic rules label stands.
"""
import argparse, hashlib, json, os, sqlite3, sys, urllib.error, urllib.request
from pathlib import Path

ENDPOINT = 'https://opencode.ai/inference/go/systemone/v1/systemone'
MODEL = 'jev-1.14'
PROMPT_VERSION = 'v2'
# One concept per question, phrased positively. Composite or negated questions calibrate badly (see tests/golden).
QUESTIONS = {
    'work': 'Does the author announce their own job change, promotion, new business, layoff, or retirement?',
    'move': 'Does the author announce that they or their family are moving or have moved to a new home or city?',
    'family': 'Does the author announce a birth, engagement, wedding, divorce, or similar family change?',
    'health': 'Does the author describe their own or a close family member\'s serious illness, injury, surgery, or recovery?',
    'loss': 'Does the author report the death of a person or pet, or mourn a loss?',
    'milestone': 'Does the author announce a personal achievement, graduation, award, publication, or other milestone?',
    'travel': 'Does the author describe a trip they are on or just took?',
    'pride': 'Does the author express pride in, or congratulate, another person for an achievement or milestone, such as a child, partner, friend, or colleague?',
    'chatter': 'Is this only a meme, joke, advertisement, reshared link, political commentary, or casual daily chatter?',
}
LIFE_EVENT = ('work', 'move', 'family', 'health', 'loss', 'milestone', 'pride')
DEFAULT_THRESHOLDS = {'surface': 0.8, 'review': 0.5}


def state_for(text, relation):
    # Minimal context only: no names, no contact details.
    who = {'author': 'by the account owner', 'tagged': 'by someone else who mentions the account owner'}[relation]
    return f'A social media post written {who}:\n{text.strip()[:4000]}'


def decide(answers, thresholds=None):
    """Pure function: model probabilities -> (label, tier). Deterministic and unit-tested."""
    th = {**DEFAULT_THRESHOLDS, **(thresholds or {})}
    scores = {k: float(v) for k, v in answers.items() if k in QUESTIONS}
    if not scores:
        return 'unjudged', 'unjudged'
    best, p = max(((k, scores[k]) for k in LIFE_EVENT if k in scores), key=lambda kv: (kv[1], kv[0]), default=(None, 0.0))
    chatter = scores.get('chatter', 0.0)
    if best is None:
        return 'unjudged', 'unjudged'
    if p >= th['surface'] and chatter < th['surface']:
        return best, 'surface'
    if p >= th['review']:
        return best, 'review'
    return 'other', 'drop'


def load_key():
    key = os.environ.get('OPENCODE_GO_API_KEY')
    if key:
        return key
    env = Path.home() / '.hermes/.env'
    if env.exists():
        for line in env.read_text().splitlines():
            if line.startswith('OPENCODE_GO_API_KEY='):
                return line.split('=', 1)[1].strip().strip('"\'')
    raise RuntimeError('OPENCODE_GO_API_KEY not found in the environment or ~/.hermes/.env')


def cache_key(state):
    blob = json.dumps([MODEL, PROMPT_VERSION, QUESTIONS, state], sort_keys=True)
    return hashlib.sha256(blob.encode()).hexdigest()


def call_model(state, key, endpoint=ENDPOINT, timeout=30):
    body = {'model': MODEL, 'state': state, 'questions': {k: {'type': 'noul', 'instructions': v} for k, v in QUESTIONS.items()}}
    req = urllib.request.Request(endpoint, data=json.dumps(body).encode(), headers={
        'Authorization': f'Bearer {key}', 'Content-Type': 'application/json', 'User-Agent': 'last-watch/0.1'})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.load(resp)
    out = {}
    for name in QUESTIONS:
        ans = data['answers'][name]
        if ans.get('type') != 'noul' or not 0.0 <= ans['noul'] <= 1.0:
            raise ValueError(f'unexpected answer shape for {name}: {ans}')
        out[name] = ans['noul']
    return out


def open_cache(path):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.touch(mode=0o600, exist_ok=True)
    return sqlite3.connect(path)


def judge(db, text, relation='author', key=None, endpoint=ENDPOINT, thresholds=None, allow_live=True):
    """Returns dict(label, tier, answers, cached). Failures yield tier 'unjudged' (never raises for service errors)."""
    db.execute('CREATE TABLE IF NOT EXISTS judgment (k TEXT PRIMARY KEY, answers TEXT NOT NULL, model TEXT, prompt TEXT)')
    state = state_for(text, relation)
    k = cache_key(state)
    row = db.execute('SELECT answers FROM judgment WHERE k=?', (k,)).fetchone()
    cached = row is not None
    if not cached and not allow_live:
        return {'label': 'unjudged', 'tier': 'unjudged', 'answers': {}, 'cached': False}
    try:
        answers = json.loads(row[0]) if cached else call_model(state, key or load_key(), endpoint)
    except (urllib.error.URLError, TimeoutError, OSError, KeyError, ValueError, TypeError, RuntimeError) as exc:
        return {'label': 'unjudged', 'tier': 'unjudged', 'answers': {}, 'cached': False, 'error': f'{type(exc).__name__}: {exc}'[:200]}
    if not cached:
        with db:
            db.execute('INSERT OR REPLACE INTO judgment VALUES (?,?,?,?)', (k, json.dumps(answers, sort_keys=True), MODEL, PROMPT_VERSION))
    label, tier = decide(answers, thresholds)
    return {'label': label, 'tier': tier, 'answers': answers, 'cached': cached}


def main():
    p = argparse.ArgumentParser(description='Judge posts from a JSON file of [{"text":..., "expect":"work|...|drop"}]')
    p.add_argument('--db', type=Path, required=True)
    p.add_argument('--posts', type=Path, required=True)
    a = p.parse_args()
    a.db.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    db = sqlite3.connect(a.db); os.chmod(a.db, 0o600)
    posts = json.loads(a.posts.read_text()); wrong = 0
    for post in posts:
        r = judge(db, post['text'], post.get('relation', 'author'))
        want = post.get('expect')
        ok = want is None or (want == 'drop' and r['tier'] == 'drop') or (want == r['label'] and r['tier'] in ('surface', 'review'))
        wrong += not ok
        top = sorted(r['answers'].items(), key=lambda kv: -kv[1])[:3]
        print('OK ' if ok else 'BAD', r['tier'].ljust(8), r['label'].ljust(9), 'cached' if r['cached'] else 'live  ', [(k, round(v, 2)) for k, v in top], '|', post['text'][:50])
    print(f'{len(posts) - wrong}/{len(posts)} match expectations')
    sys.exit(1 if wrong else 0)


if __name__ == '__main__':
    main()
