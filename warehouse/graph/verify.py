"""Run from the repository root. Select the matching Bolt URI before starting."""
import argparse
import json
import os
import subprocess
import sys

from datetime import datetime

from adapter import Adapter, GRAPH, REPO_ROOT, CATALOG
from bench.compare import result_hash
from scripts.config import get_path

CORE = "B01 B02 B05 B06 B07 B08 B09 B11".split()
ALL = CORE + "B10 S01 S02 S03".split()


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--sample", action="store_true")
    p.add_argument("--once", action="store_true", help="also check standalone JSON response")
    p.add_argument("--only", nargs="+", choices=ALL)
    args = p.parse_args()
    a = Adapter()
    a.connect()
    try:
        size = a.session.run("MATCH (e:Entity) RETURN count(*)").single()[0]
        if size != (5000 if args.sample else 109402):
            raise SystemExit(f"Wrong Neo4j instance: {size} entities")
    finally:
        a.close()
    db = get_path("SAMPLE_DB", REPO_ROOT/"data/sample.sqlite") if args.sample else get_path("MOVIE_DATA_DB", required=True)
    version = "20261202-sample" if args.sample else "20261202"
    env = dict(os.environ, PYTHONUTF8="1")
    failed = []
    for q in args.only or (ALL if args.sample else CORE):
        print(q, flush=True)
        if args.once:
            result = subprocess.check_output([sys.executable, GRAPH/"adapter.py", "--once", "--query", q], env=env)
            response = json.loads(result)
            if not response["ok"]:
                failed.append(q + "/once")
            else:
                record = {key: response[key] for key in
                          ("engine", "engine_version", "query_id", "row_count", "engine_ms", "ok")}
                record.update(version=version, checked_at=datetime.now().astimezone().isoformat(),
                              result_hash=result_hash(response["rows"], CATALOG[q]["output"]))
                folder = GRAPH / "output" / "once" / version
                folder.mkdir(parents=True, exist_ok=True)
                (folder / (q+".json")).write_text(json.dumps(record, indent=2)+"\n", encoding="utf-8")
        cmd = [sys.executable, REPO_ROOT/"bench/runner.py", "--engine", "graph", "--query", q,
               "--adapter", GRAPH/"adapter.py", "--dataset-version", version, "--db", db]
        if not args.sample:
            cmd.append("--no-golden")
        if subprocess.run(cmd, env=env).returncode:
            failed.append(q)
    if failed:
        raise SystemExit(f"Failed: {failed}")


if __name__ == "__main__":
    main()
