"""Run pipeline tests in a new disposable PostgreSQL cluster, never port 5432."""
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import uuid
import argparse

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--all-regressions',action='store_true')
    args=parser.parse_args()
    out = ROOT/'output/pipeline_validation'/uuid.uuid4().hex
    out.mkdir(parents=True)
    binaries = Path('D:/your-path/PostgreSQL_HW1/pgsql/bin')
    with socket.socket() as sock:
        sock.bind(('127.0.0.1',0))
        port = sock.getsockname()[1]
    flags = getattr(subprocess,'CREATE_NO_WINDOW',0)
    def call(args):
        # A server descendant can inherit a pipe and keep communicate() blocked
        # on Windows. Use a real log file, not PIPE, for server-control commands.
        with (out/'commands.log').open('ab') as log:
            subprocess.run([str(v) for v in args],stdout=log,stderr=subprocess.STDOUT,
                creationflags=flags,timeout=60,check=True)
    started = False
    code = 1
    try:
        call([binaries/'initdb.exe','-D',out/'data','-A','trust','-U','pipeline_test','-E','UTF8','--locale=C'])
        started = True
        call([binaries/'pg_ctl.exe','-D',out/'data','-l',out/'postgres.log','-o',f'-p {port} -h 127.0.0.1','-w','start'])
        call([binaries/'createdb.exe','-h','127.0.0.1','-p',port,'-U','pipeline_test','pipeline_tests'])
        env = os.environ.copy()
        env.update(HW1_PIPELINE_TEST_DSN=f'host=127.0.0.1 port={port} user=pipeline_test dbname=pipeline_tests',
            PYTHONPATH=str(ROOT/'scrapy/amazon_pages')+';'+str(ROOT/'tests'), PYTHONIOENCODING='utf-8', PYTHONUTF8='1')
        with (out/'tests.txt').open('w',encoding='utf-8') as log:
            modules=['test_commit_pipeline']
            if args.all_regressions:
                modules += ['test_session_batch','test_parallel_batch','test_overnight','test_storage_repair',
                    'test_identity_mismatch','test_browser_transport','test_captcha','test_long_running',
                    'test_windows_runtime','test_windows_recovery','test_source_review','test_telemetry','test_state_io',
                    'test_persistent_browser','test_health_bypass']
            code = subprocess.run([sys.executable,'-m','unittest',*modules,'-v'],env=env,
                stdout=log,stderr=subprocess.STDOUT,creationflags=flags,
                timeout=360 if args.all_regressions else 180).returncode
    finally:
        if started and (out/'data/postmaster.pid').exists():
            call([binaries/'pg_ctl.exe','-D',out/'data','-m','fast','-w','stop'])
        result = {'directory':str(out),'port':port,'test_exit':code,'production_database_writes':0}
        (out/'validation.json').write_text(json.dumps(result),encoding='utf-8')
        (out.parent/'latest.json').write_text(json.dumps(result),encoding='utf-8')
        print(json.dumps(result))
        if (out/'tests.txt').exists():
            print((out/'tests.txt').read_text('utf-8')[-7000:])
    return code


if __name__ == '__main__':
    raise SystemExit(main())
