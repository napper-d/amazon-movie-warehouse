"""Read-only integration checks for the running workbench bridge."""
import json
import math
import sys
import urllib.request


def request(path, data=None):
    raw = None if data is None else json.dumps(data).encode()
    with urllib.request.urlopen("http://127.0.0.1:8787/api/" + path, raw, timeout=390) as response:
        return json.load(response)


def equal(a, b):
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(equal(a[k], b[k]) for k in a)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(equal(x, y) for x, y in zip(a, b))
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return math.isclose(a, b, abs_tol=1e-6, rel_tol=0)
    return a == b


def check(q, params=None):
    runs = request("run", {"query_id": q, "params": params or {}})["engines"]
    base = None
    passed = set(runs) == {"relational", "distributed", "graph"}
    for name, run in runs.items():
        if run["status"] != "ok":
            print(q, name, run.get("reason", "")[:360], flush=True)
            passed = False
            continue
        rows = run["rows"]
        if run.get("row_count") != len(rows) or not isinstance(run.get("engine_ms"), (int, float)):
            print(q, name, "invalid count or missing engine time")
            passed = False
        for row in rows:
            for key in ("products", "cast", "directors", "genres"):
                if isinstance(row.get(key), str):
                    row[key] = json.loads(row[key])
            if q == "B14":
                products = row["products"]
                if len(products) != row["product_count"] or sum(
                    p["review_count"] for p in products.values()
                ) != row["review_count"] or any("page_status" not in p for p in products.values()):
                    print(q, name, "inconsistent product detail", row["entity_id"])
                    passed = False
            if q == "D04":
                scanned = bool((params or {}).get("deep"))
                if any((row[k] is not None) != scanned for k in ("missing_body", "missing_user")):
                    print(q, name, "incorrect deep scan status")
                    passed = False
        if base is None:
            base = rows
        if not equal(base, rows):
            passed = False
            print(q, name, "length", len(base), len(rows))
            for i, (a, b) in enumerate(zip(base, rows)):
                if not equal(a, b):
                    print("row", i, [k for k in a if not equal(a[k], b.get(k))])
                    break
    print(q, "OK" if passed else "FAIL", len(base or []), flush=True)
    return passed


if __name__ == "__main__":
    ids = sys.argv[1:] or [q["id"] for q in request("catalog")["queries"]]
    sys.exit(int(not all([check(q) for q in ids])))
