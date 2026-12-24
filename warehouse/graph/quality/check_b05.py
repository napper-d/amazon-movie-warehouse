"""Run the R4 extended/full acceptance suite through the graph JSON Lines protocol."""
import argparse
import hashlib
import json
import statistics
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from adapter import Adapter, GRAPH, QUERIES, prepare
from load.title_aliases import SHA256, OUT, check, export_pairs, inspect, read_lookup, size
from optimization.profile import compact, hits


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def save(path, obj):
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def cases_from(kit):
    version = read(kit / "version.json")
    check(version["lookup_sha256"] == SHA256, "Wrong toolkit version")
    for name in ("title_search.py", "series_keyword.csv"):
        data = (GRAPH / name).read_bytes()
        check(hashlib.sha256(data).hexdigest() == version["files"]["common/" + name],
              "Different resolver: " + name)
    cases = []
    for name, n in (("expected.json", 29), ("extended_cases.json", 3)):
        path = kit / name
        check(hashlib.sha256(path.read_bytes()).hexdigest() == version["files"][name], name)
        items = [case for case in read(path) if case["query_id"] == "B05"]
        check(len(items) == n, "Incomplete B05 test set")
        cases.extend(items)
    check(len({case["case_id"] for case in cases}) == 32, "Duplicate case ID")
    return cases


def run_cases(cases):
    payload = "".join(json.dumps(dict(query_id="B05", params=c["params"]),
                                 ensure_ascii=False) + "\n" for c in cases)
    proc = subprocess.run([sys.executable, "-B", GRAPH / "adapter.py", "--serve"],
                          input=payload, encoding="utf-8", capture_output=True, timeout=180)
    if proc.returncode:
        raise RuntimeError(proc.stderr[-1000:])
    replies = [json.loads(line) for line in proc.stdout.splitlines()]
    check(len(replies) == len(cases), "Unexpected response count")
    results = []
    for c, reply in zip(cases, replies):
        check(reply["engine"] == "graph" and reply["query_id"] == "B05", c["case_id"])
        if "error" in c:
            passed = not reply["ok"] and reply["error"]["message"] == c["error"]
        else:
            passed = (reply["ok"] and reply["rows"] == c["rows"]
                      and reply["row_count"] == c["row_count"])
        results.append(dict(case_id=c["case_id"], params=c["params"], passed=passed, **reply))
        print(c["case_id"], "PASS" if passed else "FAIL", c["params"]["keyword"],
              reply.get("row_count", reply.get("error")))
    return results


def measure(adapter, case):
    times = []
    for i in range(6):
        start = time.perf_counter()
        rows = adapter.execute("B05", case["params"])
        ms = (time.perf_counter() - start) * 1000
        check(rows == case["rows"], "Timing result differs")
        if i:
            times.append(round(ms, 3))
    query, params = prepare("B05", case["params"])
    result = adapter.session.run("PROFILE " + query, params)
    check(result.data() == rows, "PROFILE result differs")
    plan = compact(result.consume().profile)
    return dict(params=case["params"], resolved=params, rows=len(rows),
                times_ms=times, median_ms=statistics.median(times), db_hits=hits(plan), plan=plan)


def main(args):
    cases = cases_from(args.kit)
    _, lookup = read_lookup(args.lookup)
    args.out.mkdir(parents=True, exist_ok=True)
    a = Adapter()
    a.connect()
    try:
        s = a.session
        check(size(s)["entities"] == 109402, "Expected full graph")
        graph = inspect(s, lookup)
        export_pairs(s, args.out / "pairs.csv")
        subprocess.run([sys.executable, "-X", "utf8", "-B", args.kit / "check.py",
                        "--lookup", args.lookup, "--pairs", args.out / "pairs.csv"], check=True)
        results = run_cases(cases)
        save(args.out / "results.json", results)
        check(all(x["passed"] for x in results), "Failed cases in results.json")
        by_kw = {c["params"]["keyword"]: c for c in cases}
        check(a.execute("B05", {}) == by_kw["Harry"]["rows"], "Default query changed")
        check(a.execute("B05", {"keyword": "Harry", "limit": 0}) == [], "LIMIT 0")
        # Force the same real entity to match both branches without modifying the graph.
        q, p = prepare("B05", by_kw["The Prestige"]["params"])
        p["alias_key"] = "致命魔术"
        check(s.run(q, p).data() == by_kw["致命魔术"]["rows"], "Double-counted title/alias")
        hp = next(x["rows"] for x in results if x["params"]["keyword"] == "哈利波特")
        counts = dict(entities=len(hp), products=sum(r["product_count"] for r in hp),
                      reviews=sum(r["review_count"] for r in hp))
        check(list(counts.values()) == [48, 95, 1202], "Series counts")
        lineage = QUERIES["B05_lineage"]
        params = dict(key="致命魔术", id="EB000L212HC")
        paths = s.run(lineage, params).data()
        check([(x["entity_id"], x["asin"], x["reviews"]) for x in paths] ==
              [("EB000L212HC", "B000L212HC", 0), ("EB000L212HC", "B000LC55F2", 497)],
              "Product lineage changed")
        save(args.out / "lineage.json", dict(cypher=lineage, params=params, paths=paths))
        indexes = s.run("""SHOW INDEXES YIELD name, state, type
            WHERE name IN ['title_alias_key','entity_title'] RETURN name,state,type ORDER BY name""").data()
        check(len(indexes) == 2 and all(i["state"] == "ONLINE" for i in indexes), "Check indexes")
        trials = {w: measure(a, by_kw[w]) for w in ("罗马假日", "致命魔术", "哈利波特", "Harry Potter", "兄弟")}
        save(args.out / "profile.json", dict(warmup=1, runs=5, cypher=q, trials=trials))
        report = dict(status="pass", engine=a.engine_version, dataset="20261202", scope="extended/full",
                      checked_at=datetime.now().astimezone().isoformat(), sha256=SHA256, graph=graph,
                      indexes=indexes, ordered_cases_passed=len(results), common_cases=29,
                      extended_cases=3, expected_errors=sum("error" in c for c in cases),
                      defaults_ok=True, limit_zero_ok=True, duplicate_hit_ok=True, harry_potter=counts,
                      performance={k:{f:r[f] for f in ("rows","median_ms","db_hits")} for k,r in trials.items()})
        save(args.out / "acceptance.json", report)
        print(json.dumps(report, ensure_ascii=False, indent=2))
    finally:
        a.close()


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--kit", required=True, type=Path)
    p.add_argument("--lookup", required=True, type=Path)
    p.add_argument("--out", type=Path, default=OUT)
    main(p.parse_args())
