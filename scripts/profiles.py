#!/usr/bin/env python3
"""Profile enrichment: relatives and basics from a person's own profile page text. Pure parser plus a store.

Source is what the page itself says (the "Married to" / "Family" blocks), recorded with its provenance so a
later reader can tell stated facts from guesses. Names are never merged into contacts here; relatives are
kept as their own rows so a post about "Laurel" can be recognized as family of someone you watch.
"""
import re, sqlite3
from datetime import datetime, timezone

SCHEMA = """CREATE TABLE IF NOT EXISTS relation (
  person TEXT NOT NULL, kind TEXT NOT NULL, other_name TEXT NOT NULL, source TEXT NOT NULL, collected_at TEXT NOT NULL,
  PRIMARY KEY (person, kind, other_name));
CREATE TABLE IF NOT EXISTS profile (
  person TEXT PRIMARY KEY, location TEXT, hometown TEXT, work TEXT, source TEXT NOT NULL, collected_at TEXT NOT NULL);"""
KIND = {'married to': 'spouse', 'in a relationship with': 'partner', 'engaged to': 'fiance'}
BLOCK_END = re.compile(r'^(Work|Education|Friends|Photos|Female|Male|Privacy|Posts|Contact info|Basic info|Personal details)$')


def parse_profile(text):
    lines = [l.strip() for l in text.splitlines()]
    lines = [l for l in lines if l and l not in ('·',)]
    out = {'relations': [], 'location': None, 'hometown': None}
    for i, l in enumerate(lines):
        low = l.lower()
        if low in KIND and i + 1 < len(lines):
            out['relations'].append((KIND[low], lines[i + 1]))
        if l == 'Family':
            for name in lines[i + 1:]:
                if BLOCK_END.match(name) or name.lower() in KIND:
                    break
                # Facebook lists family members by name; the role label (daughter, etc.) follows only when set.
                if re.fullmatch(r"[A-Za-z][A-Za-z.'\- ]+ [A-Za-z][A-Za-z.'\-]+", name):
                    out['relations'].append(('family', name))
        m = re.match(r'Lives in (.+)', l)
        if m: out['location'] = m.group(1)
        m = re.match(r'From (.+)', l)
        if m: out['hometown'] = m.group(1)
    seen, rel = set(), []
    for r in out['relations']:
        if r not in seen: seen.add(r); rel.append(r)
    out['relations'] = rel
    return out


def store(db, person, parsed, source):
    now = datetime.now(timezone.utc).isoformat(timespec='seconds')
    db.executescript(SCHEMA)
    with db:
        db.execute('DELETE FROM relation WHERE person=? AND source=?', (person, source))
        db.executemany('INSERT OR REPLACE INTO relation VALUES (?,?,?,?,?)', [(person, k, n, source, now) for k, n in parsed['relations']])
        db.execute('INSERT OR REPLACE INTO profile VALUES (?,?,?,?,?,?)', (person, parsed['location'], parsed['hometown'], None, source, now))


def relatives_of(db, person):
    return db.execute('SELECT kind, other_name FROM relation WHERE person=? ORDER BY kind, other_name', (person,)).fetchall()


def related_to_watched(db, mentioned_name, watched):
    """Who among `watched` (set of person ids) has `mentioned_name` as a stated relative? Exact full-name match only."""
    return sorted(p for (p,) in db.execute('SELECT person FROM relation WHERE lower(other_name)=lower(?)', (mentioned_name,)) if p in watched)
