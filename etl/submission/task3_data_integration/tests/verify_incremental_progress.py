"""Counter rollback, correction and bounded status reads; run against staging."""
import contextlib
import io
import json
from pathlib import Path
import sqlite3
import uuid
from types import SimpleNamespace
from unittest.mock import patch


def verify(etl):
    import merge_progress as progress
    c=sqlite3.connect(':memory:',isolation_level=None);c.row_factory=sqlite3.Row
    c.executescript((etl.TASK/'sql/04_entity_merge.sql').read_text(encoding='utf-8'))
    with etl.transaction(c):progress.install(c);progress.seed(c)
    c.execute("INSERT INTO run VALUES ('test','{}',1)")
    def decision(a,b='b'):
        c.execute("INSERT OR IGNORE INTO decision VALUES ('movie',?,?,'suggest_merge','fixture','{}',1,NULL,NULL)",(a,b))
    decision('a');decision('a')
    assert progress.snapshot(c)[1]==[dict(kind='movie',decision='suggest_merge',count=1)]
    try:
        with etl.transaction(c):
            decision('x');c.execute("UPDATE decision SET cluster_decision='review' WHERE left_id='a'")
            raise RuntimeError('rollback fixture')
    except RuntimeError:pass
    assert progress.snapshot(c)[1]==[dict(kind='movie',decision='suggest_merge',count=1)]
    c.execute("UPDATE decision SET cluster_decision='review' WHERE left_id='a'")
    assert progress.snapshot(c)[1]==[dict(kind='movie',decision='review',count=1)]
    c.execute("UPDATE decision SET kind='person' WHERE left_id='a'")
    assert progress.snapshot(c)[1]==[dict(kind='person',decision='review',count=1)]
    c.execute("DELETE FROM decision")
    assert progress.snapshot(c)[1]==[]
    try:progress.seed(c);raise AssertionError('Second seed must fail')
    except ValueError:pass
    @contextlib.contextmanager
    def connection(*args,**kwargs):yield c
    denied=set(progress.TABLES)|{'decision'}
    def authorizer(action,name,*rest):
        return sqlite3.SQLITE_DENY if action==sqlite3.SQLITE_READ and name in denied else sqlite3.SQLITE_OK
    c.set_authorizer(authorizer)
    directory=etl.TASK/'output'/('counter_unit_'+uuid.uuid4().hex[:8]);directory.mkdir(parents=True)
    with patch.object(etl,'db',connection),contextlib.redirect_stdout(io.StringIO()):
        value=etl.status(SimpleNamespace(work=Path(directory)))
        assert value['counts']['product']==0
    c.set_authorizer(None);c.close()
    return dict(rollback=True,duplicate_insert=True,cluster_revision=True,kind_revision=True,
                delete=True,reseed_rejected=True,status_reads_no_history=True)


def compare(c,etl):
    """Independent full-query oracle for the small completed regression run."""
    import merge_progress as progress
    counts,decisions,collections,identities=progress.snapshot(c)
    assert counts=={t:c.execute('SELECT count(*) FROM '+t).fetchone()[0] for t in progress.TABLES}
    assert decisions==[dict(r) for r in c.execute('SELECT kind,decision,count(*) count FROM effective_decision GROUP BY kind,decision ORDER BY kind,decision')]
    assert collections==[dict(r) for r in c.execute('SELECT status,count(*) products FROM collection_product GROUP BY status ORDER BY status')]
    assert identities==[dict(r) for r in c.execute('SELECT identity_status,count(*) movies FROM movie GROUP BY identity_status ORDER BY identity_status')]
