"""Query the updated person projection together with immutable baseline tables."""
import argparse
import json
from pathlib import Path
import sqlite3


def connect(database):
    path=Path(database).resolve();c=sqlite3.connect(path.as_uri()+'?mode=ro',uri=True)
    sig=json.loads(c.execute('SELECT signature FROM update_run WHERE id=1').fetchone()[0])
    if not c.execute('SELECT complete FROM update_run').fetchone()[0]:c.close();raise ValueError('Person update is not complete')
    c.execute('ATTACH DATABASE ? AS baseline',(Path(sig['source']).as_uri()+'?mode=ro',))
    owned={r[0] for r in c.execute("SELECT name FROM main.sqlite_master WHERE type IN ('table','view')")}
    for name, in c.execute("SELECT name FROM baseline.sqlite_master WHERE type IN ('table','view') AND name NOT LIKE 'sqlite_%'").fetchall():
        if name in owned or name in {'decision','effective_decision','progress_metric'}:continue
        safe='"'+name.replace('"','""')+'"';c.execute(f'CREATE TEMP VIEW {safe} AS SELECT * FROM baseline.{safe}')
    c.execute('''CREATE TEMP VIEW decision AS SELECT d.kind,d.left_id,d.right_id,d.decision,d.reason,d.features,d.batch_no,
        coalesce(r.effective_decision,d.cluster_decision) AS cluster_decision,
        coalesce(r.reason,d.cluster_reason) AS cluster_reason
        FROM baseline.decision d LEFT JOIN main.decision_revision r ON r.source_rowid=d.rowid AND d.kind='person' ''')
    c.execute('''CREATE TEMP VIEW effective_decision AS SELECT kind,left_id,right_id,coalesce(cluster_decision,decision) decision,
        coalesce(cluster_reason,reason) reason,features,batch_no FROM decision''')
    if c.execute("SELECT 1 FROM baseline.sqlite_master WHERE name='progress_metric'").fetchone():
        c.execute('''CREATE TEMP VIEW progress_metric AS SELECT scope,key,
            CASE WHEN scope='table' AND key='person' THEN (SELECT count(*) FROM main.person)
                 WHEN scope='table' AND key='movie_person' THEN (SELECT count(*) FROM main.movie_person)
                 WHEN scope='decision:person' AND key='review' THEN n-(SELECT applied FROM update_run)
                 WHEN scope='decision:person' AND key='suggest_merge' THEN n+(SELECT applied FROM update_run)
                 ELSE n END n FROM baseline.progress_metric''')
    return c


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--database',type=Path,required=True);p.add_argument('--sql',default='SELECT count(*) AS updated_person_count FROM person');a=p.parse_args()
    with connect(a.database) as c:
        q=c.execute(a.sql);names=[x[0] for x in q.description]
        for row in q:print(json.dumps(dict(zip(names,row)),ensure_ascii=False))
