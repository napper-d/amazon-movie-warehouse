"""Read-only export from the existing local queue; never copy database credentials."""
import argparse
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--count', type=int, default=400)
    p.add_argument('--project-root', type=Path, default=ROOT.parent)
    args = p.parse_args()
    project = args.project_root.resolve()
    sys.path.insert(0, str(project/'task2_page_collection/scrapy/amazon_pages'))
    from amazon_pages.utils.stage2_db import connect
    from amazon_pages.utils.live_capture import atomic_bytes, atomic_json, now
    excluded = set()
    latest = project/'task2_page_collection/output/stage18/latest.json'
    excluded_batch = None
    if latest.exists():
        detail = json.loads(latest.read_text('utf-8'))
        report = json.loads(Path(detail['report']).read_text('utf-8'))
        # Conservative: exclude the latest allocation even if that batch has finished.
        excluded.update(report.get('selected_asins', []))
        excluded_batch = detail.get('batch_id')
    with connect(options='-c default_transaction_read_only=on -c statement_timeout=60000') as conn:
        rows = conn.execute("SELECT q.product_id FROM crawl.crawl_queue q "
            "WHERE q.crawl_status='pending' AND q.attempt_count=0 "
            "AND q.product_id~'^[A-Z0-9]{10}$' AND NOT (q.product_id=ANY(%s)) "
            "AND NOT EXISTS (SELECT 1 FROM crawl.page_evidence e WHERE e.product_id=q.product_id) "
            "ORDER BY md5(q.product_id || 'docker-filecollector-20261026'),q.product_id LIMIT %s",
            (sorted(excluded), args.count)).fetchall()
    asins = [r[0] for r in rows]
    if len(asins) != args.count:
        raise ValueError('not enough eligible fresh ASINs')
    body = ('\n'.join(asins)+'\n').encode()
    atomic_bytes(ROOT/'input/asins.txt', body)
    atomic_bytes(ROOT/'input/asins-smoke.txt', ('\n'.join(asins[:10])+'\n').encode())
    info = {'created_at': now(), 'count': len(asins), 'sha256': hashlib.sha256(body).hexdigest(),
        'selection': 'pending, attempt_count=0, valid ASIN, no existing evidence; deterministic order',
        'excluded_latest_batch': excluded_batch, 'excluded_asin_count': len(excluded),
        'production_database_writes': 0, 'website_requests': 0, 'reservation_created': False,
        'note': 'Before live test, stop the original collector or constrain it to a disjoint assignment.'}
    atomic_json(ROOT/'input/selection.json', info)
    print(json.dumps(info))


if __name__ == '__main__':
    main()
