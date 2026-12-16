"""Idempotent online lookup-index upgrade; no queue or capture rows are changed."""
import argparse
import json
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
NAME = 'idx_remote_assignment_items_product'
DEFINITION = f'CREATE INDEX {NAME} ON crawl.remote_assignment_items USING btree (product_id)'


def ensure_assignment_index(connect):
    # CONCURRENTLY must run outside an import transaction. A separate session lock
    # coordinates different assignments without holding the import coordination lock.
    with connect(autocommit=True, options='-c lock_timeout=5000 -c statement_timeout=300000',
                 application_name='collector_assignment_index_update') as conn:
        if conn.execute("SELECT to_regclass('crawl.remote_assignment_items')").fetchone()[0] is None:
            return dict(created=False, skipped=True, reason='assignment_table_absent')
        started = time.monotonic()
        conn.execute('SELECT pg_advisory_lock(204182,711)')
        try:
            def status():
                return conn.execute('SELECT i.indisvalid,pg_get_indexdef(i.indexrelid) FROM pg_index i '
                    'WHERE i.indexrelid=to_regclass(%s)', ('crawl.'+NAME,)).fetchone()
            old = status()
            if old is not None and old[1] != DEFINITION:
                raise ValueError('任务归属索引定义不同，已保留现场：'+NAME)
            repaired = old is not None and not old[0]
            if repaired:
                # A cancelled concurrent build can leave precisely this invalid
                # index behind. Rebuild only our exact definition, never a valid
                # or differently defined index belonging to another migration.
                conn.execute('DROP INDEX CONCURRENTLY crawl.'+NAME)
                old = None
            if old is None:
                conn.execute((ROOT/'sql/003_assignment_lookup_index.sql').read_text('utf-8'))
            current = status()
            if current is None or current != (True, DEFINITION):
                raise ValueError('任务归属索引未成功创建：'+NAME)
            return dict(name=NAME,created=old is None,repaired=repaired,valid=True,
                        elapsed_seconds=round(time.monotonic()-started,3))
        finally:
            conn.execute('SELECT pg_advisory_unlock(204182,711)')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply',action='store_true')
    args = parser.parse_args()
    if not args.apply:
        print((ROOT/'sql/003_assignment_lookup_index.sql').read_text('utf-8'))
        return
    sys.path.insert(0,str(ROOT.parent/'task2_page_collection/scrapy/amazon_pages'))
    from amazon_pages.utils.stage2_db import connect
    result = ensure_assignment_index(connect)
    (ROOT/'reviews/assignment-index-install.json').write_text(
        json.dumps(dict(index=result,data_rows_modified=0),indent=2)+'\n',encoding='utf-8')
    print(json.dumps(result))


if __name__ == '__main__':
    main()
