"""Import only the pinned extended/full B05 lookup into an already loaded graph."""
import argparse
import csv
import hashlib
import io
import json
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from adapter import Adapter, GRAPH
from warehouse.graph.title_search import resolve_title

SHA256 = "41acd7fa680aa815c2803bb4b0c4a2735945343169996b59b291be5f7e4a3f96"
OUT = GRAPH / "output" / "title_search"
FIELDS = ["normalized_title", "entity_id", "alias_title", "tconst", "source"]
LOAD = "LOAD CSV WITH HEADERS FROM 'file:///title_lookup.csv' AS row\n"
READ_BACK = """
MATCH (a:TitleAlias)-[r:ALIAS_OF]->(e:Entity)
RETURN a.normalized_title AS normalized_title, e.entity_id AS entity_id,
       r.alias_title AS alias_title, e.tconst AS tconst, r.source AS source,
       r.tconst AS linked_tconst
ORDER BY normalized_title, entity_id
"""
MERGE = LOAD + """
MATCH (e:Entity {entity_id: row.entity_id, tconst: row.tconst})
MERGE (a:TitleAlias {normalized_title: row.normalized_title})
MERGE (a)-[r:ALIAS_OF]->(e)
SET r.alias_title=row.alias_title, r.tconst=row.tconst, r.source=row.source
"""


def check(condition, message):
    if not condition:
        raise ValueError(message)


def read_lookup(path):
    raw = path.read_bytes()
    check(hashlib.sha256(raw).hexdigest() == SHA256, "Expected extended/full title_lookup.csv (9169)")
    rows = csv.DictReader(io.StringIO(raw.decode("utf-8"), newline=""))
    check(rows.fieldnames == FIELDS, "Unexpected lookup columns")
    result = {}
    for row in rows:
        key = row["normalized_title"], row["entity_id"]
        check(all(key) and key not in result, "Invalid or duplicate key")
        check(resolve_title(row["alias_title"])["alias_key"] == key[0], "Resolver mismatch")
        result[key] = row
    check(len(result) == 14299, "Invalid row count")
    return raw, result


def size(tx):
    # Include all nodes/edges to detect unexpected or incorrectly directed links.
    return tx.run("""
    RETURN COUNT { (:Entity) } AS entities, COUNT { (:Alias) } AS person_aliases,
           COUNT { (:TitleAlias) } AS title_aliases, COUNT { ()-[:ALIAS_OF]->() } AS links
    """).single(strict=True).data()


def inspect(tx, expected):
    counts = size(tx)
    seen = set()
    entities = set()
    freq = Counter()
    for record in tx.run(READ_BACK):
        row = record.data()
        key = row["normalized_title"], row["entity_id"]
        check(key not in seen, "Duplicate ALIAS_OF")
        check(row.pop("linked_tconst") == row["tconst"] and expected.get(key) == row,
              "Alias metadata, tconst or endpoint mismatch")
        seen.add(key)
        entities.add(key[1])
        freq[key[0]] += 1
    check(seen == expected.keys() and counts["links"] == len(seen), "Missing or misdirected ALIAS_OF")
    check(counts["title_aliases"] == len(freq), "Orphan or duplicate TitleAlias")
    check((len(freq), len(entities), sum(n > 1 for n in freq.values())) == (14057, 9169, 224),
          "Coverage mismatch")
    return dict(**counts, covered_entities=len(entities), ambiguous_keys=224,
                duplicate_pairs=0, orphan_aliases=0, invalid_endpoints=0, mismatched_rows=0)


def stage(raw, directory):
    # Never replace a file in a running service's import directory.
    path = directory / "title_lookup.csv"
    if path.exists():
        check(path.read_bytes() == raw, f"Different file already present at {path}")
    else:
        with path.open("xb") as f:
            f.write(raw)


def load(session, raw, expected, directory):
    before = size(session)
    check(before["entities"] == 109402, "Select the 20261202 full graph before importing")
    if before["title_aliases"] or before["links"]:
        # A different snapshot must be isolated, not merged with this one.
        inspect(session, expected)
    if directory is not None:
        stage(raw, directory)
    # Validate the server-side file too, even when the client has the right CSV.
    preflight = session.run(LOAD + """
        OPTIONAL MATCH (e:Entity {entity_id:row.entity_id, tconst:row.tconst})
        RETURN count(*) AS rows, count(e) AS matched
    """).single(strict=True)
    check(preflight["rows"] == preflight["matched"] == len(expected), "Missing entity or wrong tconst")
    ddl = (GRAPH / "ddl/schema.cypher").read_text(encoding="utf-8")
    constraint = next(line for line in ddl.splitlines() if line.startswith("CREATE CONSTRAINT title_alias_key "))
    session.run(constraint.rstrip(";")).consume()
    session.run("CALL db.awaitIndex('title_alias_key', 120)").consume()
    # Roll back the entire load if the actual graph differs in even one field.
    with session.begin_transaction(timeout=180) as tx:
        counters = tx.run(MERGE).consume().counters
        after = inspect(tx, expected)
        check(before["person_aliases"] == after["person_aliases"], "Person aliases changed")
        tx.commit()
    return dict(before=before, after=after, created_nodes=counters.nodes_created,
                created_edges=counters.relationships_created, matched_rows=preflight["matched"])


def export_pairs(session, dest):
    with dest.open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(FIELDS[:2])
        for r in session.run(READ_BACK):
            writer.writerow((r["normalized_title"], r["entity_id"]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lookup", type=Path, required=True)
    parser.add_argument("--import-dir", type=Path, help="Local Neo4j import folder, or pre-stage the CSV")
    parser.add_argument("--check-only", action="store_true")
    parser.add_argument("--out", type=Path, default=OUT)
    args = parser.parse_args()
    raw, expected = read_lookup(args.lookup)
    args.out.mkdir(parents=True, exist_ok=True)
    adapter = Adapter()
    adapter.connect()
    try:
        session = adapter.session
        report = dict(lookup_sha256=SHA256, engine=adapter.engine_version)
        check(size(session)["entities"] == 109402, "Wrong entity count")
        if not args.check_only:
            report.update(load(session, raw, expected, args.import_dir))
        report["read_back"] = inspect(session, expected)
        export_pairs(session, args.out / "pairs.csv")
        content = json.dumps(report, indent=2) + "\n"
        name = "verify.json" if args.check_only else "reload.json" if report["before"]["links"] else "load.json"
        (args.out / name).write_text(content, encoding="utf-8")
        print(content)
    finally:
        adapter.close()


if __name__ == "__main__":
    main()
