"""Compare actual identifiers, not only counts. Never store raw IDs or review content."""
from collections import Counter
import sqlite3
from contextlib import closing

from scripts.config import get_path


def inspect_coverage(session):
    uri = get_path("MOVIE_DATA_DB", required=True).as_uri()+"?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        source_isolated = dict(db.execute("""
          SELECT asin, v8_class FROM product p
          WHERE NOT EXISTS (SELECT 1 FROM entity_product WHERE asin=p.asin)
          AND NOT EXISTS (SELECT 1 FROM review WHERE asin=p.asin)
          AND NOT EXISTS (SELECT 1 FROM product_genre WHERE asin=p.asin)"""))
        source_missing = {r[0] for r in db.execute("SELECT asin FROM product WHERE title='' OR title IS NULL")}
        source_unrated = {r[0] for r in db.execute("""
          SELECT entity_id FROM entity e WHERE NOT EXISTS
          (SELECT 1 FROM entity_product ep JOIN review r USING(asin) WHERE ep.entity_id=e.entity_id)""")}
        # Include the type and both endpoints. Two rows for the same pair must never collapse silently.
        expected = {}
        for role, op, rel in [("actor","<","CO_ACTED_WITH"),("director","<>","WORKED_WITH")]:
            sql = f"""SELECT a.person_id,b.person_id,count(*),
                sum(a.sources IN ('imdb','imdb,page') AND b.sources IN ('imdb','imdb,page'))
                FROM entity_person a JOIN entity_person b USING(entity_id)
                WHERE a.role=? AND b.role='actor' AND a.person_id {op} b.person_id
                GROUP BY a.person_id,b.person_id HAVING count(*)>=2"""
            for x,y,n,k in db.execute(sql,(role,)):
                expected[rel,x,y] = n,k

    isolated = dict(tuple(r) for r in session.run(
        "MATCH (p:Product) WHERE NOT (p)--() RETURN p.asin, p.v8_class"))
    missing = {r[0] for r in session.run(
        "MATCH (p:Product) WHERE p.title IS NULL RETURN p.asin")}
    unrated = {r[0] for r in session.run(
        "MATCH (e:Entity) WHERE NOT EXISTS { (e)<-[:BELONGS_TO]-()<-[:REVIEWED]-() } RETURN e.entity_id")}
    counts = Counter(isolated.values())
    labels = {r[0]:r[1] for r in session.run(
        "MATCH (n) WHERE NOT (n)--() RETURN coalesce(labels(n)[0], 'unlabeled'),count(*)")}
    actual = {}
    duplicates = 0
    for rel,x,y,n,k in session.run("""
        MATCH (a)-[r:CO_ACTED_WITH|WORKED_WITH]->(b)
        RETURN type(r), a.person_id, b.person_id, r.total, r.supported"""):
        key = rel,x,y
        duplicates += int(key in actual)
        actual[key] = n,k
    checks = {
        "unexpected_isolated_node": sum(labels.values())-len(isolated)+counts["movie"],
        "isolated_product_source_diff": sum(isolated.get(k)!=source_isolated.get(k)
                                            for k in isolated.keys() | source_isolated.keys()),
        "missing_title_source_diff": len(source_missing ^ missing),
        "no_review_source_diff": len(source_unrated ^ unrated),
        "pair_duplicates": duplicates,
        "pair_source_diff": sum(actual.get(k)!=expected.get(k) for k in actual.keys() | expected.keys()),
    }
    return checks, dict(isolated_by_label=labels, isolated_product_by_class=dict(sorted(counts.items())),
                        missing_product_title=len(missing), no_review_entities=len(unrated),
                        pair_keys=len(actual))
