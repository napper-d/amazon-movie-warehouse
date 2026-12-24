"""Exercise every full-snapshot alias key through B05. Never export bulk titles."""
import argparse
import hashlib
import json
import sqlite3
import sys
from collections import defaultdict
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from adapter import Adapter
from load.title_aliases import OUT, SHA256, check, read_lookup, size
from scripts.config import get_path
from warehouse.graph.title_search import HAN

BASE_SHA = "9deb675a6f3d0bb60caf8b21e43f49e30ef87fae182e671b0ff38613e8f30414"
SQL = """
SELECT e.entity_id, e.display_title, e.year, e.size AS version_count,
       (SELECT count(*) FROM entity_product ep WHERE ep.entity_id=e.entity_id) AS product_count,
       (SELECT count(*) FROM entity_product ep JOIN review r ON ep.asin=r.asin
         WHERE ep.entity_id=e.entity_id) AS review_count
FROM entity e WHERE e.entity_id=?
"""


def reference(dbpath, keys):
    h = hashlib.sha256()
    with dbpath.open("rb") as f:
        for block in iter(lambda: f.read(1048576), b""):
            h.update(block)
    check(h.hexdigest() == BASE_SHA, "Wrong SQLite snapshot")
    with closing(sqlite3.connect(dbpath.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        # All alias keys contain Han characters. In this snapshot no original title
        # contains Han, so no extra matches can arise from the literal title branch.
        check(all(HAN.search(k) for k in keys), "Non-Han key needs a substring reference")
        check(not any(HAN.search(r[0] or "") for r in db.execute("SELECT display_title FROM entity")),
              "Original titles changed")
        ids = set().union(*keys.values())
        return {eid: dict(db.execute(SQL, (eid,)).fetchone()) for eid in ids}


def main(args):
    _, lookup = read_lookup(args.lookup)
    keys = defaultdict(set)
    for word, eid in lookup:
        keys[word].add(eid)
    by_id = reference(get_path("MOVIE_DATA_DB", required=True), keys)
    found = set()
    total = 0
    adapter = Adapter()
    adapter.connect()
    try:
        check(size(adapter.session)["entities"] == 109402, "Select the full graph")
        for i, (word, ids) in enumerate(keys.items(), 1):
            rows = adapter.execute("B05", {"keyword": word, "limit": 100})
            ref = sorted((by_id[eid] for eid in ids),
                         key=lambda r: (-r["review_count"], -r["product_count"], r["entity_id"]))
            check(rows == ref, f"B05 mismatch at key {i}: {word}")
            total += len(rows)
            found.update(r["entity_id"] for r in rows)
            if i % 2000 == 0:
                print(i, "keys passed", flush=True)
    finally:
        adapter.close()
    check((len(keys), total, len(found)) == (14057, 14299, 9169), "Unexpected totals")
    summary = dict(status="pass", lookup_sha256=SHA256, base_sha256=BASE_SHA,
                   engine=adapter.engine_version, query="B05", limit=100, tested_keys=len(keys),
                   ambiguous_keys=sum(len(ids)>1 for ids in keys.values()), rows=total,
                   distinct_entities=len(found), incorrect_or_unordered=0)
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "sweep.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print(summary)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lookup", type=Path, required=True)
    parser.add_argument("--out", type=Path, default=OUT)
    main(parser.parse_args())
