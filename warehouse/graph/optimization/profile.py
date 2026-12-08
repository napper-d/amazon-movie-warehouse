"""Paired warm trials. PROFILE is collected separately from driver timings."""
import hashlib
import json
import statistics
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from adapter import Adapter, QUERIES, REPO_ROOT, prepare
from bench.compare import result_hash


def compact(p):
    return dict(operator=p["operatorType"], details=p["args"].get("Details",""),
                rows=p.get("rows"), db_hits=p.get("dbHits"), children=[compact(x) for x in p.get("children",[])])


def hits(plan):
    return (plan["db_hits"] or 0) + sum(map(hits,plan["children"]))


def measure(session, before, after, params):
    records = {}
    expected = None
    for name, statement in [("before",before),("after",after)]:
        times = []
        for i in range(6):
            start = time.perf_counter()
            rows = session.run(statement,params).data()
            ms = (time.perf_counter()-start)*1000
            if i:
                times.append(round(ms,3))
            if not rows or (expected is not None and rows!=expected):
                raise ValueError("Empty or unequal results")
            expected = rows
        result = session.run("PROFILE "+statement,params)
        assert result.data()==expected
        plan = compact(result.consume().profile)
        records[name] = dict(cypher=statement, times_ms=times, median_ms=statistics.median(times),
                             min_ms=min(times), max_ms=max(times), db_hits=hits(plan), plan=plan)
    return dict(params=params, rows=len(expected), result_hash=result_hash(expected,list(expected[0])),
                speedup=round(records["before"]["median_ms"]/records["after"]["median_ms"],2), **records)


def main(a):
    if a.session.run("MATCH (e:Entity) RETURN count(*)").single()[0]!=109402:
        raise ValueError("Select full snapshot")
    manifest = REPO_ROOT/"data/manifest.json"
    report = dict(version="20261202", manifest_sha256=hashlib.sha256(manifest.read_bytes()).hexdigest(),
                  engine=a.engine_version, cache="warm", concurrency=1, warmup=1, runs=5, trials={})
    year, params = prepare("B01",dict(year_from=2001,year_to=2001))
    exact = "WHERE toLower(p.title)=$title RETURN p.asin AS asin ORDER BY asin"
    trials = [
        ("year",year.replace("(e:Entity)", "(e:Entity) USING SCAN e:Entity"),year,params),
        ("fulltext","MATCH (p:Product) "+exact,
         "CALL db.index.fulltext.queryNodes('product_title',$phrase) YIELD node AS p WITH p "+exact,
         {"title":"the prestige","phrase":'"the prestige"'}),
    ]
    for q in ["B10","B09"]:
        after, params = prepare(q,{})
        trials.append((q, QUERIES[q+"_live"],after,params))
    for label,before,after,params in trials:
        r = measure(a.session,before,after,params)
        report["trials"][label]=r
        print(label, r["rows"], r["speedup"], [(r[k]["median_ms"],r[k]["db_hits"]) for k in ("before","after")],flush=True)
        (HERE/"profile.json").write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")


if __name__=="__main__":
    a = Adapter()
    a.connect()
    try:
        main(a)
    finally:
        a.close()
