"""Independent result and ordering check; never included in engine timings."""
import argparse
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from adapter import Adapter, REPO_ROOT, CATALOG
from verify import ALL
from bench.compare import compare_rows, result_hash
from bench.reference_adapter import SQLiteReferenceAdapter, DEFAULT_CATALOG, DEFAULT_DB
from scripts.config import get_path

CASES = [
    ("B01", {"year_from": 2030, "year_to": 2031}),
    ("B02", {"year_from": 2008, "year_to": 2008}),
    ("B05", {"keyword": "hArRy", "limit": 3}),
    ("B06", {"person_name": "alfred hitchcock", "strict": False}),
    ("B07", {"person_id": "nm0000288", "strict": False}),
    ("B08", {"strict": False, "genre_id": "G_DRAMA"}),
    ("B09", {"genre_id": "G_DRAMA", "strict": False}),
    ("B09", {"min_collaborations": 1}),
    ("B09", {"strict": False}),
    ("B10", {"min_collaborations": 1, "strict": False}),
    ("B10", {"strict": False}),
    ("B11", {"min_reviews": 10, "min_rating": 4.5}),
    ("S01", {"entity_id": None, "tconst": "tt0482571"}),
    ("S02", {"genre_id": "G_ACTION_ADVENTURE", "strict": False}),
    ("S02", {"genre_id": "G_ACTION", "strict": False}),
    ("S03", {"genre_id": "G_DRAMA", "year_from": 1990, "year_to": 2010}),
]


def main(sample):
    graph = Adapter()
    graph.connect()
    path = get_path("SAMPLE_DB", DEFAULT_DB) if sample else get_path("MOVIE_DATA_DB",required=True)
    ref = SQLiteReferenceAdapter(path, DEFAULT_CATALOG)
    ref.connect()
    report = []
    try:
        size = graph.session.run("MATCH (e:Entity) RETURN count(*)").single()[0]
        if size != ref.connection.execute("SELECT count(*) FROM entity").fetchone()[0]:
            raise ValueError("Wrong Bolt endpoint")
        for q,params in CASES if sample else [(q,{}) for q in ALL]:
            print(q,params,flush=True)
            rows = graph.execute(q,params)
            sql = ref.execute(q,params)
            cols = CATALOG[q]["output"]
            diff = compare_rows(rows,sql,cols)
            report.append(dict(query=q, params=params, rows=len(rows), equal=diff["equal"],
                               ordered=rows==sql, graph_hash=result_hash(rows,cols), sql_hash=result_hash(sql,cols)))
            if rows!=sql:
                print(diff, next(((x,y) for x,y in zip(rows,sql) if x!=y),None))
    finally:
        graph.close()
        ref.close()
    file = "sample_cases.json" if sample else "full_reference.json"
    (HERE/file).write_text(json.dumps(report,indent=2,ensure_ascii=False)+"\n", encoding="utf-8")
    if not all(r["ordered"] for r in report):
        raise SystemExit("Mismatch")
    print("PASS",len(report))


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--sample", action="store_true")
    main(p.parse_args().sample)
