"""Hold a PostgreSQL run lock and launch native PDI parsing/Table Output.

The production staging schema or isolated task1_resume* schemas are accepted.
The committed contiguous row prefix itself is the durable checkpoint.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import xml.etree.ElementTree as ET

TASK=Path(__file__).resolve().parents[1]
ROOT=TASK.parent
sys.path.insert(0,str(ROOT/'task2_page_collection/scrapy/amazon_pages'))
from amazon_pages import settings
from amazon_pages.utils.db import build_dsn
import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict
import psutil

def sha(path):
    h=hashlib.sha256()
    with Path(path).open('rb') as f:
        for chunk in iter(lambda:f.read(1024*1024),b''):h.update(chunk)
    return h.hexdigest()

def checkpoint(c,schema):
    row=c.execute(sql.SQL('SELECT count(*),coalesce(max(source_row_num),0),coalesce(min(source_row_num),1) FROM {}.review_raw').format(sql.Identifier(schema))).fetchone()
    if row[0]!=row[1] or row[2]!=1:raise ValueError('Checkpoint is not a contiguous source prefix')
    return row[1]

def run(a):
    if a.schema!='staging' and not re.fullmatch(r'task1_resume[a-z0-9_]*',a.schema):raise ValueError('Use staging or a task1_resume* schema')
    if a.limit<0 or a.fail_after<0:raise ValueError('Invalid record limit')
    if a.schema=='staging' and (a.fail_after or a.kill_at):raise ValueError('Fault injection is restricted to isolated schemas')
    source=a.source.resolve();work=a.work.resolve();work.mkdir(parents=True,exist_ok=True)
    start=time.perf_counter()
    binding=dict(source_sha256=sha(source),source_bytes=source.stat().st_size,
        parser_sha256=sha(TASK/'udjc/ParseAmazonReviewsResume.udjc'),
        transformation_sha256=sha(TASK/'transformation/t1_parse_reviews_resumable.ktr'),batch_rows=5000)
    hash_seconds=time.perf_counter()-start
    dsn=build_dsn(vars(settings));params=conninfo_to_dict(dsn)
    # Keep the same session alive throughout Pan; advisory locks cannot be stale files.
    with psycopg.connect(dsn,connect_timeout=5,autocommit=True) as c:
        if not c.execute('SELECT pg_try_advisory_lock(hashtext(%s))',('task1:'+a.schema,)).fetchone()[0]:raise ValueError('Another extraction owns this schema')
        try:
            with c.transaction():
                c.execute(sql.SQL('CREATE SCHEMA IF NOT EXISTS {}').format(sql.Identifier(a.schema)))
                c.execute(sql.SQL('CREATE TABLE IF NOT EXISTS {}.source_binding(id int PRIMARY KEY CHECK(id=1), signature jsonb NOT NULL, completed_rows bigint, adopted_existing boolean NOT NULL DEFAULT false)').format(sql.Identifier(a.schema)))
                old=c.execute(sql.SQL('SELECT signature FROM {}.source_binding WHERE id=1').format(sql.Identifier(a.schema))).fetchone()
                if old and old[0]!=binding:raise ValueError('Source/parser changed; use a new schema')
                if not old:
                    exists=bool(c.execute('SELECT to_regclass(%s)',(a.schema+'.review_raw',)).fetchone()[0])
                    adopted=False;completed=None
                    if exists:
                        if not a.adopt_existing:raise ValueError('Unbound existing table: explicit --adopt-existing required')
                        # Adoption is limited to this project's previously loaded, frozen full source.
                        if binding['source_sha256']!='4b6ee09ea4880f3fb197b1407d45dfb08a892fbb48a9e7a2d74aa0572cdcc715':raise ValueError('Legacy source differs')
                        if checkpoint(c,a.schema)!=7911684:raise ValueError('Legacy full checkpoint differs')
                        adopted=True;completed=7911684
                    else:
                        c.execute(sql.SQL('''CREATE TABLE {}.review_raw (
                            source_row_num bigint PRIMARY KEY, product_id varchar(32), reviewer_id varchar(64),
                            profile_name text,helpfulness_raw varchar(32),helpfulness_numerator integer,
                            helpfulness_denominator integer,review_score numeric(2,1),review_time_epoch bigint,
                            review_summary text,review_text text,record_status varchar(16) NOT NULL DEFAULT 'VALID',
                            error_message text,source_file text NOT NULL DEFAULT 'movies.txt.gz',
                            ingested_at timestamptz NOT NULL DEFAULT now())''').format(sql.Identifier(a.schema)))
                        for name,column in [('idx_review_raw_product_id','product_id'),('idx_review_raw_reviewer_id','reviewer_id'),('idx_review_raw_review_time','review_time_epoch')]:
                            c.execute(sql.SQL('CREATE INDEX {} ON {}.review_raw ({})').format(sql.Identifier(name),sql.Identifier(a.schema),sql.Identifier(column)))
                        c.execute(sql.SQL('CREATE TABLE IF NOT EXISTS {}.reviewer_stage (reviewer_id varchar(64) PRIMARY KEY,profile_name text,review_count bigint NOT NULL DEFAULT 0,first_review_time_epoch bigint,last_review_time_epoch bigint)').format(sql.Identifier(a.schema)))
                    c.execute(sql.SQL('INSERT INTO {}.source_binding VALUES (1,%s::jsonb,%s,%s)').format(sql.Identifier(a.schema)),(json.dumps(binding),completed,adopted))
                    # Expose stable source identity without rewriting or adding columns to raw comments.
                    c.execute(sql.SQL("CREATE VIEW {}.review_source_identity AS SELECT r.source_row_num, (b.signature->>'source_sha256') || ':' || r.source_row_num::text AS source_review_id FROM {}.review_raw r CROSS JOIN {}.source_binding b WHERE b.id=1").format(*[sql.Identifier(a.schema)]*3))
            before=checkpoint(c,a.schema)
            if a.limit and a.limit<before:raise ValueError('Limit precedes checkpoint')
            completed=c.execute(sql.SQL('SELECT completed_rows FROM {}.source_binding WHERE id=1').format(sql.Identifier(a.schema))).fetchone()[0]
            if a.register_only or completed==before:
                report=dict(schema=a.schema,before=before,after=before,added=0,complete=completed==before,
                            registered_only=a.register_only,parser_started=False,source_hash_seconds=hash_seconds)
                (work/'last_status.json').write_text(json.dumps(report,indent=2),encoding='utf-8')
                print(json.dumps(report),flush=True);return 0
            env=os.environ.copy()
            for name,key,default in [('HW1_DB_HOST','host','localhost'),('HW1_DB_PORT','port','5432'),('HW1_DB_NAME','dbname','hw1'),('HW1_DB_USER','user',''),('HW1_DB_PASSWORD','password','')]:env[name]=params.get(key,default)
            env.update(PENTAHO_JAVA_HOME=str(a.java.parent.parent),KETTLE_HOME=str(work/'pdi_home'),PENTAHO_METASTORE_FOLDER=str(work/'pdi_home/metastore'))
            (work/'pdi_home/metastore').mkdir(parents=True,exist_ok=True)
            # Resolve only the local runtime copy; credentials never enter source or CLI.
            runtime=work/'runtime_connection.ktr'
            tree=ET.parse(TASK/'transformation/t1_parse_reviews_resumable.ktr')
            for connection in tree.getroot().findall('connection'):
                for tag,key,default in [('server','host','localhost'),('port','port','5432'),('database','dbname','hw1'),('username','user',''),('password','password','')]:
                    connection.find(tag).text=params.get(key,default)
            tree.write(runtime,encoding='utf-8',xml_declaration=True)
            # Absolute paths allow running Pan in work, so log files stay there.
            opens=list(dict.fromkeys(re.findall(r'--add-opens=[^"\s]+',(a.pdi/'Spoon.bat').read_text(errors='replace'))))
            command=[str(a.java),*opens,'-Xms128m','-Xmx512m','-DKETTLE_HOME='+env['KETTLE_HOME'],
                '-DPENTAHO_METASTORE_FOLDER='+env['PENTAHO_METASTORE_FOLDER'],'-Djava.locale.providers=COMPAT,SPI',
                '-jar',str(a.pdi/'launcher/launcher.jar'),'-lib',str(a.pdi/'libswt/win64'),'-main','org.pentaho.di.pan.Pan',
                '/file:'+str(runtime),'/level:Basic',
                '/maxloglines:1000','/maxlogtimeout:10','/param:RAW_FILE='+str(source),
                '/param:MAX_RECORDS='+str(a.limit),'/param:START_AFTER='+str(before),
                '/param:TASK1_SCHEMA='+a.schema,'/param:TEST_FAIL_AFTER='+str(a.fail_after)]
            stamp=time.strftime('%Y%m%d_%H%M%S');log=work/('pan_'+stamp+'.log')
            peak=0;began=time.perf_counter();test_killed=False
            with log.open('wb') as f:
                proc=subprocess.Popen(command,cwd=work,env=env,stdout=f,stderr=subprocess.STDOUT)
                try:
                    while proc.poll() is None:
                        try:peak=max(peak,psutil.Process(proc.pid).memory_info().rss)
                        except psutil.Error:pass
                        if a.kill_at and c.execute(sql.SQL('SELECT coalesce(max(source_row_num),0) FROM {}.review_raw').format(sql.Identifier(a.schema))).fetchone()[0]>=a.kill_at:
                            proc.kill();proc.wait();test_killed=True;break
                        time.sleep(.1)
                except BaseException:
                    proc.terminate();proc.wait();raise
            runtime.unlink(missing_ok=True)
            seconds=time.perf_counter()-began;after=checkpoint(c,a.schema)
            if proc.returncode==0 and a.limit==0:
                with c.transaction():
                    c.execute(sql.SQL('''INSERT INTO {}.reviewer_stage SELECT reviewer_id,min(profile_name),count(*),min(review_time_epoch),max(review_time_epoch)
                        FROM {}.review_raw WHERE reviewer_id IS NOT NULL GROUP BY reviewer_id
                        ON CONFLICT(reviewer_id) DO UPDATE SET profile_name=excluded.profile_name,review_count=excluded.review_count,
                        first_review_time_epoch=excluded.first_review_time_epoch,last_review_time_epoch=excluded.last_review_time_epoch''').format(sql.Identifier(a.schema),sql.Identifier(a.schema)))
                    c.execute(sql.SQL('UPDATE {}.source_binding SET completed_rows=%s WHERE id=1').format(sql.Identifier(a.schema)),(after,))
            report=dict(schema=a.schema,binding=binding,source=str(source),limit=a.limit,before=before,after=after,
                added=after-before,pan_seconds=seconds,source_hash_seconds=hash_seconds,java_peak_rss_bytes=peak,
                rows_per_second=(after-before)/seconds,exit_code=proc.returncode,test_process_killed=test_killed,log=str(log),
                table_bytes=c.execute('SELECT pg_total_relation_size(%s)',(a.schema+'.review_raw',)).fetchone()[0])
            (work/('run_'+stamp+'.json')).write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
            print(json.dumps(report,ensure_ascii=False),flush=True)
            return proc.returncode
        finally:
            (work/'runtime_connection.ktr').unlink(missing_ok=True)
            c.execute('SELECT pg_advisory_unlock(hashtext(%s))',('task1:'+a.schema,))

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--source',type=Path,default=ROOT/'movies.txt.gz')
    p.add_argument('--schema',default='staging');p.add_argument('--limit',type=int,default=0)
    p.add_argument('--work',type=Path,default=TASK/'output/resumable');p.add_argument('--fail-after',type=int,default=0)
    p.add_argument('--adopt-existing',action='store_true',help='Bind the known existing full dataset without reloading it')
    p.add_argument('--register-only',action='store_true',help='Check/register metadata without starting Pan')
    p.add_argument('--kill-at',type=int,default=0,help='Isolated verification only: terminate Java after committed prefix reaches this count')
    p.add_argument('--pdi',type=Path,default=Path('D:/download/pdi-ce-11.0.0.0-SNAPSHOT/data-integration'))
    p.add_argument('--java',type=Path,default=Path('C:/Program Files/Eclipse Adoptium/jdk-17.0.20.101-hotspot/bin/java.exe'))
    a=p.parse_args();sys.exit(run(a))
