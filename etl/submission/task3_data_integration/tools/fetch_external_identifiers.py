"""Bounded external evidence collection: exact ASIN joins, never title-only guesses.

Two batches at most for this frozen 1000-product pilot. Raw responses are retained;
this collector does not alter existing classifications or database rows.
"""
import argparse
import datetime as dt
import hashlib
import json
from pathlib import Path
import urllib.parse
import urllib.request
import urllib.error

ENDPOINT = 'https://query.wikidata.org/sparql'
PROPERTY = 'https://www.wikidata.org/wiki/Property:P5749'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--work', type=Path, required=True)
    args = parser.parse_args()
    work = args.work.resolve()
    out = work / 'external'
    out.mkdir(exist_ok=True)
    asins = []
    for f in sorted((work / 'manifest').glob('*.json')):
        asins.extend(r['asin'] for r in json.loads(f.read_text(encoding='utf-8'))['rows'])
    if len(asins) != 1000 or len(set(asins)) != 1000:
        raise ValueError('This bounded collector expects the fixed 1000-product manifest')
    records, errors, queried = [], [], 0
    for start in range(0, 1000, 500):
        group = asins[start:start + 500]
        values = ' '.join(json.dumps(v) for v in group)
        query = '''SELECT ?asin ?item ?type ?isFilm ?isSeries ?isBook WHERE {
          VALUES ?asin { VALUES_ASINS }
          ?item wdt:P5749 ?asin . OPTIONAL { ?item wdt:P31 ?type }
          BIND(EXISTS { ?item wdt:P31/wdt:P279* wd:Q11424 } AS ?isFilm)
          BIND(EXISTS { ?item wdt:P31/wdt:P279* wd:Q5398426 } AS ?isSeries)
          BIND(EXISTS { ?item wdt:P31/wdt:P279* wd:Q571 } AS ?isBook)
        }'''.replace('VALUES_ASINS', values)
        stem = out / f'wikidata_asin_{start // 500 + 1}'
        stem.with_suffix('.sparql').write_text(query, encoding='utf-8')
        raw_path = stem.with_suffix('.json')
        try:
            if raw_path.exists():
                raw = raw_path.read_bytes()
            else:
                data = urllib.parse.urlencode(dict(query=query, format='json')).encode()
                request = urllib.request.Request(ENDPOINT, data=data, headers={
                    'User-Agent': 'CourseworkETL/1.0 (local academic data integration)',
                    'Accept': 'application/sparql-results+json'})
                with urllib.request.urlopen(request, timeout=20) as response:
                    raw = response.read()
                json.loads(raw)  # Do not cache a challenge/error page as evidence.
                raw_path.write_bytes(raw)
            body = json.loads(raw)
            queried += len(group)
            for row in body['results']['bindings']:
                asin = row['asin']['value']
                if asin not in group:
                    raise ValueError('Response identity not in requested ASIN group')
                types = [key for key in ('isFilm', 'isSeries', 'isBook')
                         if row.get(key, {}).get('value') == 'true']
                records.append(dict(asin=asin, match_method='exact_asin', external_id=row['item']['value'],
                    source_property=PROPERTY, asserted_type=row.get('type', {}).get('value'),
                    resolved_type=types[0] if len(types) == 1 else None,
                    source_record=str(raw_path), source_sha256=hashlib.sha256(raw).hexdigest(),
                    query_file=str(stem.with_suffix('.sparql')), retrieved_at=dt.datetime.now(dt.timezone.utc).isoformat()))
            print(f'[external] queried={queried}; exact identifier rows={len(records)}', flush=True)
        except (urllib.error.URLError, OSError, ValueError, KeyError) as exc:
            errors.append(dict(batch=start // 500 + 1, error=type(exc).__name__, detail=str(exc)[:250]))
            break  # No repeated retries against an unavailable public endpoint.
    (out / 'exact_identifier_evidence.json').write_text(json.dumps(records, ensure_ascii=False, indent=2), encoding='utf-8')
    summary = dict(requested_products=1000, queried_products=queried,
                   exact_matched_products=len({r['asin'] for r in records}), evidence_rows=len(records),
                   errors=errors, automatic_classification_updates=0,
                   policy='Exact ASIN only; no title-only identity or fabricated external values')
    (out / 'collection_summary.json').write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(summary, ensure_ascii=True))


if __name__ == '__main__':
    main()
