"""Small transaction-local counters; historical scans only during initial seed."""
TABLES=('product','credit','source_assertion','movie','person','movie_person',
        'product_movie','collection_product','collection_member')
VERSION=1


def install(c):
    c.execute('''CREATE TABLE IF NOT EXISTS progress_metric(
        scope TEXT NOT NULL,key TEXT NOT NULL,n INTEGER NOT NULL CHECK(n>=0),
        PRIMARY KEY(scope,key))''')
    def plus(scope,key):
        return f'''INSERT INTO progress_metric VALUES ({scope},{key},1)
            ON CONFLICT(scope,key) DO UPDATE SET n=n+1;'''
    def minus(scope,key):
        return f'UPDATE progress_metric SET n=n-1 WHERE scope={scope} AND key={key};'
    def triggers(table,suffix,scope,newkey,oldkey,update_columns=None):
        c.execute(f'''CREATE TRIGGER IF NOT EXISTS pm_{table}_{suffix}_insert AFTER INSERT ON {table}
            BEGIN {plus(scope,newkey)} END''')
        c.execute(f'''CREATE TRIGGER IF NOT EXISTS pm_{table}_{suffix}_delete AFTER DELETE ON {table}
            BEGIN {minus(scope,oldkey)} END''')
        if update_columns:
            c.execute(f'''CREATE TRIGGER IF NOT EXISTS pm_{table}_{suffix}_update
                AFTER UPDATE OF {update_columns} ON {table}
                BEGIN {minus(scope,oldkey)} {plus(scope,newkey)} END''')
    for table in TABLES:triggers(table,'count',"'table'",repr(table),repr(table))
    for table,column,scope in [('collection_product','status','collection'),('movie','identity_status','identity')]:
        triggers(table,'state',repr(scope),'NEW.'+column,'OLD.'+column,column)
    # Decision kind can also be corrected; use the proper scope on both sides.
    for event,body in [
        ('insert',plus("'decision:'||NEW.kind",'coalesce(NEW.cluster_decision,NEW.decision)')),
        ('delete',minus("'decision:'||OLD.kind",'coalesce(OLD.cluster_decision,OLD.decision)')),
        ('update',minus("'decision:'||OLD.kind",'coalesce(OLD.cluster_decision,OLD.decision)')+
                  plus("'decision:'||NEW.kind",'coalesce(NEW.cluster_decision,NEW.decision)'))]:
        clause='UPDATE OF kind,decision,cluster_decision' if event=='update' else event.upper()
        c.execute(f'CREATE TRIGGER IF NOT EXISTS pm_decision_{event} AFTER {clause} ON decision BEGIN {body} END')


def seed(c):
    """Exactly once, while the writer is stopped and under a transaction."""
    if c.execute("SELECT n FROM progress_metric WHERE scope='meta' AND key='version'").fetchone():
        raise ValueError('Counters already initialized; refuse to add historical totals twice')
    for table in TABLES:
        c.execute('INSERT INTO progress_metric SELECT ?,?,count(*) FROM '+table,('table',table))
    c.execute("INSERT INTO progress_metric SELECT 'collection',status,count(*) FROM collection_product GROUP BY status")
    c.execute("INSERT INTO progress_metric SELECT 'identity',identity_status,count(*) FROM movie GROUP BY identity_status")
    c.execute("INSERT INTO progress_metric SELECT 'decision:'||kind,coalesce(cluster_decision,decision),count(*) FROM decision GROUP BY kind,coalesce(cluster_decision,decision)")
    c.execute("INSERT INTO progress_metric VALUES ('meta','version',?)",(VERSION,))


def snapshot(c):
    values={(r[0],r[1]):r[2] for r in c.execute('SELECT scope,key,n FROM progress_metric')}
    if values.get(('meta','version'))!=VERSION:raise RuntimeError('Incremental counters require an audited initialization')
    return (dict((t,values[('table',t)]) for t in TABLES),
            [dict(kind=s.split(':',1)[1],decision=k,count=n) for (s,k),n in sorted(values.items()) if s.startswith('decision:') and n],
            [dict(status=k,products=n) for (s,k),n in sorted(values.items()) if s=='collection' and n],
            [dict(identity_status=k,movies=n) for (s,k),n in sorted(values.items()) if s=='identity' and n])
