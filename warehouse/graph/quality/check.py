"""Neo4j full-snapshot test cases. Template supplies IDs, thresholds and descriptions only."""
import json
import sys
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from adapter import Adapter, REPO_ROOT
from graph_coverage import inspect_coverage

# The first and last node are also checked for label and direction.
patterns = {
    "product": "(n:Product)", "review": "(a)-[r:REVIEWED]->(b)",
    "entity": "(n:Entity)", "person": "(n:Person)", "genre_dim": "(n:Genre)",
    "person_alias": "(n:Alias)", "entity_product": "(a)-[r:BELONGS_TO]->(b)",
    "entity_genre": "(a)-[r:HAS_GENRE]->(b)", "product_genre": "(a)-[r:PRODUCT_GENRE]->(b)",
    "entity_person": "(a)-[r:ACTED_IN|DIRECTED]->(b)",
}
keys = dict(product="n.asin", review="r.review_id", entity="n.entity_id",
            person="n.person_id", genre_dim="n.genre_id", person_alias="n.person_id,n.raw_name",
            entity_product="a.asin", entity_genre="a.entity_id,b.genre_id,r.source",
            product_genre="a.asin,b.genre_id,r.source", entity_person="b.entity_id,a.person_id,r.role")
tests = {
    "FK_review_asin": "review|NOT (a:Reviewer AND b:Product)",
    "FK_entity_product_asin": "entity_product|NOT a:Product",
    "FK_entity_product_entity": "entity_product|NOT b:Entity",
    "FK_product_genre_genre": "product_genre|NOT (a:Product AND b:Genre)",
    "FK_entity_genre_genre": "entity_genre|NOT (a:Entity AND b:Genre)",
    "FK_person_alias_person": "person_alias|COUNT { (n)<-[:HAS_ALIAS]-(:Person) } <> 1 OR NOT EXISTS { MATCH (n)<-[:HAS_ALIAS]-(p:Person) WHERE p.person_id=n.person_id }",
    "FK_entity_person_person": "entity_person|NOT (a:Person AND b:Entity)",
    "rating_range": "review|r.rating < 1 OR r.rating > 5",
    "v8_class_enum": "product|NOT n.v8_class IN ['movie','collection','concert_or_other','non_movie','not_applicable','series','uncertain']",
    "role_enum": "entity_person|r.role <> CASE type(r) WHEN 'ACTED_IN' THEN 'actor' ELSE 'director' END",
}


def run(session):
    def value(statement):
        return session.run(statement).single(strict=True)[0]

    def save(name, obj):
        (HERE/name).write_text(json.dumps(obj, ensure_ascii=False, indent=2)+"\n", encoding="utf-8")

    manifest = json.loads((REPO_ROOT/"data/manifest.json").read_text(encoding="utf-8-sig"))
    counts = {t: value(f"MATCH {pat} RETURN count(*)") for t,pat in patterns.items()}
    print(counts)
    if counts["entity"] == 5000:
        raise ValueError("Select the full database before generating the quality report")
    base = dict(engine="graph", dataset_version=manifest["dataset_version"],
                loaded_at=value("SHOW DATABASE neo4j YIELD creationTime RETURN toString(creationTime)"))
    tables = {t: dict(rows=counts[t], expected=n, status="pass" if counts[t]==n else "fail")
              for t,n in manifest["counts"].items()}
    checks = json.loads((HERE/"quality_report.example.json").read_text(encoding="utf-8"))["checks"]
    for c in checks:
        id_ = c["id"]
        t = c.get("table")
        if c["type"] == "uniqueness":
            fields = keys[t].split(",")
            # Source keys are non-null. Group by actual property values, including source/role.
            expr = fields[0] if len(fields)==1 else "["+keys[t]+"]"
            cond = " AND ".join(x+" IS NOT NULL" for x in fields)
            n = counts[t]-value(f"MATCH {patterns[t]} WHERE {cond} RETURN count(DISTINCT {expr})")
        elif c["type"] == "null_rate":
            var = "r" if t=="review" else "n"
            n = value(f"MATCH {patterns[t]} WHERE {var}.{c['column']} IS NULL RETURN count(*)")
            rate = n/counts[t]
            c.update(null_rows=n, null_rate=round(rate,6), status="pass" if rate<=c["max_null_rate"] else "fail")
            print(id_, n)
            continue
        else:
            t, cond = tests[id_].split("|",1)
            n = value(f"MATCH {patterns[t]} WHERE {cond} RETURN count(*)")
        print(id_, n)
        c.update(failed_rows=n, status="fail" if n else "pass")
    extras = {
        "movie_mapping": "MATCH (p:Product) WHERE COUNT { (p)-[:BELONGS_TO]->(:Entity) } <> CASE p.v8_class WHEN 'movie' THEN 1 ELSE 0 END RETURN count(*)",
        "entity_size": "MATCH (e:Entity) WHERE e.size IS NULL OR e.size=0 OR e.size<>COUNT { (e)<-[:BELONGS_TO]-() } RETURN count(*)",
        "reviewer_orphan": "MATCH (u:Reviewer) WHERE u.reviewer_id IS NULL OR NOT (u)-[:REVIEWED]->() RETURN count(*)",
        "alias_edge": "MATCH (a)-[:HAS_ALIAS]->(b) WHERE NOT (a:Person AND b:Alias) RETURN count(*)",
        "pair_bounds": "MATCH (a)-[r:CO_ACTED_WITH|WORKED_WITH]->(b) WHERE NOT (a:Person AND b:Person) OR r.total IS NULL OR r.supported IS NULL OR a=b OR r.total<2 OR r.supported<0 OR r.supported>r.total OR (type(r)='CO_ACTED_WITH' AND a.person_id>=b.person_id) RETURN count(*)",
    }
    extra = {k:value(v) for k,v in extras.items()}
    coverage_checks, coverage = inspect_coverage(session)
    extra.update(coverage_checks)
    nodes = {r["label"]:r["n"] for r in session.run("MATCH (n) RETURN labels(n)[0] AS label,count(*) AS n")}
    edges = {r["rel"]:r["n"] for r in session.run("MATCH ()-[r]->() RETURN type(r) AS rel,count(*) AS n")}
    failed = sum(c["status"]!="pass" for c in checks)
    ok = not failed and not any(extra.values()) and all(t["status"]=="pass" for t in tables.values())
    save("counts.json", dict(base,tables=counts))
    save("quality_report.json", dict(base, dataset_scope="full", tables=tables, checks=checks,
         checked_at=datetime.now().astimezone().isoformat(), nodes=nodes, relationships=edges,
         coverage=coverage, graph_failed_rows=extra, summary=dict(total=len(checks),passed=len(checks)-failed,failed=failed),
         status="pass" if ok else "fail"))
    print(extra, ok)
    return not ok


if __name__ == "__main__":
    a = Adapter()
    a.connect()
    try:
        sys.exit(run(a.session))
    finally:
        a.close()
