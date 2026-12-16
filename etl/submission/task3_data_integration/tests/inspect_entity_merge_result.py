"""Read-only final pilot result check, including native PDI output."""
import argparse
import csv
import hashlib
import json
from pathlib import Path
import sqlite3

TASK=Path(__file__).resolve().parents[1]


def inspect(work):
    source=TASK/'samples/movie_merge'
    connection=sqlite3.connect(Path(work).resolve().joinpath('integration.sqlite').as_uri()+'?mode=ro',uri=True)
    connection.row_factory=sqlite3.Row
    try:
        phases=[dict(r) for r in connection.execute('SELECT * FROM phase')]
        assert {p['name'] for p in phases}=={'input','movie','person'} and all(p['finalized'] for p in phases)
        has_collections=bool(connection.execute("SELECT 1 FROM sqlite_master WHERE name='collection_product'").fetchone())
        collection_asins={r[0] for r in connection.execute('SELECT asin FROM collection_product')} if has_collections else set()
        differences=[]
        for kind,file in [('movie','movie_comparisons.csv'),('person','person_comparisons.csv')]:
            with (source/file).open(encoding='utf-8-sig',newline='') as f:
                expected={tuple(sorted((r['left_id'],r['right_id']))):r['decision'] for r in csv.DictReader(f)}
            actual={tuple(sorted((r['left_id'],r['right_id']))):r['decision'] for r in connection.execute("SELECT * FROM decision WHERE kind=? AND decision!='not_displayed'",(kind,))}
            assert set(actual)==set(expected),(kind,len(actual),len(expected))
            for pair in actual:
                if actual[pair]!=expected[pair]:
                    assert kind=='movie' and set(pair)&collection_asins and actual[pair]=='review',(kind,pair)
                    differences.append(dict(pair=pair,before=expected[pair],after=actual[pair]))
        assert not connection.execute('PRAGMA foreign_key_check').fetchall()
        counts={t:connection.execute(f'SELECT count(*) FROM {t}').fetchone()[0] for t in ['product','source_assertion','credit','movie','person','movie_person','relationship_evidence']}
        if has_collections:
            counts.update({t:connection.execute(f'SELECT count(*) FROM {t}').fetchone()[0] for t in ['product_movie','collection_product','collection_member']})
            assert counts['collection_product']==4 and counts['collection_member']==8
            assert connection.execute("SELECT count(*) FROM product_movie WHERE asin='0783111231'").fetchone()[0]==6
            assert connection.execute("SELECT count(*) FROM product_movie WHERE asin='B000059TCE'").fetchone()[0]==2
            assert connection.execute('SELECT count(*) FROM product_outcome').fetchone()[0]==1000
            assert not connection.execute('SELECT 1 FROM collection_product JOIN review_movie_attribution USING(asin)').fetchone()
            assert not connection.execute('SELECT 1 FROM relationship_evidence e JOIN collection_member cm ON cm.movie_id=e.movie_id').fetchone()
        assert counts['product']==1000 and counts['credit']==4614
        decisions=[dict(r) for r in connection.execute('SELECT kind,decision,count(*) count FROM effective_decision GROUP BY kind,decision')]
        assert connection.execute("SELECT count(*) FROM effective_decision WHERE kind='movie' AND decision='suggest_merge'").fetchone()[0]==19
        assert connection.execute("SELECT count(*) FROM effective_decision WHERE kind='person' AND decision='suggest_merge'").fetchone()[0]==84
        manifest=json.loads(Path(work).joinpath('manifest.json').read_text(encoding='utf-8'))
        assert manifest['source']['products_sha256']==hashlib.sha256((source/'products.json').read_bytes()).hexdigest()
        return dict(work=str(Path(work).resolve()),phases=phases,counts=counts,decisions=decisions,
                    exact_demo_pairs_verified=not differences,demo_candidate_pairs_verified=True,
                    non_collection_demo_decisions_verified=True,collection_routing_changes=differences,
                    foreign_keys_valid=True,complete=True,
                    active_lock_released=not Path(work).joinpath('active.lock').exists())
    finally:connection.close()


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--work',type=Path,required=True);p.add_argument('--output',type=Path)
    args=p.parse_args();result=inspect(args.work);text=json.dumps(result,ensure_ascii=False,indent=2)+'\n'
    if args.output:args.output.write_text(text,encoding='utf-8')
    print(text)
