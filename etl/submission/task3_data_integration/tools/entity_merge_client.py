"""Small stdlib-only PDI client; match libraries stay in the launcher's worker."""
from multiprocessing.connection import Client
import os
import json
from pathlib import Path
import sys


def main():
    if sys.argv[1:]==['--shutdown']:request=dict(shutdown=True)
    elif sys.argv[1:]==['--ping']:request=dict(ping=True)
    else:
        if len(sys.argv)<3 or Path(sys.argv[1]).resolve()!=Path(__file__).with_name('entity_merge_etl.py').resolve():
            raise ValueError('Expected the local entity merge adapter path')
        request=dict(argv=sys.argv[2:])
    info=json.loads((Path(os.environ['MERGE_WORK_DIR'])/'worker_connection.json').read_text(encoding='utf-8'))
    with Client(info['address'],family='AF_PIPE',authkey=bytes.fromhex(os.environ['MERGE_SESSION_TOKEN'])) as connection:
        connection.send(request)
        if not connection.poll(3600):raise TimeoutError('Merge worker did not answer within one hour')
        response=connection.recv()
    sys.stdout.write(response['output']);return response['exit_code']


if __name__=='__main__':raise SystemExit(main())
