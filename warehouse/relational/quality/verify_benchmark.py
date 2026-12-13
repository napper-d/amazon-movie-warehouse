"""Check both PostgreSQL runs against the full SQLite source, without changing golden files."""
import argparse
import json
import sqlite3
from contextlib import closing
from pathlib import Path

from bench.catalog import catalog_by_id, default_params
from bench.compare import result_hash
from scripts.config import get_path
from warehouse.relational.adapter import CORE_QUERIES, REPO_ROOT


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--results", type=Path, default=Path("bench/results/r2-aligned"))
    args = parser.parse_args()
    catalog = REPO_ROOT / "bench/catalog"
    entries = catalog_by_id(catalog / "queries.yaml")
    version = json.loads((REPO_ROOT / "data/manifest.json").read_bytes())["dataset_version"]
    source = get_path("MOVIE_DATA_DB", required=True)
    with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        for query in CORE_QUERIES:
            entry = entries[query]
            params = default_params(entry)
            statement = (catalog / entry["reference"]).read_text(encoding="utf-8")
            rows = [dict(row) for row in db.execute(statement, params)]
            digest = result_hash(rows, entry["output"])
            for mode in ("base", "optimized"):
                path = args.results / mode / version / "relational" / f"{query}.json"
                report = json.loads(path.read_bytes())
                if (report["params"] != params or report["query_id"] != query
                        or report["dataset_version"] != version or report["dataset_scope"] != "full"
                        or report["summary"]["status"] != "ok" or len(report["runs"]) != 5
                        or any(run["result_hash"] != digest or run["rows"] != len(rows)
                               for run in report["runs"])):
                    raise ValueError(f"{path} does not match SQLite reference")
            print(query, len(rows), digest, flush=True)


if __name__ == "__main__":
    main()
