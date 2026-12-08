"""Cross-check and summarize runner artifacts without distributing logs."""
import hashlib
import json
import statistics
from datetime import datetime
from pathlib import Path

here = Path(__file__).resolve().parent
root = here.parents[2]


def read(p):
    return json.loads(p.read_text(encoding="utf-8-sig"))


def check():
    manifest = root/"data/manifest.json"
    version = read(manifest)["dataset_version"]
    package = dict(version=version, manifest_sha256=hashlib.sha256(manifest.read_bytes()).hexdigest())
    quality = read(here/"quality_report.json")
    assert quality["status"]=="pass" and quality["summary"]["passed"]==24
    assert read(here/"counts.json")["tables"]==read(manifest)["counts"]
    ref = {r["query"]:r for r in read(here/"full_reference.json")}
    assert len(ref)==12 and all(x["ordered"] and x["graph_hash"]==x["sql_hash"] for x in ref.values())
    cases = read(here/"sample_cases.json")
    assert len(cases)>=16 and all(x["ordered"] for x in cases)
    assert len(quality["graph_failed_rows"])==11 and not any(quality["graph_failed_rows"].values())
    profile=read(here.parent/"optimization/profile.json")
    assert profile["manifest_sha256"]==package["manifest_sha256"]
    assert set(profile["trials"])=={"year","fulltext","B09","B10"}
    for trial in profile["trials"].values():
        for key in ("before","after"):
            side=trial[key]
            assert len(side["times_ms"])==5 and side["plan"] and side["cypher"]
            assert statistics.median(side["times_ms"])==side["median_ms"]
        assert round(trial["before"]["median_ms"]/trial["after"]["median_ms"],2)==trial["speedup"]
    package.update(checked_at=datetime.now().astimezone().isoformat(),graph_checks=len(quality["graph_failed_rows"]),
                   coverage=quality["coverage"],regression={},once_matches={},optimization_trials=len(profile["trials"]))
    package.update(sample_cases=len(cases),full_sql_matches=len(ref),checks=quality["summary"])
    for scope,suffix in [("sample","-sample"),("full","")]:
        tests=read(here/(scope+"_regression.json"))
        assert all(t["ordered"] for t in tests)
        assert sum(t["query"]=="S01" for t in tests)==(12 if scope=="sample" else 14)
        triples=[t for t in tests if t["query"]=="G03"]
        assert len(triples)==3 and all(t["graph_hash"]==t["sql_hash"] for t in triples)
        package["regression"][scope]=len(tests)
        entries = {}
        for q in sorted(ref):
            if scope=="full" and q not in "B01 B02 B05 B06 B07 B08 B09 B11".split():
                continue
            payload = read(root/"bench/results"/(version+suffix)/"graph"/(q+".json"))
            s = payload["summary"]
            assert payload["dataset_scope"]==scope and s["status"]=="ok" and s["consistent"]
            assert len(payload["runs"])==5
            assert {t["result_hash"] for t in payload["runs"]}=={s["result_hash"]}
            once=read(here.parent/"output"/"once"/(version+suffix)/(q+".json"))
            assert once["ok"] and once["query_id"]==q and once["result_hash"]==s["result_hash"]
            for metric,summary in [("engine_ms",s),("wall_ms",payload["wall_summary"])]:
                values=[r[metric] for r in payload["runs"]]
                assert [min(values),statistics.median(values),max(values)]==[summary[k] for k in ("min_ms","median_ms","max_ms")]
            if scope=="sample":
                assert s["golden_match"] and s["result_hash"]==payload["golden"]["golden_hash"]
            else:
                assert s["result_hash"]==ref[q]["graph_hash"]
            entries[q] = dict(params=payload["params"],engine_ms=s,wall_ms=payload["wall_summary"])
        package[scope] = entries
        package["once_matches"][scope]=len(entries)
    package.update(machine=payload["machine"],engine=payload["engine_version"],cache=payload["cache"])
    (here/"acceptance.json").write_text(json.dumps(package,indent=2,ensure_ascii=False)+"\n",encoding="utf-8")
    print("PASS",len(package["sample"]),"golden,",len(package["full"]),"benchmarks,",len(cases),"parameter cases")


if __name__=="__main__":
    check()
