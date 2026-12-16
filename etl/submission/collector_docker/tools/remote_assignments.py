"""Host-only atomic reservations; no cloud database or browser dependency."""
from pathlib import Path
import hashlib
import json

ROOT = Path(__file__).resolve().parents[1]
MIGRATION = '001_remote_assignments'


def migrate(conn):
    # Short transactions only. This lock does not control browser navigation.
    conn.execute('SET LOCAL lock_timeout = \'5s\'')
    conn.execute('SELECT pg_advisory_xact_lock(204182,710)')
    conn.execute('CREATE TABLE IF NOT EXISTS crawl.portable_schema_migrations '
                 '(name text PRIMARY KEY,applied_at timestamptz NOT NULL DEFAULT now())')
    if conn.execute('SELECT 1 FROM crawl.portable_schema_migrations WHERE name=%s', (MIGRATION,)).fetchone():
        return False
    conn.execute((ROOT/'sql/001_remote_assignments.sql').read_text('utf-8'))
    conn.execute('INSERT INTO crawl.portable_schema_migrations(name) VALUES (%s)', (MIGRATION,))
    return True


def get_assignment(conn, node_id, assignment_id):
    row = conn.execute('SELECT payload FROM crawl.remote_assignments WHERE node_id=%s AND assignment_id=%s',
                       (node_id, assignment_id)).fetchone()
    return row[0] if row else None


def reserve(conn, *, node_id, assignment_id, count, server_ip, ssh_user, ssh_port,
            remote_directory, config, compose_text, excluded=(), allow_retries=False):
    from psycopg.types.json import Jsonb
    if type(count) is not int or count < 1:
        raise ValueError('count must be positive')
    conn.execute('SELECT pg_advisory_xact_lock(204182,710)')
    old = get_assignment(conn, node_id, assignment_id)
    target = dict(count=count, server_ip=server_ip, ssh_user=ssh_user, ssh_port=ssh_port,
                  remote_directory=remote_directory)
    if old:
        if old['target'] != target:
            raise ValueError('existing assignment has different count or server; use its original options')
        require_reserved(conn, old)
        return old, False
    if allow_retries and conn.execute("SELECT 1 FROM crawl.crawl_attempts WHERE outcome='running' LIMIT 1").fetchone():
        raise ValueError('local acquisition is still running; stop it before assigning retries')
    fresh_only = ("AND q.attempt_count=0 "
        "AND NOT EXISTS (SELECT 1 FROM crawl.crawl_attempts a WHERE a.product_id=q.product_id) "
        "AND NOT EXISTS (SELECT 1 FROM crawl.page_evidence e WHERE e.product_id=q.product_id) ") if not allow_retries else ''
    rows = conn.execute("SELECT q.product_id,q.notes,q.attempt_count FROM crawl.crawl_queue q "
        "WHERE q.crawl_status='pending' " + fresh_only +
        "AND q.product_id~'^[A-Z0-9]{10}$' AND NOT (q.product_id=ANY(%s)) "
        "AND NOT EXISTS (SELECT 1 FROM crawl.remote_assignment_items i WHERE i.product_id=q.product_id AND i.state='reserved') "
        "ORDER BY md5(q.product_id || %s),q.product_id LIMIT %s FOR UPDATE OF q SKIP LOCKED",
        (list(excluded), node_id+'/'+assignment_id, count)).fetchall()
    if len(rows) != count:
        raise ValueError(f'not enough eligible pending ASINs: requested {count}, available {len(rows)}; no reservation committed')
    asins = [r[0] for r in rows]
    body = ('\n'.join(asins)+'\n').encode()
    payload = dict(node_id=node_id, assignment_id=assignment_id, target=target, asins=asins,
                   asins_sha256=hashlib.sha256(body).hexdigest(), config=config, compose=compose_text,
                   excluded_asin_count=len(excluded), database_status='assigned_remote', package_size=200)
    if allow_retries:
        history = dict(conn.execute('SELECT product_id,max(attempt_id) FROM crawl.crawl_attempts '
            'WHERE product_id=ANY(%s) GROUP BY product_id', (asins,)).fetchall())
        payload['retry_baseline'] = {asin: {'attempt_count': attempts, 'last_attempt_id': history.get(asin)}
                                     for asin,notes,attempts in rows}
    conn.execute('INSERT INTO crawl.remote_assignments '
        '(node_id,assignment_id,server_ip,ssh_user,ssh_port,remote_directory,item_count,asins_sha256,payload) '
        'VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)',
        (node_id,assignment_id,server_ip,ssh_user,ssh_port,remote_directory,count,payload['asins_sha256'],Jsonb(payload)))
    with conn.cursor() as cur:
        cur.executemany('INSERT INTO crawl.remote_assignment_items '
            '(node_id,assignment_id,product_id,ordinal,previous_notes) VALUES (%s,%s,%s,%s,%s)',
            [(node_id,assignment_id,asin,n,notes) for n,(asin,notes,attempts) in enumerate(rows,1)])
    conn.execute("UPDATE crawl.crawl_queue SET crawl_status='assigned_remote',last_state_at=now() "
                 'WHERE product_id=ANY(%s)', (asins,))
    return payload, True


def require_reserved(conn, payload):
    node, assignment = payload['node_id'], payload['assignment_id']
    rows = conn.execute('SELECT i.product_id,i.state,q.crawl_status,q.attempt_count '
        'FROM crawl.remote_assignment_items i JOIN crawl.crawl_queue q USING(product_id) '
        'WHERE i.node_id=%s AND i.assignment_id=%s', (node,assignment)).fetchall()
    if (len(rows) != len(payload['asins']) or {r[0] for r in rows} != set(payload['asins'])
            or any(r[1:3] != ('reserved','assigned_remote') for r in rows)):
        raise ValueError('assignment is released, partly imported or no longer reserved; will not upload it')
    require_unchanged_history(conn, payload, [(r[0],r[3]) for r in rows])


def require_unchanged_history(conn, payload, rows):
    """Retries retain their old history; reservation must not hide new activity."""
    baseline = payload.get('retry_baseline', {})
    history = dict(conn.execute('SELECT product_id,max(attempt_id) FROM crawl.crawl_attempts '
        'WHERE product_id=ANY(%s) GROUP BY product_id', ([r[0] for r in rows],)).fetchall())
    for asin,count in rows:
        previous = baseline.get(asin, {'attempt_count': 0, 'last_attempt_id': None})
        if count != previous['attempt_count'] or history.get(asin) != previous['last_attempt_id']:
            raise ValueError('attempt history changed after reservation')


def release(conn, node_id, assignment_id):
    conn.execute('SELECT pg_advisory_xact_lock(204182,710)')
    payload = get_assignment(conn,node_id,assignment_id)
    if payload is None:
        raise ValueError('assignment not found')
    rows = conn.execute("SELECT i.product_id,q.crawl_status,q.attempt_count FROM crawl.remote_assignment_items i "
        "JOIN crawl.crawl_queue q USING(product_id) WHERE i.node_id=%s AND i.assignment_id=%s "
        "AND i.state='reserved' ORDER BY i.product_id FOR UPDATE OF q", (node_id,assignment_id)).fetchall()
    if any(r[1] != 'assigned_remote' for r in rows):
        raise ValueError('reserved queue state changed; release refused')
    require_unchanged_history(conn,payload,[(r[0],r[2]) for r in rows])
    ids = [r[0] for r in rows]
    conn.execute("UPDATE crawl.crawl_queue SET crawl_status='pending',last_state_at=now() WHERE product_id=ANY(%s)", (ids,))
    conn.execute("UPDATE crawl.remote_assignment_items SET state='released',changed_at=now() "
        "WHERE node_id=%s AND assignment_id=%s AND state='reserved'", (node_id,assignment_id))
    return len(ids)


def ownership(conn, records, *, lock=False):
    if not records:
        return {}
    if conn.execute("SELECT to_regclass('crawl.remote_assignment_items')").fetchone()[0] is None:
        return {}
    statement = ('SELECT product_id,node_id,assignment_id,state FROM crawl.remote_assignment_items '
        'WHERE product_id=ANY(%s)')
    if lock:
        statement += ' ORDER BY product_id,node_id,assignment_id FOR UPDATE'
    rows = conn.execute(statement, ([r['asin'] for r in records],)).fetchall()
    return {(r[0],r[1],r[2]): r[3] for r in rows}


def import_eligibility(record, queue_state, owners, *, active_asins=None):
    key = (record['asin'],record['node_id'],record['assignment_id'])
    own = owners.get(key)
    active = (record['asin'] in active_asins if active_asins is not None else
              any(asin == record['asin'] and state == 'reserved'
                  for (asin,_,_),state in owners.items()))
    if queue_state and queue_state[0] == 'assigned_remote' and own == 'reserved':
        return True
    # Released/stale assignments must never be imported, even before reassignment.
    return queue_state == ('pending',0) and own is None and not active


def reserved_baselines(conn, records):
    """Use the DB reservation, not incoming files, to authorize historical retries."""
    rows = conn.execute('SELECT i.product_id,i.node_id,i.assignment_id,a.payload '
        'FROM crawl.remote_assignment_items i JOIN crawl.remote_assignments a USING(node_id,assignment_id) '
        "WHERE i.state='reserved' AND i.product_id=ANY(%s)", ([r['asin'] for r in records],)).fetchall()
    return {(asin,node,assignment): payload.get('retry_baseline', {}).get(
        asin, {'attempt_count': 0, 'last_attempt_id': None}) for asin,node,assignment,payload in rows}


def mark_imported(conn, record):
    mark_imported_batch(conn, [record])


def mark_imported_batch(conn, records):
    """Check and transition all new captures in the caller's bundle transaction."""
    owners = ownership(conn, records, lock=True)
    active = {asin for (asin,_,_),state in owners.items() if state == 'reserved'}
    keys = []
    for record in records:
        key = (record['asin'],record['node_id'],record['assignment_id'])
        if key not in owners:
            if record['asin'] in active:
                raise ValueError('assignment ownership changed before import')
            continue  # Legacy, unreserved pending captures remain supported.
        if owners[key] != 'reserved':
            raise ValueError('assignment ownership changed before import')
        keys.append(key)
    if not keys:
        return
    rows = conn.execute("UPDATE crawl.remote_assignment_items AS i SET state='imported',changed_at=now() "
        'FROM unnest(%s::text[],%s::text[],%s::text[]) AS wanted(product_id,node_id,assignment_id) '
        'WHERE i.product_id=wanted.product_id AND i.node_id=wanted.node_id '
        "AND i.assignment_id=wanted.assignment_id AND i.state='reserved' "
        'RETURNING i.product_id,i.node_id,i.assignment_id',
        tuple(list(column) for column in zip(*keys))).fetchall()
    if set(rows) != set(keys) or len(rows) != len(keys):
        raise ValueError('assignment ownership changed before import')
