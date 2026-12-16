"""Download selected official IMDb files once; hash and pin the snapshots."""
import argparse
import concurrent.futures
import datetime as dt
import hashlib
import json
from pathlib import Path
import time
import urllib.request

OUT = Path(__file__).resolve().parents[1] / 'imdb_enrichment/data/20261031'


def fetch(name):
    url = 'https://datasets.imdbws.com/' + name + '.tsv.gz'
    target = OUT / (name + '.tsv.gz')
    meta = target.with_suffix(target.suffix+'.json')
    if target.exists() and meta.exists():
        return json.loads(meta.read_text(encoding='utf-8'))
    errors = []
    for attempt in range(1,4):
        part = target.with_suffix('.gz.part')
        try:
            with urllib.request.urlopen(url, timeout=35) as response, part.open('wb') as f:
                expected=response.headers.get('Content-Length')
                h=hashlib.sha256(); size=0
                while block := response.read(1024*1024):
                    f.write(block); h.update(block); size+=len(block)
                    if size % (32*1024*1024)==0:
                        print(json.dumps(dict(file=name,bytes=size)),flush=True)
                if expected and size != int(expected):
                    raise ValueError('Incomplete response')
                info=dict(file=name,url=url,bytes=size,sha256=h.hexdigest(),
                    etag=response.headers.get('ETag'),last_modified=response.headers.get('Last-Modified'),
                    obtained_at=dt.datetime.now(dt.timezone.utc).isoformat(),status='downloaded')
            part.replace(target)
            meta.write_text(json.dumps(info,indent=2),encoding='utf-8')
            print(json.dumps(info),flush=True)
            return info
        except Exception as error:
            errors.append(dict(attempt=attempt,type=type(error).__name__,message=str(error)))
            print(json.dumps(dict(file=name,error=errors[-1])),flush=True)
            if attempt<3: time.sleep(3)
    return dict(file=name,url=url,status='download_failed',errors=errors)


if __name__ == '__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--files',nargs='+',default=['title.basics','title.crew','name.basics'],
        choices=['title.basics','title.crew','name.basics','title.principals','title.akas','title.episode','title.ratings'])
    args=parser.parse_args()
    OUT.mkdir(parents=True,exist_ok=True)
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        results=list(pool.map(fetch,args.files))
    manifests=[json.loads(p.read_text(encoding='utf-8')) for p in sorted(OUT.glob('*.tsv.gz.json'))]
    failures=[r for r in results if r['status']!='downloaded']
    (OUT/'download_status.json').write_text(json.dumps(manifests+failures,indent=2),encoding='utf-8')
    raise SystemExit(0 if all(r['status']=='downloaded' for r in results) else 1)
