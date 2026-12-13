"""Independent expectations for S01 routing, plus relational G03 cross-checks."""
import argparse
import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from adapter import Adapter, CATALOG, REPO_ROOT, prepare
from bench.compare import result_hash
from scripts.config import get_path

DEFAULT = "EB000L212HC"
EMPTY = "E0001489305"
RATED = "E0570088933"
S01_CASES = [
    ({}, DEFAULT, 497, 4.141),
    ({"tconst":"tt9425846"}, RATED, 3, 5.0),
    ({"entity_id":None,"tconst":"tt9425846"}, RATED, 3, 5.0),
    ({"entity_id":DEFAULT,"tconst":"tt9425846"}, RATED, 3, 5.0),
    ({"entity_id":EMPTY,"tconst":"tt9425846"}, RATED, 3, 5.0),
    ({"entity_id":EMPTY}, EMPTY, 0, None),
    ({"tconst":"tt6182916"}, EMPTY, 0, None),
    ({"entity_id":None,"tconst":"tt6182916"}, EMPTY, 0, None),
    ({"entity_id":"E_NOT_FOUND"}, None, None, None),
    ({"tconst":"tt_NOT_FOUND"}, None, None, None),
    ({"entity_id":None,"tconst":None}, None, None, None),
    ({"entity_id":RATED,"tconst":"  "}, RATED, 3, 5.0),
]
TRIPLES = [{}, {"genre_id":"G_ACTION_ADVENTURE","strict":False,"top_n":7},
           {"genre_id":"G_UNKNOWN","top_n":1}]


def verify(graph, db, sample):
    records = []
    one = (REPO_ROOT/"bench/catalog/reference/S01.sql").read_text(encoding="utf-8")
    three = (HERE/"G03.sql").read_text(encoding="utf-8")
    cases = S01_CASES.copy()
    if not sample:
        cases += [({"entity_id":"E0307554066"},"E0307554066",0,None),
                  ({"tconst":"tt0036474"},"E0307554066",0,None)]
    for params, expected, count, mean in cases:
        rows = graph.execute("S01", params)
        # Bind the independently chosen target ID directly, never reuse the resolver under test.
        sql = [dict(r) for r in db.execute(one, {"entity_id":expected,"tconst":None})]
        values = [(r["entity_id"],r["review_count"],r["avg_rating"]) for r in rows]
        wanted = [(expected,count,mean)] if expected else []
        if values!=wanted or rows!=sql:
            raise ValueError(("S01",params,wanted,values))
        records.append(dict(query="S01",params=params,entity_id=expected,rows=len(rows),
                            review_count=count,avg_rating=mean,ordered=True))
    for params in TRIPLES:
        print("G03",params,flush=True)
        rows = graph.execute("G03",params)
        sql = [dict(r) for r in db.execute(three,prepare("G03",params)[1])]
        if rows!=sql or (len(rows)!=0 if params.get("genre_id")=="G_UNKNOWN" else not rows):
            raise ValueError(("G03",params,rows[:1],sql[:1]))
        cols = CATALOG["G03"]["output"]
        records.append(dict(query="G03",params=params,rows=len(rows),ordered=True,
                            graph_hash=result_hash(rows,cols),sql_hash=result_hash(sql,cols)))
        if rows:
            print(rows[0],flush=True)
    scope = "sample" if sample else "full"
    (HERE/(scope+"_regression.json")).write_text(json.dumps(records,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    print("PASS",scope,len(records))


if __name__=="__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--sample",action="store_true")
    sample=parser.parse_args().sample
    path = get_path("SAMPLE_DB", REPO_ROOT/"data/sample.sqlite") if sample else get_path("MOVIE_DATA_DB",required=True)
    graph=Adapter()
    graph.connect()
    try:
        with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True)) as db:
            db.row_factory=sqlite3.Row
            size = graph.session.run("MATCH (e:Entity) RETURN count(*)").single()[0]
            if size!=(5000 if sample else 109402) or size!=db.execute("SELECT count(*) FROM entity").fetchone()[0]:
                raise ValueError("Snapshot mismatch")
            verify(graph,db,sample)
    finally:
        graph.close()
