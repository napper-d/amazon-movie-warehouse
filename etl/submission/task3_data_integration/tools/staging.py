"""PDI batch adapters: immutable input, parallel HTML read, atomic staging commit.

HTML parsing happens here; normalization and content classification happen in KTR.
No network acquisition; postgres mode reads crawl and writes ONLY stage3.*.
"""
from __future__ import annotations

import argparse
import base64
from concurrent.futures import ThreadPoolExecutor
import csv
import datetime as dt
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import sys
import time
import uuid
import zlib

TASK = Path(__file__).resolve().parents[1]
ROOT = TASK.parent
sys.path.insert(0, str(ROOT / 'task2_page_collection/scrapy/amazon_pages'))
from product_row import deferred_tasks, project

VERSION = 'stage3-v6'
DEFAULT_WORKERS = 8
CONNECTION_TIMEOUT = 15
CONNECTION_RETRY_DELAYS = (3, 6, 12, 24) + (30,) * 7
INPUT = ['seq', 'asin', 'evidence_id', 'capture_status', 'page_status', 'detail_block_state', 'raw_title', 'type_signal',
         'category_path', 'directors_raw', 'actors_raw', 'genres_raw', 'runtime_raw', 'media_format_raw', 'isbn_raw',
         'strong_content_count', 'product_metadata_count', 'description_excerpt', 'aplus_excerpt',
         'payload_b64', 'input_error']
OUTPUT = INPUT + ['normalized_title', 'content_class', 'class_reason', 'quality_state', 'pdi_rule_version']
csv.field_size_limit(16 * 1024 * 1024)


class ClosingSQLite(sqlite3.Connection):
    def __exit__(self, *args):
        try:
            return super().__exit__(*args)
        finally:
            self.close()


def now():
    return dt.datetime.now(dt.timezone.utc).isoformat()


def atomic(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + '.' + uuid.uuid4().hex + '.tmp')
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2, default=str), encoding='utf-8')
    os.replace(temp, path)


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                     separators=(',', ':'), default=str).encode()).hexdigest()


def connect_postgres_with_retry(open_connection, work, diagnose=None):
    """Retry connection establishment only; never replay SQL or a transaction."""
    import psycopg
    # Local PostgreSQL has recovered just after the old five-attempt window.
    # Wait through a bounded outage without ever replaying SQL or a commit.
    delays = CONNECTION_RETRY_DELAYS

    def record(event):
        # Exception messages can include connection details; record safe fields only.
        line = '[database connection] ' + json.dumps(dict(at=now(), **event))
        print(line, flush=True)
        try:
            with (work / 'connection_retry.log').open('a', encoding='utf-8') as log:
                log.write(line + '\n')
        except OSError:
            print('[database connection] Could not append local retry log', flush=True)

    for attempt in range(1, len(delays) + 2):
        attempt_started = time.monotonic()
        try:
            connection = open_connection()
        except psycopg.OperationalError as error:
            elapsed = time.monotonic() - attempt_started
            state = error.sqlstate
            transient = state is None or state.startswith('08') or state in ('53300', '57P03')
            if diagnose is not None and transient and attempt in (1, len(delays) + 1):
                try:
                    diagnose(attempt, elapsed)
                    record(dict(status='diagnostic_saved', attempt=attempt,
                                file='connection_diagnostics.jsonl'))
                except Exception as diagnostic_error:
                    record(dict(status='diagnostic_failed', attempt=attempt,
                                error_type=type(diagnostic_error).__name__))
            if not transient or attempt > len(delays):
                record(dict(status='failed', attempt=attempt,
                            error_type=type(error).__name__, sqlstate=state,
                            elapsed_seconds=round(elapsed, 4)))
                raise
            delay = delays[attempt - 1]
            record(dict(status='retry', attempt=attempt, max_attempts=len(delays) + 1,
                        error_type=type(error).__name__, sqlstate=state, wait_seconds=delay,
                        elapsed_seconds=round(elapsed, 4)))
            time.sleep(delay)
        else:
            if attempt > 1:
                record(dict(status='recovered', attempt=attempt))
            return connection


def connect(mode, work, readonly=False):
    if mode == 'fixture':
        c = sqlite3.connect(work / 'fixture.sqlite', timeout=15, factory=ClosingSQLite)
        c.execute('PRAGMA foreign_keys=ON')
        return c
    import psycopg
    from psycopg.conninfo import make_conninfo
    from connection_diagnostics import capture_bounded
    options = '-c statement_timeout=120000'
    if readonly:
        options += ' -c default_transaction_read_only=on'
    if mode == 'sandbox':
        target = json.loads((work / 'target.json').read_text(encoding='utf-8'))
        if target['dbname'] != 'task3_pilot' or target['port'] == 5432 or target['host'] != '127.0.0.1':
            raise ValueError('Sandbox target must be the separate local pilot database')
        conninfo = make_conninfo(**target)
        application_name = 'task3_pilot'
    else:
        from amazon_pages import settings
        from amazon_pages.utils.db import build_dsn
        conninfo = build_dsn(vars(settings))
        application_name = 'task3_staging'
    return connect_postgres_with_retry(
        lambda: psycopg.connect(conninfo, options=options, connect_timeout=CONNECTION_TIMEOUT,
                               application_name=application_name), work,
        diagnose=lambda attempt, elapsed: capture_bounded(mode, work, attempt, elapsed))


def table(mode, name):
    return ('stage3.' if mode != 'fixture' else '') + name


def execute(c, mode, query, args=()):
    return c.execute(query if mode != 'fixture' else query.replace('%s', '?'), args)


def bulk_insert(c, mode, name, rows, columns=''):
    """Bulk transport within the caller's existing transaction; constraints stay on."""
    if not rows:
        return
    target = name + (' (' + columns + ')' if columns else '')
    if mode == 'fixture':
        c.executemany('INSERT INTO ' + target + ' VALUES (' + ','.join('?' for _ in rows[0]) + ')', rows)
    else:
        with c.cursor().copy('COPY ' + target + ' FROM STDIN') as copy:
            for row in rows:
                copy.write_row(row)


def schema(c, mode):
    source = (TASK / 'sql/01_staging.sql').read_text(encoding='utf-8-sig')
    if mode != 'fixture':
        c.execute(source)
        # Additive migration for an existing v1 pilot database; retain its results.
        c.execute("ALTER TABLE stage3.product ADD COLUMN IF NOT EXISTS page_status TEXT NOT NULL DEFAULT 'valid_product'")
        c.execute('ALTER TABLE stage3.product DROP CONSTRAINT IF EXISTS product_content_class_check')
        c.execute("""ALTER TABLE stage3.product ADD CONSTRAINT product_content_class_check
            CHECK(content_class IN ('movie','non_movie','collection','series','concert_or_other',
                                   'uncertain','not_applicable'))""")
    else:
        source = source.replace('CREATE SCHEMA IF NOT EXISTS stage3;', '').replace('stage3.', '')
        c.executescript(source)


def fixture_rows(work):
    """205 synthetic records, explicitly labelled fixtures; never counted as live data."""
    examples = [
        ('Film Alpha', 'Movie', 'Director A', '110 minutes', ''),
        ('Series Beta Season 1', 'TVSeries', 'Director B', '300 minutes', ''),
        ('Film Alpha and Film Gamma Box Set', 'Product', '', '', 'Box set containing two films'),
        ('A Novel', 'Book', '', '', ''),
        ('Band Live Concert', 'MusicEvent', '', '90 minutes', ''),
        ('Unknown Disc', 'Product', '', '', ''),
        ('Film Delta', 'Movie', 'Director D', '100 minutes', ''),
    ]
    rows = []
    for i in range(1, 206):
        title, kind, director, runtime, desc = examples[(i - 1) % len(examples)]
        asin = f'T{i:09d}'
        html = ('<html><head><link rel="canonical" href="https://example.invalid/dp/' + asin + '"/>'
                '<script type="application/ld+json">' + json.dumps({'@type': kind, 'name': title}) + '</script>'
                '</head><body><input id="ASIN" value="' + asin + '"><span id="productTitle">' + title + '</span>'
                '<div id="wayfinding-breadcrumbs_feature_div"><li>Movies &amp; TV</li></div>'
                '<div id="detailBullets_feature_div">' + ''.join(
                    '<li><span class="a-text-bold">' + k + ':</span> ' + v + '</li>'
                    for k, v in [('Director', director), ('Actors', 'Alpha, Jr., Beta'),
                                 ('Run time', runtime), ('Release date', 'January 2, 2008'),
                                 ('Language', 'English'), ('Genre', 'Drama')]) + '</div>' + desc + '</body></html>')
        path = work / 'fixture_sources' / (asin + '.html.gz')
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(gzip.compress(html.encode()))
        rows.append(dict(asin=asin, evidence_id=i, capture_status='success', page_kind='product',
                         path=str(path), sha256=hashlib.sha256(html.encode()).hexdigest(),
                         url='https://example.invalid/dp/' + asin, fetched_at='2000-01-01T00:00:00Z'))
    # Exercise a genuine per-page data error, not an injected program error.
    rows[-1]['path'] = str(work / 'fixture_sources/not_present.html.gz')
    return rows


def manifest_query(has_reviews):
    review_join = '''LEFT JOIN LATERAL (
        SELECT r0.* FROM crawl.page_classification_reviews r0
        WHERE r0.evidence_id=p.evidence_id AND r0.input_sha256=p.content_sha256
        ORDER BY r0.review_id DESC LIMIT 1) r ON true''' if has_reviews else ''
    effective = 'coalesce(r.outcome,a.outcome)' if has_reviews else 'a.outcome'
    review_columns = ('r.review_id,r.classifier_version AS review_classifier_version' if has_reviews
        else 'NULL::bigint AS review_id,NULL::text AS review_classifier_version')
    return f'''SELECT q.product_id,e.evidence_id,
        coalesce(e.effective_outcome,q.crawl_status),
        CASE WHEN e.effective_outcome='success' THEN 'product' ELSE e.page_kind END,e.storage_path,
        encode(e.content_sha256,'hex'),e.final_url,e.fetched_at,
        e.http_status,e.original_outcome,e.review_id,e.review_classifier_version
        FROM crawl.crawl_queue q LEFT JOIN LATERAL (
          SELECT p.*,a.outcome AS original_outcome,{effective} AS effective_outcome,{review_columns}
          FROM crawl.page_evidence p
          JOIN crawl.crawl_attempts a ON a.attempt_id=p.attempt_id
          {review_join}
          WHERE p.product_id=q.product_id
            AND coalesce(p.source_metadata->>'role','terminal')<>'intermediate'
            AND coalesce(p.page_kind,'')<>'intermediate'
          ORDER BY ({effective}='success') DESC,p.evidence_id DESC LIMIT 1
        ) e ON true ORDER BY q.product_id'''


def init(args):
    work = args.work
    work.mkdir(parents=True, exist_ok=True)
    if args.work == TASK or not str(work).startswith(str(TASK) + os.sep):
        raise ValueError('WORK_DIR must be a dedicated directory inside task3_data_integration')
    import psutil
    proc = psutil.Process()
    owners = [p for p in proc.parents() if p.name().lower() in ('java.exe', 'javaw.exe')]
    owner = owners[0] if owners else proc.parent()
    lock = work / 'active.lock'
    try:
        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        previous = json.loads(lock.read_text(encoding='utf-8'))
        try:
            alive = abs(psutil.Process(previous['pid']).create_time() - previous['created']) < 0.01
        except psutil.NoSuchProcess:
            alive = False
        if alive:
            raise RuntimeError('WORK_DIR is in use. Stop the old PDI job first; see README lock recovery.')
        lock.unlink()
        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    with os.fdopen(fd, 'w', encoding='utf-8') as stream:
        json.dump(dict(pid=owner.pid, created=owner.create_time()), stream)
    # A failed init must not leave its own lock behind.
    try:
        meta_path = work / 'manifest.json'
        if meta_path.exists():
            meta = json.loads(meta_path.read_text(encoding='utf-8'))
            if meta['mode'] != args.mode or meta['version'] != VERSION:
                raise ValueError('Existing manifest mode/version differs; use a new WORK_DIR.')
            identity = [{k: v for k, v in b.items() if k != 'rows'} for b in meta['batches']]
            if digest(identity) != meta['manifest_hash']:
                raise ValueError('Manifest changed')
        else:
            if args.mode == 'sandbox':
                raise ValueError('Run prepare-pilot.ps1 first to freeze 1000 committed source pages')
            if args.mode == 'fixture':
                rows = fixture_rows(work)
            else:
                with connect(args.mode, work, readonly=True) as c:
                    # One-time frozen metadata export. No filesystem walk/hash audit.
                    # Prefer successful terminal evidence; preserve rows without valid pages.
                    has_reviews = c.execute("SELECT to_regclass('crawl.page_classification_reviews') IS NOT NULL").fetchone()[0]
                    query = manifest_query(has_reviews)
                    params = ()
                    if args.input_limit:
                        query += ' LIMIT %s'
                        params = (args.input_limit,)
                    rows = [dict(zip(['asin', 'evidence_id', 'capture_status', 'page_kind', 'path',
                                      'sha256', 'url', 'fetched_at', 'http_status', 'original_outcome',
                                      'review_id', 'review_classifier_version'], r)) for r in c.execute(query, params)]
            if not rows:
                raise ValueError('No input products')
            batches = []
            for start in range(0, len(rows), 100):
                values = [dict(r, seq=start + n + 1) for n, r in enumerate(rows[start:start + 100])]
                number = start // 100 + 1
                item = dict(batch=number, count=len(values), sha256=digest(values))
                atomic(work / 'manifest' / f'{number:06d}.json', dict(item, rows=values))
                batches.append(item)
            meta = dict(mode=args.mode, version=VERSION, created_at=now(), total=len(rows),
                        manifest_hash=digest(batches), batches=batches, input_limit=args.input_limit)
            atomic(meta_path, meta)
        with connect(args.mode, work) as c:
            schema(c, args.mode)
            run = table(args.mode, 'etl_run')
            execute(c, args.mode, f'''INSERT INTO {run}
                (run_id,manifest_hash,rule_version,input_count,last_batch,created_at)
                VALUES (%s,%s,%s,%s,0,%s) ON CONFLICT(run_id) DO NOTHING''',
                (run_id(meta), meta['manifest_hash'], VERSION, meta['total'], now()))
            last = execute(c, args.mode, f'SELECT last_batch FROM {run} WHERE run_id=%s',
                           (run_id(meta),)).fetchone()[0]
        end = len(meta['batches'])
        if args.max_batches:
            end = min(end, last + args.max_batches)
        planned = range(last + 1, end + 1)
        (work / 'batch_plan.flag').unlink(missing_ok=True)
        with (work / 'batch_plan.csv').open('w', encoding='utf-8', newline='') as out:
            writer = csv.writer(out)
            writer.writerow(['batch_no'])
            writer.writerows((number,) for number in planned)
        if planned:
            (work / 'batch_plan.flag').write_text('pending batches', encoding='ascii')
        atomic(work / 'session.json', dict(started_at=now(), batches=0, max_batches=args.max_batches,
                                           workers=args.workers, planned_batches=len(planned),
                                           start_batch=last + 1))
        print(f'[init] mode={args.mode}; products={meta["total"]}; workers={args.workers}; frozen manifest ready', flush=True)
    except BaseException:
        lock.unlink(missing_ok=True)
        raise


class PageDataError(Exception):
    pass


def run_id(meta):
    return digest(dict(manifest_hash=meta['manifest_hash'], rule_version=VERSION))


def inspect_page_status(selector):
    """Page failure != stock unavailability. Do not inspect recommendations/reviews."""
    from amazon_pages.utils.page_conditions import region_unavailable, checkpoint_marker
    title = ' '.join(selector.xpath('//title/text()').getall()).strip()
    main = ' '.join(selector.xpath('//*[@id="productTitle"]//text()').getall()).strip()
    if not main and re.search(r"page not found|sorry! we couldn.t find|amazon.com.{0,10}404", title, re.I):
        return 'page_not_found', 'error_document_title:' + title
    if region_unavailable(selector):
        return 'unavailable', 'prime_video_service_area_restriction'
    if not main and (checkpoint_marker(selector) or selector.xpath('//input[@id="captchacharacters"] | //input[@type="password"]').get()):
        return 'restricted', 'verification_or_login_form'
    if not main:
        notices = ' '.join(selector.xpath(
            '//h1//text() | //h2//text() | //*[@role="alert"]//text() | '
            '//*[contains(@class,"error-message")]//text() | '
            '//*[@data-testid="error-message"]//text()'
        ).getall())
        if re.search(r"sorry! we couldn.t find that page|page not found", notices, re.I):
            return 'page_not_found', 'main_error_message:' + notices[:250]
        if re.search(r"this title isn.t available|this video is (currently )?unavailable|"
                     r"not available in your (location|country|region)", notices, re.I):
            return 'unavailable', 'main_unavailable_message:' + notices[:250]
    return 'valid_product', ''


def clean_text(node):
    return re.sub(r'\s+', ' ', ' '.join(node.xpath(
        './/text()[not(ancestor::script) and not(ancestor::style)]').getall())).strip()


class DomIndex:
    """One ID scan; preserve duplicate IDs and document order."""
    def __init__(self, selector):
        self.by_id = {}
        self.order = {}
        for position, element in enumerate(selector.root.xpath('//*[@id]')):
            self.by_id.setdefault(element.get('id'), []).append(element)
            self.order[element] = position

    def nodes(self, *names):
        from parsel import Selector, SelectorList
        elements = [e for name in names for e in self.by_id.get(name, [])]
        elements.sort(key=self.order.__getitem__)
        return SelectorList([Selector(root=e, type='html') for e in elements])


DETAIL_BLOCK_IDS = ('detailBullets_feature_div', 'detail-bullets', 'productDescription',
                    'aplus', 'aplus_feature_div', 'aplus3p_feature_div',
                    'productOverview_feature_div', 'productDetails_detailBullets_sections1',
                    'productDetails_techSpec_section_1', 'importantInformation')


def mark_detail_blocks(selector, payload, row, index):
    present = [name for name in DETAIL_BLOCK_IDS if name in index.by_id]
    rpi = any(name.startswith('rpi-attribute-') for name in index.by_id)
    tables = any(e.tag == 'table' for name, elements in index.by_id.items()
                 if name.startswith('productDetails') for e in elements)
    if rpi:
        present.append('rpi-attribute-*')
    if tables:
        present.append('table[id^=productDetails]')
    payload['page_template'] = ('retail_detail_bullets' if 'detailBullets_feature_div' in present
        else 'retail_details_table' if tables or 'productOverview_feature_div' in present
        else 'rpi_product' if rpi else 'retail_other' if present else 'retail_sparse')
    row['detail_block_state'] = 'present' if present else 'missing'
    payload['fields']['detail_block_state'] = dict(
        raw_value=dict(checked_ids=list(DETAIL_BLOCK_IDS), present_ids=present),
        normalized_value=row['detail_block_state'], field_location='DOM id presence check',
        quality='structural_observation_not_proof_of_capture_failure')
    if not present:
        payload['issues'].append('capture_missing_detail_block')


def enrich_legacy(selector, payload, row, index):
    """Legacy VHS/DVD anchors from the supplied structure report; no per-page rules."""
    fields, details = payload['fields'], payload['details']

    def put(name, raw, location, normalized=None, quality='extracted'):
        if raw:
            fields[name] = dict(raw_value=raw, normalized_value=raw if normalized is None else normalized,
                                field_location=location, quality=quality)

    # Get the sibling of the exact Format label; do not confuse contributor text with format.
    byline = index.nodes('bylineInfo')
    format_nodes = byline.xpath('.//span[normalize-space(.)="Format:"]/following-sibling::span[1]')
    carrier = clean_text(format_nodes[0]) if format_nodes else ''
    location = '#bylineInfo span[Format:]/following-sibling::span[1]'
    if not carrier:
        carrier = details.get('media format', '') or details.get('format', '')
        location = 'detail label:media format/format'
    if not carrier:
        match = re.search(r'\[(VHS|DVD|Blu-ray)\]|\((VHS|DVD|Blu-ray)\)', row['raw_title'], re.I)
        carrier = next((v for v in match.groups() if v), '') if match else ''
        location = '#productTitle explicit bracketed carrier'
    if carrier:
        put('media_format', carrier, location)
    row['media_format_raw'] = carrier

    # RPI-only book metadata: label/value classes, not the whole icon block.
    rpi_alias = {'isbn-10': 'isbn_10', 'isbn-13': 'isbn_13', 'publisher': 'publisher',
                 'publication date': 'publication_date', 'language': 'languages'}
    for node in index.nodes(*(name for name in index.by_id if name.startswith('rpi-attribute-'))):
        labels = node.css('.rpi-attribute-label')
        values = node.css('.rpi-attribute-value')
        if not labels or not values:
            continue
        label, value = clean_text(labels[0]).lower().rstrip(':'), clean_text(values[0])
        name = rpi_alias.get(label)
        if name and value:
            put('rpi_' + name, value, '#' + node.attrib['id'] + ' .rpi-attribute-value')
            # Do not overwrite a different source value; retain both candidates.
            if name not in fields:
                put(name, value, '#' + node.attrib['id'] + ' .rpi-attribute-value')
            details.setdefault(label, value)
    for label, name in [('isbn-10', 'isbn_10'), ('isbn-13', 'isbn_13'), ('publisher', 'publisher'),
                        ('publication date', 'publication_date'), ('region code', 'region_code'),
                        ('format', 'format_features'), ('runtime', 'runtime'),
                        ('edition', 'edition_statement'), ('version', 'edition_statement'),
                        ('original title', 'original_title'), ('manufacturer', 'manufacturer')]:
        if details.get(label) and name not in fields:
            put(name, details[label], 'detail label:' + label)
    cut = re.search(r"\b(?:director['’]s cut|extended cut|theatrical cut|unrated cut|uncut)\b", row['raw_title'], re.I)
    if cut:
        put('cut_version', cut[0], '#productTitle exact cut designation',
            quality='explicit_source_designation_not_work_identity')
    row['isbn_raw'] = ' | '.join(details[k] for k in ('isbn-10', 'isbn-13') if details.get(k))

    # Byline links give unambiguous individual names plus an explicit role.
    by_role = {}
    for ordinal, author in enumerate(byline.css('span.author'), 1):
        links = author.css('a.a-link-normal')
        roles = author.css('.contribution')
        if not links or not roles:
            continue
        name, role_text = clean_text(links[0]), clean_text(roles[0]).lower()
        matched_roles = [r for token, r in [('director', 'director'), ('actor', 'actor'),
                                          ('writer', 'writer'), ('producer', 'producer'),
                                          ('contributor', 'contributor'), ('author', 'author')]
                         if re.search(r'\b' + token + r's?\b', role_text)]
        for role in matched_roles if name else []:
            loc = '#bylineInfo span.author[' + str(ordinal) + '] a/.contribution'
            payload['credits'].append(dict(raw_name=name, role=role, ordinal=ordinal,
                                           location=loc, quality='source_named_credit'))
            by_role.setdefault(role, []).append(name)
            put('byline_' + role + '_' + str(ordinal), name, loc)
    if not row['directors_raw'] and by_role.get('director'):
        row['directors_raw'] = ' | '.join(by_role['director'])
    row['actors_raw'] = details.get('actors', '') or ' | '.join(by_role.get('actor', []))
    row['genres_raw'] = details.get('genre', '')

    for selector_id, output_name in [('productDescription', 'description_excerpt'), ('aplus', 'aplus_excerpt')]:
        nodes = index.nodes(selector_id)
        text = clean_text(nodes[0]) if nodes else ''
        if text:
            put(output_name, text[:4000], '#' + selector_id,
                quality='first_4000_char_excerpt_not_structured_fact')
        row[output_name] = text[:4000]
    row['strong_content_count'] = str(sum([
        bool(row['directors_raw']), bool(row['actors_raw']),
        bool(row['runtime_raw']), bool(details.get('genre'))]))
    row['product_metadata_count'] = str(sum(bool(details.get(k)) for k in
        ('studio', 'release date', 'number of discs', 'media format', 'format', 'language', 'publisher')))
    payload['signals'].update(carrier=carrier, isbn=row['isbn_raw'],
        strong_content_count=int(row['strong_content_count']),
        product_metadata_count=int(row['product_metadata_count']),
        description_excerpt=row['description_excerpt'], aplus_excerpt=row['aplus_excerpt'])


def parse_page(item):
    from parsel import Selector
    from amazon_pages.utils.offline_extract import extract
    from amazon_pages.utils.snapshot import inspect_local_html
    from template_extract import enrich_prime, normalize_values, put
    payload = dict(source=item, fields={}, issues=[])
    row = dict(seq=str(item['seq']), asin=item['asin'], evidence_id=str(item['evidence_id'] or ''),
               capture_status=item['capture_status'], page_status='valid_product', detail_block_state='not_inspected', raw_title='', type_signal='', category_path='',
               directors_raw='', actors_raw='', genres_raw='', runtime_raw='', media_format_raw='', isbn_raw='',
               strong_content_count='0', product_metadata_count='0',
               description_excerpt='', aplus_excerpt='', input_error='')
    try:
        if item['capture_status'] != 'success' or item.get('page_kind') != 'product':
            status = item['capture_status']
            row['page_status'] = ('page_not_found' if status in ('page_not_found', 'http_404')
                                  else 'unavailable' if status in ('unavailable', 'region_unavailable', 'service_region_unavailable')
                                  else 'restricted' if status in ('restricted_access', 'captcha_or_blocked', 'rate_limited', 'robots_blocked')
                                  else 'identity_mismatch' if status == 'identity_mismatch'
                                  else 'page_error' if status == 'page_error'
                                  else 'not_acquired')
            raise PageDataError('no_verified_product_page:' + item['capture_status'])
        path = Path(item['path'])
        try:
            blob = path.read_bytes()
            body = gzip.decompress(blob) if path.suffix == '.gz' else blob
        except (OSError, EOFError, gzip.BadGzipFile, zlib.error) as exc:
            raise PageDataError(type(exc).__name__) from exc
        if hashlib.sha256(body).hexdigest() != item['sha256']:
            raise PageDataError('source_hash_mismatch')
        # Identity from canonical/ASIN anchors is independent of the caller's expected ASIN.
        html = body.decode('utf-8', errors='replace')
        if '\ufffd' in html:
            payload['issues'].append('utf8_replacement_character')
        selector = Selector(text=html)
        index = DomIndex(selector)
        row['page_status'], invalid_reason = inspect_page_status(selector)
        if invalid_reason:
            raise PageDataError(invalid_reason)
        identity = inspect_local_html(body, item['asin'], item.get('http_status') or 200,
                                      final_url=item.get('url') or '', selector=selector)
        payload['identity_check'] = identity
        if identity['outcome'] != 'success':
            status = identity['outcome']
            row['page_status'] = ('page_not_found' if status == 'page_not_found'
                else 'unavailable' if status == 'service_region_unavailable'
                else 'restricted' if status == 'restricted_access'
                else 'identity_mismatch' if status == 'identity_mismatch' else 'unrecognized')
            raise PageDataError('identity_check:' + identity['reason'])
        # Main identity has already been independently verified. The legacy reader's
        # recommendation-link fallback is deliberately not an identity authority.
        extracted = extract(path, asin=item['asin'], html_bytes=body, selector=selector)
        payload['fields'] = extracted['fields']
        payload['details'] = extracted['detail_pairs']
        if identity.get('template') != 'prime_video_detail':
            mark_detail_blocks(selector, payload, row, index)
        # XPath union deduplicates text when the buybox contains #availability.
        availability = re.sub(r'\s+', ' ', ' '.join(selector.xpath(
            '//*[@id="availability"]//text()[not(ancestor::script) and not(ancestor::style)] | '
            '//*[@id="outOfStock"]//text()[not(ancestor::script) and not(ancestor::style)] | '
            '//*[@id="availabilityInsideBuyBox_feature_div"]//text()[not(ancestor::script) and not(ancestor::style)]').getall())).strip()[:500]
        if availability:
            payload['fields']['product_availability'] = dict(raw_value=availability,
                normalized_value='stock_unavailable' if re.search(r'currently unavailable|temporarily unavailable', availability, re.I)
                else availability, field_location='#availability/#outOfStock', quality='stock_status_not_content_type')
        types = []
        for text in selector.xpath('//script[@type="application/ld+json"]/text()').getall():
            try:
                nodes = json.loads(text)
            except json.JSONDecodeError:
                payload['issues'].append('invalid_json_ld')
                continue
            def visit(node):
                if isinstance(node, list):
                    for n in node:
                        visit(n)
                elif isinstance(node, dict):
                    t = node.get('@type', [])
                    types.extend(t if isinstance(t, list) else [t])
                    # Only graph objects, not nested recommendations, are content type signals.
                    if '@graph' in node:
                        visit(node['@graph'])
            visit(nodes)
        row.update(raw_title=payload['fields'].get('title', {}).get('raw_value', ''),
                   type_signal='|'.join(str(t) for t in types),
                   category_path=' > '.join(extracted['breadcrumbs']),
                   directors_raw=extracted['detail_pairs'].get('director', ''),
                   runtime_raw=extracted['detail_pairs'].get('run time', '') or extracted['detail_pairs'].get('runtime', ''))
        # Reuse field extraction, but discard the demo's title-parenthetical edition guess.
        payload['fields'].pop('edition', None)
        payload['fields'].pop('asin', None)
        for field in ('directors', 'actors', 'writers', 'contributors', 'starring'):
            payload['fields'].pop(field, None)
        payload['credits'] = []
        for label, role in [('director', 'director'), ('actors', 'actor'), ('starring', 'starring'),
                            ('writers', 'writer'), ('contributor', 'contributor')]:
            raw = extracted['detail_pairs'].get(label, '')
            if raw:
                payload['credits'].append(dict(raw_name=raw, role=role, ordinal=1,
                                               location='detail label:' + label,
                                               quality='unsplit_source_credit'))
                if ',' in raw:
                    payload['issues'].append('ambiguous_credit_list:' + label)
        # Product-page release dates are product dates until independent work evidence exists.
        date = payload['fields'].pop('release_date', None)
        if date:
            payload['fields']['product_release_date'] = date
            date['quality'] = 'product_date_not_verified_work_release'
        # Preserve raw genre text rather than claiming an external controlled vocabulary.
        for name in ('genres', 'languages', 'subtitles'):
            if name in payload['fields']:
                payload['fields'][name]['quality'] = 'source_values_not_entity_resolution'
        payload['signals'] = dict(types=types, title=row['raw_title'], category=row['category_path'])
        enrich_legacy(selector, payload, row, index)
        if identity.get('template') == 'prime_video_detail':
            if not enrich_prime(selector, payload, row, item['asin']):
                row['detail_block_state'] = 'missing'
                payload['issues'].append('capture_missing_detail_block')
        # Preserve both format aliases while keeping the main runtime field consistent.
        if row['runtime_raw'] and 'run_time' not in payload['fields']:
            put(payload, 'run_time', row['runtime_raw'], 'detail label:runtime')
        put(payload, 'page_template', payload.get('page_template', 'unknown'), 'template dispatch')
        normalize_values(payload)
    except PageDataError as exc:
        if row['page_status'] == 'valid_product':
            row['page_status'] = 'source_error'
        row['input_error'] = str(exc)
        payload['issues'].append(str(exc))
    # Other exceptions are program errors and stop the batch rather than silently skipping it.
    row['payload_b64'] = base64.b64encode(json.dumps(payload, ensure_ascii=False,
                                                   default=str).encode()).decode()
    return row


def prepare(args):
    started = time.perf_counter()
    work, mode = args.work, args.mode
    meta = json.loads((work / 'manifest.json').read_text(encoding='utf-8'))
    with connect(mode, work) as c:
        last = execute(c, mode, f'SELECT last_batch FROM {table(mode,"etl_run")} WHERE run_id=%s',
                       (run_id(meta),)).fetchone()[0]
    number = last + 1
    rows = []
    if number <= len(meta['batches']):
        batch = json.loads((work / 'manifest' / f'{number:06d}.json').read_text(encoding='utf-8'))
        if digest(batch['rows']) != meta['batches'][number - 1]['sha256']:
            raise ValueError('Current input batch changed')
        parsing_started = time.perf_counter()
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            rows = list(pool.map(parse_page, batch['rows']))
        parse_seconds = time.perf_counter() - parsing_started
    else:
        parse_seconds = 0
    atomic(work / 'current.json', dict(run_id=run_id(meta), batch=number, previous=last,
                                     expected=len(rows), input_digest=digest(rows), parse_seconds=parse_seconds))
    with (work / 'input.csv').open('w', encoding='utf-8', newline='') as out:
        writer = csv.DictWriter(out, fieldnames=INPUT)
        writer.writeheader()
        writer.writerows(rows)
    if rows:
        (work / 'batches').mkdir(exist_ok=True)
        shutil.copyfile(work / 'input.csv', work / 'batches' / f'{number:06d}.input.csv')
    (work / 'output.csv').unlink(missing_ok=True)  # Never accept a stale PDI output.
    (work / 'continue.flag').unlink(missing_ok=True)
    print(f'[prepare] batch={number}; rows={len(rows)}; parse={parse_seconds:.3f}s; total={time.perf_counter()-started:.3f}s; no historical snapshot scan', flush=True)


def commit(args):
    started = time.perf_counter()
    work, mode = args.work, args.mode
    ctx = json.loads((work / 'current.json').read_text(encoding='utf-8'))
    with (work / 'output.csv').open(encoding='utf-8-sig', newline='') as source:
        reader = csv.DictReader(source)
        if reader.fieldnames != OUTPUT:
            raise ValueError('PDI output columns do not match the staging contract')
        rows = list(reader)
    if len(rows) != ctx['expected']:
        raise ValueError('Batch input/output count mismatch')
    originals = [{key: row[key] for key in INPUT} for row in rows]
    if digest(originals) != ctx['input_digest']:
        raise ValueError('PDI changed original values or batch order')
    if not rows:
        print('[commit] frozen manifest already complete', flush=True)
        return
    allowed = {'movie', 'non_movie', 'collection', 'series', 'concert_or_other', 'uncertain', 'not_applicable'}
    if any(r['content_class'] not in allowed or r['pdi_rule_version'] != VERSION for r in rows):
        raise ValueError('Invalid classification or rule version')
    (work / 'batches').mkdir(exist_ok=True)
    shutil.copyfile(work / 'output.csv', work / 'batches' / f'{ctx["batch"]:06d}.output.csv')
    counts = {}
    review_rows = []
    p, f, credit, issue, run, batches, followup = [table(mode, n) for n in
        ('product', 'field_value', 'credit', 'quality_issue', 'etl_run', 'batch', 'followup')]
    pending = {name: [] for name in (p, f, credit, issue, followup)}
    with connect(mode, work) as c:
        if mode == 'fixture':
            c.execute('BEGIN IMMEDIATE')
        suffix = ' FOR UPDATE' if mode != 'fixture' else ''
        last = execute(c, mode, f'SELECT last_batch FROM {run} WHERE run_id=%s' + suffix,
                       (ctx['run_id'],)).fetchone()[0]
        if last >= ctx['batch']:
            raise RuntimeError('Batch already committed; rerun the JOB to prepare the next batch')
        if last != ctx['previous']:
            raise RuntimeError('Checkpoint changed; another coordinator may be running')
        # Assemble one batch, then COPY parent and children within this transaction.
        for row in rows:
            data = json.loads(base64.b64decode(row['payload_b64']))
            s = data['source']
            counts[row['content_class']] = counts.get(row['content_class'], 0) + 1
            pending[p].append(
                    (ctx['run_id'], int(row['seq']), ctx['batch'], row['asin'], s['evidence_id'],
                     row['capture_status'], row['raw_title'] or None, row['normalized_title'] or None,
                     row['content_class'], row['class_reason'], row['quality_state'],
                     json.dumps(s, default=str), VERSION, row['page_status']))
            fields = data['fields']
            for required in ('title', 'genres', 'run_time', 'media_format', 'product_release_date'):
                if required not in fields:
                    data['issues'].append('missing_field:' + required)
            fields['title'] = dict(fields.get('title', {}), raw_value=row['raw_title'] or None,
                                   normalized_value=row['normalized_title'] or None,
                                   field_location=fields.get('title', {}).get('field_location', 'title missing'))
            for name, field in fields.items():
                raw = field.get('raw_value')
                value = field.get('normalized_value')
                if value in (None, '', []):
                    data['issues'].append('unusable_or_missing_field:' + name)
                    if raw in (None, '', [], {}):
                        continue
                    value = None  # Preserve an unusable date's raw evidence.
                values = value if isinstance(value, list) else [value]
                if not values:
                    values = [None]
                for ordinal, member in enumerate(values, 1):
                    if member == '':
                        continue
                    pending[f].append(
                            (ctx['run_id'], int(row['seq']), name, ordinal,
                             None if raw is None else json.dumps(raw, ensure_ascii=False),
                             None if member is None or member == '' else json.dumps(member, ensure_ascii=False),
                             field.get('field_location', 'unknown'), field.get('quality', 'extracted'),
                             s['evidence_id'], VERSION))
            for n, item in enumerate(data.get('credits', []), 1):
                pending[credit].append(
                        (ctx['run_id'], int(row['seq']), n, item['role'], item['raw_name'],
                         re.sub(r'\s+', ' ', item['raw_name']).strip(), item['location'], item['quality']))
            if row['content_class'] == 'uncertain':
                data['issues'].append('classification_uncertain:' + row['class_reason'])
            for n, message in enumerate(dict.fromkeys(data['issues']), 1):
                pending[issue].append(
                        (ctx['run_id'], int(row['seq']), n, message, now()))
            for task in deferred_tasks(row, fields):
                pending[followup].append(
                    (ctx['run_id'], int(row['seq']), task['task_code'], task['field_name'],
                     task['reason'], task['status'], s['evidence_id']))
            review_rows.append(project(row, data, ctx['run_id'], ctx['batch'], VERSION))
        bulk_started = time.perf_counter()
        for name in (p, f, credit, issue, followup):
            columns = ('run_id,seq,batch_no,asin,evidence_id,capture_status,raw_title,normalized_title,'
                       'content_class,class_reason,quality_state,source_record,rule_version,page_status') if name == p else ''
            bulk_insert(c, mode, name, pending[name], columns)
        bulk_seconds = time.perf_counter() - bulk_started
        execute(c, mode, f'INSERT INTO {batches} VALUES (%s,%s,%s,%s,%s)',
                (ctx['run_id'], ctx['batch'], len(rows), json.dumps(counts), now()))
        execute(c, mode, f'UPDATE {run} SET last_batch=%s WHERE run_id=%s', (ctx['batch'], ctx['run_id']))
        if args.fail_before_commit:
            raise RuntimeError('TEST: interrupted before atomic commit')
    # Everything above, including checkpoint, committed atomically.
    # Derived review export, not the authoritative checkpoint. All facts are in SQL.
    atomic(work / 'batches' / f'{ctx["batch"]:06d}.products.json', review_rows)
    # The database and products export retain the committed facts. Historical
    # transport CSV copies are only needed until that export succeeds.
    for suffix in ('input', 'output'):
        try:
            (work / 'batches' / f'{ctx["batch"]:06d}.{suffix}.csv').unlink(missing_ok=True)
        except OSError as exc:
            print(f'[cleanup] committed CSV retained: {exc}', flush=True)
    session = json.loads((work / 'session.json').read_text(encoding='utf-8'))
    session['batches'] += 1
    atomic(work / 'session.json', session)
    meta = json.loads((work / 'manifest.json').read_text(encoding='utf-8'))
    if ctx['batch'] < len(meta['batches']) and (session['max_batches'] == 0 or session['batches'] < session['max_batches']):
        (work / 'continue.flag').write_text('next batch', encoding='ascii')
    report = dict(batch=ctx['batch'], rows=len(rows), classes=counts, committed_at=now(),
                  run_id=ctx['run_id'], mode=mode, remaining=meta['total'] - min(ctx['batch'] * 100, meta['total']),
                  parse_seconds=ctx.get('parse_seconds'), bulk_seconds=bulk_seconds,
                  commit_seconds=time.perf_counter()-started, workers=args.workers)
    atomic(work / 'latest.json', report)
    print('[commit] ' + json.dumps(report, ensure_ascii=True), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('init', 'prepare', 'commit', 'finish'))
    parser.add_argument('--work', type=Path, required=True)
    parser.add_argument('--mode', choices=('fixture', 'postgres', 'sandbox'), default='fixture')
    parser.add_argument('--workers', type=int, default=DEFAULT_WORKERS, choices=range(1, 9))
    parser.add_argument('--max-batches', type=int, default=1)
    parser.add_argument('--input-limit', type=int, default=100,
                        help='New postgres manifest product limit; 0 = all. Existing manifests remain frozen.')
    parser.add_argument('--fail-before-commit', action='store_true')
    args = parser.parse_args()
    args.work = args.work.resolve()
    if args.max_batches < 0 or args.input_limit < 0:
        parser.error('max-batches and input-limit must be >= 0')
    if args.fail_before_commit and args.mode != 'fixture':
        parser.error('failure injection is fixture-only')
    if args.action == 'finish':
        (args.work / 'active.lock').unlink(missing_ok=True)
    else:
        globals()[args.action](args)


if __name__ == '__main__':
    main()
