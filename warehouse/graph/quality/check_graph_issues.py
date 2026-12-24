"""Check accepted exceptions against the read-only 20261202 source, without publishing raw IDs."""
import json
import sqlite3
import sys
from collections import Counter
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from adapter import Adapter, GRAPH
from scripts.config import get_path

VOTES = """
MATCH (:Reviewer)-[r:REVIEWED]->(p:Product)
WHERE r.helpful_yes > r.helpful_total OR r.helpful_yes < 0 OR r.helpful_total < 0
RETURN r.review_id, r.helpful_yes, r.helpful_total, p.v8_class ORDER BY r.review_id
"""
SOURCE = """
SELECT review_id, helpful_yes, helpful_total, v8_class
FROM review JOIN product USING(asin)
WHERE helpful_yes > helpful_total OR helpful_yes < 0 OR helpful_total < 0
ORDER BY review_id
"""


def run(session, db):
    count = session.run("MATCH (e:Entity) RETURN count(e)").single(strict=True)[0]
    if count != 109402 or count != db.execute("SELECT count(*) FROM entity").fetchone()[0]:
        raise ValueError("Wrong source or graph scope")
    issues = {}
    for prop in ("year", "tconst"):
        missing = {r[0] for r in db.execute(f"SELECT entity_id FROM entity WHERE {prop} IS NULL")}
        actual = {r[0] for r in session.run(
            f"MATCH (e:Entity) WHERE e.{prop} IS NULL RETURN e.entity_id")}
        if missing != actual:
            raise ValueError(f"Mismatch for entity.{prop}: {len(missing ^ actual)} IDs")
        issues[prop] = dict(missing=len(actual), different_ids=0)
    votes = [tuple(r) for r in session.run(VOTES)]
    if votes != list(db.execute(SOURCE)):
        raise ValueError("Source and graph vote exceptions differ")
    issues["votes"] = dict(invalid_rows=len(votes), different_rows=0,
                          yes_above_total=sum(yes > total for _, yes, total, _ in votes),
                          by_product_class=dict(Counter(row[3] for row in votes)))
    return dict(dataset_version="20261202", entities=count, source_comparison="pass", issues=issues)


if __name__ == "__main__":
    graph = Adapter()
    graph.connect()
    try:
        uri = get_path("MOVIE_DATA_DB", required=True).as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as db:
            report = run(graph.session, db)
        text = json.dumps(report, indent=2) + "\n"
        (GRAPH / "quality/graph_issues.json").write_text(text, encoding="utf-8")
        print(text)
    finally:
        graph.close()
