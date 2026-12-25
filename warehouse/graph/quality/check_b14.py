"""Run in a worktree with the three-engine B14 contract (PR #13)."""
import argparse
import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from adapter import Adapter, CATALOG, GRAPH, REPO_ROOT
from scripts.config import get_path

# The reference catalog knows English substrings only. For exact Chinese aliases
# bind independently verified project IDs instead of reusing the graph resolver.
CASES = [
    ("Harry Potter", "Harry Potter"), ("哈利波特", "Harry Potter"),
    ("哈利·波特", "Harry Potter"), ("Rocky", "Rocky"),
    ("哈利·波特与魔法石", ["EB00003CXI0"]), ("罗马假日", ["EB00003CXCD"]),
    ("致命魔术", ["EB000L212HC"]),
    ("兄弟", ["EB00006LPEK", "EB001FB55L2", "EB000ADWDF2"]),
    ("不存在的电影_QX19ZZ", []),
]


def parsed(rows):
    result = []
    for r in rows:
        data = dict(r)
        products = data["products"] = json.loads(data["products"])
        if len(products) != data["product_count"] or any("page_status" not in p for p in products.values()):
            raise ValueError("Incorrect product detail")
        if sum(p["review_count"] for p in products.values()) != data["review_count"]:
            raise ValueError("Review count mismatch")
        result.append(data)
    return result


def check(a, db):
    if "graph" not in CATALOG["B14"]["stores"]:
        raise SystemExit("This catalog has no graph B14. Run this check on the integrated workbench.")
    if a.session.run("MATCH (e:Entity) RETURN count(e)").single()[0] != 109402:
        raise ValueError("Expected full graph")
    sql = (REPO_ROOT / "bench/catalog/reference/B14.sql").read_text(encoding="utf-8")
    by_id = sql.replace("instr(lower(display_title), lower(:keyword)) > 0",
                        "entity_id IN (SELECT value FROM json_each(:keyword))")
    if by_id == sql:
        raise ValueError("Update the ID filter for this reference version")
    result = []
    for keyword, key in CASES:
        ids = isinstance(key, list)
        expected = parsed(db.execute(by_id if ids else sql, dict(keyword=json.dumps(key) if ids else key)))
        actual = parsed(a.execute("B14", dict(keyword=keyword)))
        if actual != expected or (ids and len(actual) != len(key)):
            raise ValueError(f"Unexpected B14 rows for {keyword}")
        result.append(dict(keyword=keyword, entities=len(actual), passed=True,
                           products=sum(r["product_count"] for r in actual),
                           reviews=sum(r["review_count"] for r in actual)))
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=GRAPH / "output/title_search/b14.json")
    args = parser.parse_args()
    graph = Adapter()
    graph.connect()
    try:
        uri = get_path("MOVIE_DATA_DB", required=True).as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as source:
            source.row_factory = sqlite3.Row
            results = check(graph, source)
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(results, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        print("B14 PASS", len(results))
    finally:
        graph.close()
