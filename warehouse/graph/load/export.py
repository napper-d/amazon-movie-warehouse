"""Read-only SQLite -> UTF-8 CSV for neo4j-admin database import full."""
import argparse
import csv
import json
import sqlite3
import sys
from pathlib import Path

GRAPH = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(GRAPH.parents[1]))
from scripts.config import get_path, REPO_ROOT


def export(db, out):
    counts = {}

    def write(name, headers, sql):
        cursor = db.execute(sql)
        assert len(cursor.description) == len(headers), name
        with (out / (name + ".csv")).open("w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(headers)
            n = 0
            for n, row in enumerate(cursor, 1):
                w.writerow(row)
        counts[name] = n
        print(name, n, flush=True)

    def props(table, skip=()):
        types = {"INTEGER": ":long", "REAL": ":double", "TEXT": ""}
        return [key + types[kind] for _, key, kind, *_ in db.execute(f"PRAGMA table_info({table})")
                if key not in skip]

    for table, label in [("product", "Product"), ("entity", "Entity"),
                         ("genre_dim", "Genre"), ("person", "Person")]:
        headers = props(table)
        headers[0] += f":ID({label})"
        # SQLite lower() only folds ASCII. Preserve the reference substring semantics.
        extra = ", lower(display_title)" if table == "entity" else ""
        write(label, headers + (["title_key"] if extra else []), f"SELECT *{extra} FROM {table}")

    write("Alias", [":ID(Alias)"] + props("person_alias"), "SELECT rowid,* FROM person_alias")
    write("HAS_ALIAS", [":START_ID(Person)", ":END_ID(Alias)"], "SELECT person_id,rowid FROM person_alias")
    write("BELONGS_TO", [":START_ID(Product)", ":END_ID(Entity)"], "SELECT * FROM entity_product")
    for table, label, edge in [("entity_genre", "Entity", "HAS_GENRE"),
                               ("product_genre", "Product", "PRODUCT_GENRE")]:
        write(edge, [f":START_ID({label})", ":END_ID(Genre)", "source"], f"SELECT * FROM {table}")
    write("credits", [":END_ID(Entity)", ":START_ID(Person)", ":TYPE"] + props("entity_person")[2:],
          """SELECT entity_id, person_id, CASE role WHEN 'actor' THEN 'ACTED_IN'
             WHEN 'director' THEN 'DIRECTED' END, role,sources,confidence,link_method,
             page_link_method,via_asin,ordering,character FROM entity_person""")
    write("Reviewer", ["reviewer_id:ID(Reviewer)"], "SELECT DISTINCT reviewer_id FROM review")
    review = props("review")
    review[1:3] = [":END_ID(Product)", ":START_ID(Reviewer)"]
    write("REVIEWED", review, "SELECT * FROM review")

    # Source PK guarantees one row per (entity, person, role). Keep repeated pairs only.
    for role, op, edge in [("director", "<>", "WORKED_WITH"), ("actor", "<", "CO_ACTED_WITH")]:
        write(edge, [":START_ID(Person)", ":END_ID(Person)", "total:long", "supported:long"],
              f"""SELECT a.person_id,b.person_id,count(*),
                  sum(a.sources IN ('imdb','imdb,page') AND b.sources IN ('imdb','imdb,page'))
                  FROM entity_person a JOIN entity_person b ON a.entity_id=b.entity_id
                  WHERE a.role='{role}' AND b.role='actor' AND a.person_id {op} b.person_id
                  GROUP BY a.person_id,b.person_id HAVING count(*)>=2""")
    (out / "export.json").write_text(json.dumps(counts, indent=2), encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--sample", action="store_true")
    sample = parser.parse_args().sample
    src = get_path("SAMPLE_DB", REPO_ROOT / "data/sample.sqlite") if sample else get_path("MOVIE_DATA_DB", required=True)
    out = GRAPH / "output" / ("sample" if sample else "full")
    out.mkdir(parents=True, exist_ok=True)
    (out / "export.json").unlink(missing_ok=True)
    with sqlite3.connect(src.as_uri() + "?mode=ro", uri=True) as db:
        export(db, out)
