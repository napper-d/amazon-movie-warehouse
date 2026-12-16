"""Read-only result queries for the final integration and frozen review databases."""

import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import zlib

TASK = Path(__file__).resolve().parents[1]
FIELDS = {
    "work_title": "title",
    "directors": "directors",
    "actors": "actors",
    "runtime_minutes": "runtime",
    "work_release_year": "year",
    "original_title": "original_title",
    "imdb_title_type": "imdb_title_type",
}


def connect(path):
    db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA query_only=ON")
    return db


def versions(db, args):
    return [dict(row) for row in db.execute("""
        SELECT m.movie_id, m.display_title, pm.asin, pm.relation_type,
               pm.member_no, pm.status, json_extract(p.payload,'$.raw_title') AS product_title,
               json_extract(p.payload,'$.evidence_id') AS evidence_id,
               json_extract(p.payload,'$.source_sha256') AS source_sha256
        FROM product_movie pm JOIN movie m USING(movie_id) JOIN product p USING(asin)
        WHERE pm.movie_id = ? ORDER BY pm.member_no, pm.asin
    """, (args.movie_id,))]


def director(db, args):
    if args.name:
        people = db.execute("""
            SELECT DISTINCT a.person_id FROM person_alias a
            JOIN credit c ON c.cid=a.credit_id
            WHERE a.raw_name=? COLLATE NOCASE AND json_extract(c.payload,'$.role')='director'
            ORDER BY a.person_id
        """, (args.name,)).fetchall()
        ids = [row["person_id"] for row in people]
    else:
        ids = [args.person_id]
    results = []
    for person_id in ids:
        works = {}
        for row in db.execute("""
            SELECT e.movie_id,m.display_title,c.cid,c.asin,c.payload AS credit,
                   p.payload AS product
            FROM relationship_evidence e JOIN movie m USING(movie_id)
            JOIN credit c ON c.cid=e.credit_id JOIN product p USING(asin)
            WHERE e.person_id=? AND e.role='director'
            ORDER BY e.movie_id,c.asin,c.cid
        """, (person_id,)):
            product = json.loads(row["product"])
            credit = json.loads(row["credit"])
            lineage = product["field_lineage"].get("directors", {})
            sources = [
                json.loads(item[0]) for item in db.execute("""
                    SELECT payload FROM source_assertion
                    WHERE asin=? AND field_name='directors'
                """, (row["asin"],))
            ]
            evidence = {
                "asin": row["asin"], "credit_id": row["cid"], "credit_name": credit["name"],
                "amazon_evidence_id": product["evidence_id"],
                "amazon_source_sha256": product["source_sha256"],
                "field_lineage": lineage,
                "imdb_assertions_for_product_directors": sources,
            }
            work = works.setdefault(row["movie_id"], {
                "movie_id": row["movie_id"], "title": row["display_title"], "sources": [],
            })
            work["sources"].append(evidence)
        results.append({"person_id": person_id, "works": list(works.values())})
    return results


def release(db, args):
    # The integration layer retains work year. Product release dates belong to a
    # different field, and the schema has no full work date or inference method.
    filters = {
        "missing": "json_extract(payload,'$.year') IS NULL",
        "imdb-year": "json_extract(payload,'$.field_lineage.work_release_year.selected_source')='imdb_rule_match'",
        "all": "1",
    }
    rows = db.execute(f"""
        SELECT asin,payload FROM product
        WHERE {filters[args.status]} AND (? IS NULL OR asin=?)
        ORDER BY seq LIMIT ?
    """, (args.asin, args.asin, args.limit))
    result = []
    for row in rows:
        p = json.loads(row["payload"])
        lineage = p["field_lineage"].get("work_release_year", {})
        year = p.get("year")
        result.append({
            "asin": row["asin"], "title": p["raw_title"], "work_release_date": None,
            "work_release_year": year, "precision": "year" if year is not None else None,
            "status": "missing_work_year" if year is None else lineage.get("selected_source"),
            "inferred_release_bound": None, "year_lineage": lineage,
            "page_status": p["page_status"], "enrichment_status": p["enrichment_status"],
        })
    return {"scope": "work dates in integration; IMDb startYear is a sourced year, no inferred bounds are stored",
            "products": result}


def conflicts(db, args):
    row = db.execute("SELECT payload FROM product WHERE asin=?", (args.asin,)).fetchone()
    if row is None:
        raise ValueError(f"Unknown ASIN: {args.asin}")
    p = json.loads(row["payload"])
    value = p.get(FIELDS[args.field])
    lineage = p["field_lineage"].get(args.field, {})
    selected = set(lineage.get("selected_assertion_ids", []))
    alternatives = set(lineage.get("imdb_alternative_assertions", []))
    source = lineage.get("selected_source")
    reasons = {
        "amazon_existing": "原商品已有该字段，保留原值。IMDb 断言作为备选证据。",
        "imdb_rule_match": "原字段缺失，由通过规则匹配的 IMDb 记录补充。",
        "missing": "现有证据不足以填充该字段。",
    }
    candidates = []
    for row in db.execute("""
        SELECT assertion_id,payload FROM source_assertion WHERE asin=? AND field_name=?
        ORDER BY assertion_id
    """, (args.asin, args.field)):
        evidence = json.loads(row["payload"])
        key = row["assertion_id"]
        candidates.append({
            "disposition": "selected" if key in selected else "alternative" if key in alternatives else "stored",
            "assertion": evidence,
        })
    selected_values = value if isinstance(value, list) else [value]
    alternative_values = [c["assertion"].get("normalized_value") for c in candidates
                          if c["disposition"] == "alternative"]
    return {
        "asin": args.asin, "title": p["raw_title"], "field": args.field, "selected_value": value,
        "selection_reason": reasons.get(source, "未记录采用来源。"),
        "field_lineage": lineage, "amazon_evidence_id": p["evidence_id"],
        "amazon_source_sha256": p["source_sha256"],
        "alternative_values_differ": bool(alternative_values) and (
            any(v not in selected_values for v in alternative_values)
            or any(v not in alternative_values for v in selected_values)
        ),
        "match_warnings": p.get("enrichment_warnings", []), "imdb_candidates": candidates,
    }


def score(raw):
    try:
        value = float(json.loads(zlib.decompress(raw))["review_score"])
    except (ValueError, TypeError):
        return None
    return value if 1 <= value <= 5 else None


def reviews(db, args, integration_db):
    run = db.execute("SELECT complete FROM run WHERE id=1").fetchone()
    if run is None or not run["complete"]:
        raise ValueError("Review mapping must be complete")
    # Product/work attribution lives in the entity-merge database, not in the
    # review database. Attach it read-only for the scope lookup.
    db.execute("ATTACH DATABASE ? AS entity",
               (integration_db.resolve().as_uri() + "?mode=ro",))
    if args.asin:
        where, value = "r.asin=?", args.asin
        scope_sql = "SELECT count(*) FROM entity.product_movie WHERE asin=?"
    else:
        where, value = ("r.asin IN (SELECT asin FROM entity.product_movie WHERE movie_id=?)",
                        args.movie_id)
        scope_sql = "SELECT count(*) FROM entity.product_movie WHERE movie_id=?"
    scope_count = db.execute(scope_sql, (value,)).fetchone()[0]
    db.create_function("review_score", 1, score, deterministic=True)
    result = db.execute(f"""
        WITH scoped AS MATERIALIZED (
            SELECT source_row_num FROM review r WHERE {where}
        ), logical AS MATERIALIZED (
            SELECT m.representative_row,count(*) AS raw_members
            FROM scoped s JOIN review_mapping m USING(source_row_num)
            GROUP BY m.representative_row
        ), scored AS MATERIALIZED (
            SELECT l.raw_members, review_score(r.raw_z) AS rating
            FROM logical l JOIN review r ON r.source_row_num=l.representative_row
        )
        SELECT coalesce(sum(raw_members),0) AS raw_reviews,
               count(*) AS logical_reviews,count(rating) AS valid_rating_count,
               round(avg(rating),4) AS average_rating
        FROM scored
    """, (value,)).fetchone()
    return {
        "scope": "product" if args.asin else "work",
        "id": value,
        "mapping_version": "review ETL text identity + entity-merge product/movie attribution",
        "products_in_frozen_scope": scope_count,
        **dict(result),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--integration-db", type=Path,
                        default=TASK / "output/entity_merge_incremental_20261105/integration.sqlite")
    parser.add_argument("--review-db", type=Path, default=TASK / "output/review_clean_v2_full/reviews.sqlite")
    queries = parser.add_subparsers(dest="query", required=True)
    q = queries.add_parser("versions", help="商品版本")
    q.add_argument("movie_id")
    q = queries.add_parser("director", help="导演作品及来源")
    identity = q.add_mutually_exclusive_group(required=True)
    identity.add_argument("--name")
    identity.add_argument("--person-id")
    q = queries.add_parser("release", help="缺失日期与来源年份")
    q.add_argument("--asin")
    q.add_argument("--status", choices=["all", "missing", "imdb-year"], default="all")
    q.add_argument("--limit", type=int, choices=range(1, 101), default=10, metavar="1..100")
    q = queries.add_parser("conflicts", help="字段候选和选择理由")
    q.add_argument("asin")
    q.add_argument("field", choices=FIELDS)
    q = queries.add_parser("reviews", help="商品或作品的评论数和平均评分")
    scope = q.add_mutually_exclusive_group(required=True)
    scope.add_argument("--asin")
    scope.add_argument("--movie-id")
    args = parser.parse_args()
    functions = {"versions": versions, "director": director, "release": release,
                 "conflicts": conflicts, "reviews": reviews}
    path = args.review_db if args.query == "reviews" else args.integration_db
    with closing(connect(path)) as db:
        result = (reviews(db, args, args.integration_db) if args.query == "reviews"
                  else functions[args.query](db, args))
    print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
