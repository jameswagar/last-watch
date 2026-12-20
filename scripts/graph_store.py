#!/usr/bin/env python3
"""Private social-graph store: who I am connected to per platform, cross-referenced to my contacts.

SQLite on purpose (boring, local, queryable, no model needed). The store holds names, platform URLs/IDs
and relationship evidence only -- never message bodies. Directory and file are owner-only.

Match tiers (never merge on a display name alone without saying so):
  id        platform account ID equals an ID seen in Beeper/email evidence (strong)
  name_1to1 normalized full name matches one friend on the platform (candidate; corroborate before relying on it)
  name_alias unique known first-name variant with all remaining name tokens identical
  name_fuzzy review-only one-edit spelling candidate; not evidence of identity
  ambiguous the same name appears more than once among that platform's connections (never auto-linked)
"""
import argparse, json, os, re, sqlite3, unicodedata
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS connection (
  platform TEXT NOT NULL, relation TEXT NOT NULL, account TEXT NOT NULL, name TEXT NOT NULL,
  norm TEXT NOT NULL, collected_at TEXT NOT NULL, PRIMARY KEY (platform, relation, account));
CREATE TABLE IF NOT EXISTS contact (
  id TEXT PRIMARY KEY, name TEXT NOT NULL, norm TEXT NOT NULL, source TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS link (
  platform TEXT NOT NULL, account TEXT NOT NULL, contact_id TEXT NOT NULL, tier TEXT NOT NULL, evidence TEXT NOT NULL,
  PRIMARY KEY (platform, account, contact_id));
CREATE INDEX IF NOT EXISTS connection_norm ON connection(norm);
CREATE INDEX IF NOT EXISTS contact_norm ON contact(norm);
CREATE TABLE IF NOT EXISTS identity_override (
  platform TEXT NOT NULL, account TEXT NOT NULL, contact_norm TEXT NOT NULL,
  decision TEXT NOT NULL CHECK(decision IN ('confirm','reject')), display_name TEXT,
  PRIMARY KEY (platform, account, contact_norm)
);
CREATE TABLE IF NOT EXISTS contact_correction (
  from_norm TEXT PRIMARY KEY, name TEXT NOT NULL, from_name TEXT
);
CREATE TABLE IF NOT EXISTS review_identity (
  member_key TEXT PRIMARY KEY, id TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS suggestion (
  platform TEXT NOT NULL, account TEXT NOT NULL, contact_norm TEXT NOT NULL,
  handle TEXT NOT NULL, display_name TEXT NOT NULL, bio TEXT NOT NULL,
  method TEXT NOT NULL CHECK(method IN ('bio_link','same_username','name_search','same_name_connection')),
  evidence TEXT NOT NULL, found_at TEXT NOT NULL, PRIMARY KEY (platform, account, contact_norm));
CREATE TABLE IF NOT EXISTS matching_dismissal (contact_norm TEXT PRIMARY KEY NOT NULL);
CREATE TABLE IF NOT EXISTS lookup (
  platform TEXT NOT NULL, contact_norm TEXT NOT NULL, looked_at TEXT NOT NULL,
  outcome TEXT NOT NULL, PRIMARY KEY (platform, contact_norm));
"""


def norm(name):
    s = unicodedata.normalize('NFKD', name).encode('ascii', 'ignore').decode().casefold()
    s = re.sub(r'\([^)]*\)', ' ', s)
    return ' '.join(re.sub(r'[^a-z0-9 ]', ' ', s).split())


AUTO_TIERS = ('id', 'name_1to1', 'name_alias')
ALIAS_GROUPS = ('geoff geoffrey', 'jeff jeffrey', 'mike michael', 'bob robert',
                'bill william', 'jim james', 'tom thomas', 'dan daniel', 'dave david',
                'liz elizabeth', 'jen jennifer', 'steve steven stephen', 'ben benjamin')
FIRST_NAMES = {name: group.split()[0] for group in ALIAS_GROUPS for name in group.split()}


def alias_key(name):
    first, space, rest = name.partition(' ')
    return (FIRST_NAMES[first], rest) if space and first in FIRST_NAMES else None


def spelling_slots(name):
    tokens = name.split()
    if len(tokens) >= 2 and all(t.isalpha() and len(t) >= 3 for t in tokens):
        for i, token in enumerate(tokens):
            if len(token) >= 5:
                yield (i, tuple(tokens[:i] + tokens[i + 1:])), token


def one_edit(a, b):
    if len(a) == len(b):
        diff = [i for i, (x, y) in enumerate(zip(a, b)) if x != y]
        return len(diff) == 1 or (len(diff) == 2 and diff[1] == diff[0] + 1
                                  and a[diff[0]] == b[diff[1]] and a[diff[1]] == b[diff[0]])
    if len(a) > len(b):
        a, b = b, a
    if len(b) != len(a) + 1:
        return False
    i = next((i for i, (x, y) in enumerate(zip(a, b)) if x != y), len(a))
    return a[i:] == b[i + 1:]


def fuzzy_links(contacts, people, existing, known_ids):
    """Unmatched account and spelling candidate must be unique in both directions."""
    slots = defaultdict(list)
    aliases = defaultdict(set)
    for name in contacts:
        if key := alias_key(name):
            aliases[key].add(name)
        for key, token in spelling_slots(name):
            slots[key].append((token, name))
    claimed_accounts = {(p, a) for p, a, *_ in existing} | set(known_ids or {})
    canonical = {cid: name for name, ids in contacts.items() for cid in ids}
    claimed_contacts = {(p, canonical[cid]) for p, _, cid, *_ in existing if cid in canonical}
    by_account, by_contact = defaultdict(set), defaultdict(set)
    spelling_edges = set()
    for name, accounts in people.items():
        spelling = {c for key, token in spelling_slots(name) for other, c in slots[key]
                      if one_edit(token, other)}
        candidates = spelling | aliases.get(alias_key(name), set())
        for platform, account in accounts:
            if (platform, account) not in claimed_accounts:
                spelling_edges.update((platform, account, c) for c in spelling)
                by_account[platform, account].update(candidates)
                for c in candidates:
                    by_contact[platform, c].add(account)
    for (platform, account), candidates in by_account.items():
        if len(candidates) == 1:
            name = next(iter(candidates))
            if ((platform, name) not in claimed_contacts and len(by_contact[platform, name]) == 1
                    and (platform, account, name) in spelling_edges):
                for cid in contacts[name]:
                    yield platform, account, cid, 'name_fuzzy', 'unique one-edit spelling match; exact remaining name'


def connect(path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(path.parent, 0o700)
    db = sqlite3.connect(path)
    os.chmod(path, 0o600)
    db.executescript(SCHEMA)
    if 'from_name' not in {r[1] for r in db.execute('PRAGMA table_info(contact_correction)')}:
        db.execute('ALTER TABLE contact_correction ADD COLUMN from_name TEXT')
        db.commit()
    return db


def ingest_connections(db, platform, relation, rows, now=None):
    """rows: [(name, account)] -- replaces that platform/relation snapshot atomically."""
    now = now or datetime.now(timezone.utc).isoformat(timespec='seconds')
    clean = {account: name.strip() for name, account in rows if len(norm(name).split()) >= 2}
    with db:
        db.execute('DELETE FROM connection WHERE platform=? AND relation=?', (platform, relation))
        db.executemany('INSERT INTO connection VALUES (?,?,?,?,?,?)',
                       [(platform, relation, a, n, norm(n), now) for a, n in clean.items()])
    return len(clean)


def ingest_contacts(db, rows, source):
    with db:
        db.execute('DELETE FROM contact WHERE source=?', (source,))
        db.executemany('INSERT OR REPLACE INTO contact VALUES (?,?,?,?)',
                       [(i, n, norm(n), source) for i, n in rows if len(norm(n).split()) >= 2])


def identity_overrides(db):
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='identity_override'").fetchone():
        return db.execute('SELECT * FROM identity_override ORDER BY platform, account, contact_norm').fetchall()
    return []


def rename_norm(db, old, new):
    """Move every per-person record from one normalized name to another (a rename or correction). Call inside a transaction."""
    db.execute('UPDATE OR IGNORE identity_override SET contact_norm=? WHERE contact_norm=?', (new, old))
    for table in ('suggestion', 'lookup', 'matching_dismissal'):  # derived records: a clash with the new name keeps the new name's row
        db.execute(f'UPDATE OR IGNORE {table} SET contact_norm=? WHERE contact_norm=?', (new, old))
        db.execute(f'DELETE FROM {table} WHERE contact_norm=?', (old,))


def display_names(db):
    return {name: display for _, _, name, decision, display in identity_overrides(db)
            if decision == 'confirm' and display}


def crossref(db, known_ids=None):
    """known_ids: {(platform, account): contact_id} from Beeper/email evidence (strong)."""
    contacts = defaultdict(set)
    for cid, nm in db.execute('SELECT id, norm FROM contact'):
        contacts[nm].add(cid)
    people = defaultdict(set)
    for platform, account, nm in db.execute('SELECT platform, account, norm FROM connection'):
        people[nm].add((platform, account))
    out = []
    contact_aliases = defaultdict(set)
    account_aliases = defaultdict(set)
    for nm in contacts:
        if key := alias_key(nm):
            contact_aliases[key].add(nm)
    for nm, accts in people.items():
        if key := alias_key(nm):
            for platform, account in accts:
                account_aliases[platform, key].add(account)
    for nm, accts in people.items():
        for platform, account in accts:
            for cid in (known_ids or {}).get((platform, account), []):
                out.append((platform, account, cid, 'id', 'account ID seen in message evidence'))
        cids = contacts.get(nm, set())
        if not cids:
            key = alias_key(nm)
            candidates = contact_aliases.get(key, set())
            if len(candidates) == 1:
                canonical = next(iter(candidates))
                for platform, account in accts:
                    if len(account_aliases[platform, key]) == 1 and not (known_ids or {}).get((platform, account)):
                        out.extend((platform, account, cid, 'name_alias', 'unique first-name alias; exact remaining name')
                                   for cid in contacts[canonical])
            continue
        per_platform = defaultdict(int)
        for platform, _ in accts:
            per_platform[platform] += 1
        for platform, account in accts:
            # Same-name contacts across sources are one person (merged once); only duplicate names on the platform side are ambiguous.
            tier = 'name_1to1' if per_platform[platform] == 1 else 'ambiguous'
            for cid in cids:
                out.append((platform, account, cid, tier, 'normalized full name'))
    out.extend(fuzzy_links(contacts, people, out, known_ids))
    overrides = identity_overrides(db)
    confirmed = {(p, a): n for p, a, n, decision, _ in overrides if decision == 'confirm'}
    rejected = {(p, a, cid) for p, a, n, decision, _ in overrides if decision == 'reject' for cid in contacts.get(n, ())}
    out = [r for r in out if r[:2] not in confirmed and r[:3] not in rejected]
    existing_accounts = {key for keys in people.values() for key in keys}
    out.extend((p, a, cid, 'id', 'user-confirmed account')
               for (p, a), n in confirmed.items() if (p, a) in existing_accounts for cid in contacts.get(n, ()))
    with db:
        db.execute('DELETE FROM link')
        db.executemany('INSERT OR REPLACE INTO link VALUES (?,?,?,?,?)', out)
    return out


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--db', type=Path, required=True)
    sub = p.add_subparsers(dest='cmd', required=True)
    c = sub.add_parser('connections'); c.add_argument('--platform', required=True); c.add_argument('--relation', default='friend'); c.add_argument('--json', type=Path, required=True)
    k = sub.add_parser('contacts'); k.add_argument('--ranked', type=Path, nargs='+', required=True)
    sub.add_parser('crossref')
    args = p.parse_args()
    db = connect(args.db)
    if args.cmd == 'connections':
        rows = json.loads(args.json.read_text())['rows']
        print('stored', ingest_connections(db, args.platform, args.relation, rows))
    elif args.cmd == 'contacts':
        for f in args.ranked:
            data = json.loads(f.read_text())
            rows = [(r.get('id'), r.get('n') or r.get('name')) for r in data]
            rows += [(f"{r['id']}:{a}", a) for r in data for a in r.get('aliases', []) if isinstance(a, str) and '@' not in a]
            ingest_contacts(db, rows, f.stem)
        print('contacts', db.execute('SELECT COUNT(*) FROM contact').fetchone()[0])
    else:
        crossref(db)
        for tier, n in db.execute('SELECT tier, COUNT(*) FROM link GROUP BY tier'):
            print(tier, n)


if __name__ == '__main__':
    main()
