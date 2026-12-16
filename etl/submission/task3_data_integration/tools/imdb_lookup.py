"""Durable IMDb lookup index; full source scans happen during preparation only."""
import gzip
import hashlib
import json
import sqlite3
import time
from collections import defaultdict
from pathlib import Path

import imdb_library_policy as base
import imdb_parallel_recall as policy
from imdb_pilot_v2 import DATA, TASK, norm

SCHEMA = 'imdb-lookup-v1'
FILES = ('title.basics', 'title.crew', 'name.basics', 'title.principals')


def dumps(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'), sort_keys=True)


def digest(value):
    return hashlib.sha256(dumps(value).encode()).hexdigest()


def metadata():
    result = {n: json.loads((DATA / (n + '.tsv.gz.json')).read_text(encoding='utf-8')) for n in FILES}
    for n, m in result.items():
        if (DATA / (n + '.tsv.gz')).stat().st_size != m['bytes']:
            raise ValueError('IMDb source size changed: ' + n)
    return result


def signature(sources, scope):
    return digest(dict(schema=SCHEMA, scope=scope,
                       sources={n: m['sha256'] for n, m in sources.items()}))


def open_readonly(path):
    c = sqlite3.connect(Path(path).resolve().as_uri() + '?mode=ro', uri=True, timeout=30)
    c.execute('PRAGMA query_only=ON')
    return c


def schema(c):
    c.executescript('''
        CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY,value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS names(nid TEXT PRIMARY KEY,nkey TEXT,name TEXT,line INTEGER);
        CREATE INDEX IF NOT EXISTS names_key ON names(nkey);
        CREATE TABLE IF NOT EXISTS crew(tid TEXT PRIMARY KEY,data TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS principal(tid TEXT,ordering INTEGER,data TEXT,
          PRIMARY KEY(tid,ordering));
        CREATE TABLE IF NOT EXISTS person_work(nid TEXT,role TEXT,tid TEXT,
          PRIMARY KEY(nid,role,tid));
        CREATE TABLE IF NOT EXISTS key_work(nkey TEXT,role TEXT,tid TEXT,
          PRIMARY KEY(nkey,role,tid));
    ''')


def get_meta(c, key, default=None):
    row = c.execute('SELECT value FROM meta WHERE key=?', (key,)).fetchone()
    return json.loads(row[0]) if row else default


def set_meta(c, key, value):
    c.execute('INSERT OR REPLACE INTO meta VALUES (?,?)', (key, dumps(value)))


def prepare(path, sources, scope, pilot_cache=None):
    """Caller holds an exclusive process lock for this index path.

    Full builds checkpoint each 50k source lines in the same transaction as rows.
    Reopening compressed input after interruption only replays decompression to
    that line; committed index rows are neither deleted nor duplicated.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    sig = signature(sources, scope)
    with sqlite3.connect(path, timeout=30) as c:
        c.execute('PRAGMA journal_mode=WAL')
        c.execute('PRAGMA synchronous=FULL')
        c.execute('PRAGMA cache_size=-65536')
        schema(c)
        old = get_meta(c, 'signature')
        if old and old != sig:
            raise ValueError('IMDb index source/scope differs; choose a new index file')
        set_meta(c, 'signature', sig)
        set_meta(c, 'scope', scope)
        c.commit()
        if get_meta(c, 'ready'):
            return
        if pilot_cache is not None:
            # Explicitly restricted to the exact, already evaluated 1000 inputs.
            # Cached profiles are source rows, not previously accepted decisions.
            root = Path(pilot_cache)
            cache = json.loads((root / 'merged_candidates_cache.json').read_text(encoding='utf-8'))
            rel = json.loads((root / 'person_work_relations.json').read_text(encoding='utf-8'))
            for nid, row in cache['names'].items():
                c.execute('INSERT OR REPLACE INTO names VALUES (?,?,?,?)',
                          (nid, norm(row['name']), row['name'], row['source_line']))
            for tid, row in cache['directors'].items():
                c.execute('INSERT OR REPLACE INTO crew VALUES (?,?)', (tid, dumps(row)))
            for tid, rows in cache['principals'].items():
                for row in rows:
                    c.execute('INSERT OR REPLACE INTO principal VALUES (?,?,?)',
                              (tid, int(row['ordering']), dumps(row)))
            for role, name in [('director', 'directors'), ('actor', 'actors')]:
                for key, ids in rel[name].items():
                    c.executemany('INSERT OR IGNORE INTO key_work VALUES (?,?,?)',
                                  ((key, role, tid) for tid in ids))
            set_meta(c, 'ready', True)
            c.commit()
            return
        # Full mode has no sample cache dependency.
        for name in FILES:
            marker = 'verified:' + name
            if not get_meta(c, marker):
                h = hashlib.sha256()
                with (DATA / (name + '.tsv.gz')).open('rb') as f:
                    for block in iter(lambda: f.read(4 * 1024 * 1024), b''):
                        h.update(block)
                if h.hexdigest() != sources[name]['sha256']:
                    raise ValueError('IMDb source hash mismatch: ' + name)
                set_meta(c, marker, True)
                c.commit()
        base.build_index(sources)
        with open_readonly(base.INDEX) as titles:
            film_ids = {row[0] for row in titles.execute('SELECT tconst FROM title')}
        for name in ('name.basics', 'title.crew', 'title.principals'):
            if get_meta(c, 'complete:' + name):
                continue
            previous = get_meta(c, 'line:' + name, 1)
            started = time.perf_counter()
            print(dumps(dict(event='index_source_started', source=name, resume_line=previous)), flush=True)
            with gzip.open(DATA / (name + '.tsv.gz'), 'rt', encoding='utf-8') as f:
                header = f.readline().rstrip('\r\n').split('\t')
                line_no = 1
                for line_no, line in enumerate(f, 2):
                    if line_no <= previous:
                        continue
                    cells = line.rstrip('\r\n').split('\t')
                    if name == 'name.basics':
                        c.execute('INSERT OR REPLACE INTO names VALUES (?,?,?,?)',
                                  (cells[0], norm(cells[1]), cells[1], line_no))
                    elif cells[0] in film_ids:
                        if name == 'title.crew':
                            ids = [] if cells[1] == '\\N' else cells[1].split(',')
                            c.execute('INSERT OR REPLACE INTO crew VALUES (?,?)',
                                      (cells[0], dumps(dict(ids=ids, source_line=line_no))))
                            c.executemany('INSERT OR IGNORE INTO person_work VALUES (?,?,?)',
                                          ((nid, 'director', cells[0]) for nid in ids))
                        elif cells[3] in ('actor', 'actress'):
                            row = {k: None if v == '\\N' else v for k, v in zip(header, cells)}
                            row['source_line'] = line_no
                            c.execute('INSERT OR REPLACE INTO principal VALUES (?,?,?)',
                                      (cells[0], int(cells[1]), dumps(row)))
                            c.execute('INSERT OR IGNORE INTO person_work VALUES (?,?,?)',
                                      (cells[2], 'actor', cells[0]))
                    if line_no % 50000 == 0:
                        set_meta(c, 'line:' + name, line_no)
                        c.commit()
                    if line_no % 1000000 == 0:
                        print(dumps(dict(event='index_progress', source=name, line=line_no,
                                         seconds=round(time.perf_counter() - started, 2))), flush=True)
                set_meta(c, 'line:' + name, line_no)
                set_meta(c, 'complete:' + name, True)
                c.commit()
        set_meta(c, 'ready', True)
        c.commit()


class Adapter:
    """Use the unchanged title recall, person recall and v5.1 decisions."""
    keys = staticmethod(policy.keys)
    credits = staticmethod(policy.credits)
    person_key = staticmethod(policy.person_key)
    decide = staticmethod(policy.decide)
    candidate_info = staticmethod(policy.candidate_info)
    adjust_candidate = staticmethod(policy.adjust_candidate)
    summary_info = staticmethod(policy.summary_info)

    def __init__(self, path, expected_signature):
        self.path = path
        self.expected_signature = expected_signature

    def title_uniqueness_audit(self, products, sources):
        # v3+ candidate_info replaces the old v2 article-collision test. Exact
        # uniqueness is checked across all recalled distinct IDs by v5.1.
        return {}

    def load_candidates(self, products, sources):
        titles, by_key = base.retrieve_titles(products)
        with open_readonly(self.path) as c:
            if (get_meta(c, 'signature') != self.expected_signature or not get_meta(c, 'ready')):
                raise ValueError('IMDb lookup index is incomplete or changed')
            rel = {'directors': {}, 'actors': {}}
            for roles, label, role in [({'director'}, 'directors', 'director'),
                                       ({'actor', 'starring'}, 'actors', 'actor')]:
                wanted = set().union(*(base.credits(p, roles) for p in products))
                for key in wanted:
                    rows = c.execute('''SELECT pw.tid FROM names n JOIN person_work pw ON pw.nid=n.nid
                        WHERE n.nkey=? AND pw.role=? UNION SELECT tid FROM key_work WHERE nkey=? AND role=?''',
                                     (key, role, key, role))
                    rel[label][key] = [r[0] for r in rows]
            fresh, _ = policy.merge_person_recall(products, titles, by_key, rel)
            titles.update(fresh)
            directors, principals, names = {}, defaultdict(list), {}
            needed = set()
            for tid in titles:
                row = c.execute('SELECT data FROM crew WHERE tid=?', (tid,)).fetchone()
                if row is None:
                    raise ValueError('Missing indexed crew profile: ' + tid)
                directors[tid] = json.loads(row[0])
                needed.update(directors[tid]['ids'])
                for (data,) in c.execute('SELECT data FROM principal WHERE tid=? ORDER BY ordering', (tid,)):
                    item = json.loads(data)
                    principals[tid].append(item)
                    needed.add(item['nconst'])
            for nid in needed:
                row = c.execute('SELECT name,line FROM names WHERE nid=?', (nid,)).fetchone()
                if row:
                    names[nid] = dict(name=row[0], source_line=row[1])
        base.catalog_titles.update(titles)
        return titles, directors, names, dict(principals), by_key
