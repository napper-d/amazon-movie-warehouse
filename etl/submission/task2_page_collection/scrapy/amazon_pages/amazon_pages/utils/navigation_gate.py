"""One-host, process-safe navigation spacing. SQLite must be on a local disk."""
import sqlite3
import json
import time
from contextlib import contextmanager
from pathlib import Path


class SourcePausedError(ValueError):
    pass


class NavigationGate:
    def __init__(self, path):
        self.path = str(path)

    @contextmanager
    def connect(self):
        conn = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        conn.execute("PRAGMA busy_timeout=10000")
        try:
            yield conn
        finally:
            conn.close()

    @classmethod
    def create(cls, path, interval, budget):
        gate = cls(path)
        with gate.connect() as conn:
            conn.executescript("CREATE TABLE control(id INTEGER PRIMARY KEY, interval REAL, deadline REAL, "
                "last_start REAL, stopped TEXT); CREATE TABLE admissions(sequence INTEGER PRIMARY KEY, "
                "worker TEXT, url TEXT, monotonic REAL, wall_time REAL); "
                "CREATE INDEX admissions_worker ON admissions(worker,monotonic); "
                "CREATE TABLE manual_waiters(worker TEXT PRIMARY KEY, started REAL);")
            conn.execute("CREATE TABLE identity_reviews(attempt_id INTEGER PRIMARY KEY, worker TEXT, asin TEXT)")
            conn.executescript("CREATE TABLE source_health(id INTEGER PRIMARY KEY, policy TEXT, stop_file TEXT, "
                "cooldown_until REAL, cooldown_count INTEGER); "
                "INSERT INTO source_health VALUES(1,NULL,'',0,0); "
                "CREATE TABLE terminal_targets(sequence INTEGER PRIMARY KEY, asin TEXT UNIQUE, attempt_id INTEGER, "
                "worker TEXT, category TEXT, completed_at REAL); "
                "CREATE TABLE cooldown_events(sequence INTEGER PRIMARY KEY, reason TEXT, seconds REAL, wall_time REAL);")
            conn.execute("INSERT INTO control VALUES(1,?,?,NULL,NULL)",
                         (interval, time.monotonic() + budget))
        return gate

    def configure_long_running(self, policy, stop_file='', *, enabled=True):
        from amazon_pages.utils.long_running import HealthPolicy
        policy = json.dumps(HealthPolicy.load(policy).values()) if enabled else None
        with self.connect() as conn:
            conn.execute('UPDATE source_health SET policy=?,stop_file=? WHERE id=1',
                         (policy, str(stop_file)))

    def record_target(self, asin, attempt_id, worker, category):
        """Count each completed ASIN once, across workers/chunks; never count individual retries."""
        from amazon_pages.utils.long_running import HealthPolicy
        if category not in ('normal', 'transient', 'review', 'unavailable'):
            raise ValueError('invalid_terminal_category')
        with self.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            raw, until, count = conn.execute('SELECT policy,cooldown_until,cooldown_count FROM source_health').fetchone()
            if raw is None:
                raise ValueError('long_running_gate_not_configured')
            policy = HealthPolicy.load(json.loads(raw))
            current = time.monotonic()
            inserted = conn.execute('INSERT OR IGNORE INTO terminal_targets(asin,attempt_id,worker,category,completed_at) '
                                   'VALUES(?,?,?,?,?)', (asin, attempt_id, worker, category, current)).rowcount
            # Results of already admitted requests may return during cooling.
            # Save them, but do not extend cooling or reuse them in the next health window.
            if inserted and current >= until and category != 'unavailable':
                rows = conn.execute('SELECT category FROM terminal_targets WHERE completed_at>=? '
                                    'ORDER BY sequence DESC LIMIT ?', (until, policy.window)).fetchall()
                trigger = policy.trigger([r[0] for r in reversed(rows)])
                if trigger:
                    if count >= len(policy.cooldown_seconds):
                        conn.execute('UPDATE control SET stopped=coalesce(stopped,?) WHERE id=1',
                                     ('source_health_recovery_exhausted:' + trigger,))
                    else:
                        delay = policy.cooldown_seconds[count]
                        conn.execute('UPDATE source_health SET cooldown_until=?,cooldown_count=? WHERE id=1',
                                     (current + delay, count + 1))
                        conn.execute('INSERT INTO cooldown_events(reason,seconds,wall_time) VALUES(?,?,?)',
                                     (trigger, delay, time.time()))
            conn.commit()
        return self.health()

    def health(self):
        with self.connect() as conn:
            if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='source_health'").fetchone():
                stopped = conn.execute('SELECT stopped FROM control').fetchone()[0]
                return {'enabled': False, 'state': 'stopped' if stopped else 'running',
                        'cooldown_remaining_seconds': 0, 'cooldowns_used': 0,
                        'terminal_target_counts': {}, 'cooldown_events': [], 'stopped': stopped}
            raw, until, count = conn.execute('SELECT policy,cooldown_until,cooldown_count FROM source_health').fetchone()
            stopped = conn.execute('SELECT stopped FROM control').fetchone()[0]
            totals = dict(conn.execute('SELECT category,count(*) FROM terminal_targets GROUP BY category').fetchall())
            events = [dict(zip(('reason', 'seconds', 'wall_time'), row)) for row in conn.execute(
                'SELECT reason,seconds,wall_time FROM cooldown_events ORDER BY sequence')]
        remaining = max(0, until - time.monotonic())
        return {'enabled': raw is not None, 'state': 'stopped' if stopped else ('cooling' if remaining else 'running'),
                'cooldown_remaining_seconds': remaining, 'cooldowns_used': count,
                'terminal_target_counts': totals, 'cooldown_events': events, 'stopped': stopped}

    def stop(self, reason):
        with self.connect() as conn:
            conn.execute("UPDATE control SET stopped=coalesce(stopped,?) WHERE id=1", (reason,))

    def record_identity_review(self, attempt_id, worker, asin, limit):
        """One batch-wide bound across workers and chunks; duplicate registration is harmless."""
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("INSERT OR IGNORE INTO identity_reviews VALUES(?,?,?)", (attempt_id, worker, asin))
            count = conn.execute("SELECT count(*) FROM identity_reviews").fetchone()[0]
            if count >= limit:
                conn.execute("UPDATE control SET stopped=coalesce(stopped,?) WHERE id=1",
                             ("identity_mismatch_review_limit_reached",))
            conn.commit()
            return count

    def manual_wait(self, worker, waiting):
        with self.connect() as conn:
            if waiting:
                conn.execute("INSERT OR IGNORE INTO manual_waiters VALUES(?,?)", (worker, time.monotonic()))
            else:
                conn.execute("DELETE FROM manual_waiters WHERE worker=?", (worker,))

    def acquire(self, worker, url, pause_path=None, worker_interval=0):
        # No future reservations: a delayed worker cannot accumulate permits.
        while True:
            if pause_path and Path(pause_path).exists():
                raise SourcePausedError("shared_source_pause")
            with self.connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                interval, deadline, last, stopped = conn.execute("SELECT interval,deadline,last_start,stopped FROM control").fetchone()
                current = time.monotonic()
                if stopped or current >= deadline:
                    conn.rollback()
                    raise SourcePausedError(stopped or "batch_deadline")
                health_exists = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='source_health'").fetchone()
                until, stop_file = (conn.execute('SELECT cooldown_until,stop_file FROM source_health').fetchone()
                                    if health_exists else (0, ''))
                if stop_file and Path(stop_file).exists():
                    conn.rollback()
                    raise SourcePausedError('operator_stop_file')
                previous = conn.execute("SELECT max(monotonic) FROM admissions WHERE worker=?", (worker,)).fetchone()[0]
                waiting = conn.execute("SELECT count(*) FROM manual_waiters").fetchone()[0]
                # Allow one initial product probe per worker so both visible
                # windows can present their own check. Hold subsequent products
                # while a person is handling a check in either browser.
                probed = conn.execute("SELECT count(*) FROM admissions WHERE worker=? AND url NOT LIKE '%/robots.txt'",
                                      (worker,)).fetchone()[0]
                held = waiting and probed and not url.split("?", 1)[0].endswith("/robots.txt")
                due = max((last + interval) if last is not None else current,
                          (previous + worker_interval) if previous is not None else current, until)
                if current >= due and not held:
                    wall = time.time()
                    cursor = conn.execute("INSERT INTO admissions(worker,url,monotonic,wall_time) VALUES(?,?,?,?)",
                                          (worker, url, current, wall))
                    conn.execute("UPDATE control SET last_start=? WHERE id=1", (current,))
                    conn.commit()
                    return {"sequence": cursor.lastrowid, "worker": worker,
                            "admitted_monotonic": current, "admitted_wall_time": wall,
                            "global_interval_seconds": interval, "worker_interval_seconds": worker_interval}
                conn.rollback()
            time.sleep(0.2 if held else min(0.2, max(0, due - current)))

    def summary(self):
        with self.connect() as conn:
            rows = conn.execute("SELECT sequence,worker,url,monotonic,wall_time FROM admissions ORDER BY sequence").fetchall()
            state = conn.execute("SELECT interval,stopped FROM control").fetchone()
        gaps = [b[3] - a[3] for a, b in zip(rows, rows[1:])]
        return {"admissions": [dict(zip(("sequence", "worker", "url", "monotonic", "wall_time"), row)) for row in rows],
                "minimum_admission_gap_seconds": min(gaps) if gaps else None,
                "spacing_passed": all(gap >= state[0] for gap in gaps), "stopped": state[1],
                "scope": "navigation admission, not individual HTTP packets or browser subresources",
                "source_health": self.health()}
