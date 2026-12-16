"""Reserve pending ASINs in the local DB and upload a Linux collector assignment over SSH."""
import argparse
import datetime as dt
import hashlib
import ipaddress
import json
import os
from pathlib import Path, PurePosixPath
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from collector.core.utils.live_capture import atomic_bytes, atomic_json
from tools.remote_assignments import migrate, reserve, require_reserved, release

FILES = ('input/asins.txt','config/collector.json','compose.yaml','selection.json')


def latest_exclusions(project, reuse_stopped_local_selection=False):
    excluded = set()
    latest = project/'task2_page_collection/output/stage18/latest.json'
    if latest.exists():
        details = json.loads(latest.read_text('utf-8'))
        path = Path(details['report'])
        if not path.is_absolute():
            path = project/path
        report = json.loads(path.read_text('utf-8'))
        if reuse_stopped_local_selection:
            status = json.loads((path.parent/'status.json').read_text('utf-8'))
            if (not report.get('finished_at')
                    or status.get('state') != 'finished' or not status.get('cleanup_ok')
                    or report.get('pending_recovery') or status.get('pending_recovery')):
                raise ValueError('local selection is not confirmed stopped and fully closed; exclusions preserved')
        else:
            excluded.update(report.get('selected_asins', []))
    elif reuse_stopped_local_selection:
        raise ValueError('no local selection report to verify; exclusions preserved')
    # Preserve existing read-only test allocations too; never overwrite their files.
    old = ROOT/'input/asins.txt'
    if old.exists():
        old_asins = set(old.read_text('utf-8-sig').splitlines())
        status_path, assignment_path = ROOT/'data/status.json', ROOT/'data/assignment.json'
        completed = False
        if status_path.exists() and assignment_path.exists():
            status = json.loads(status_path.read_text('utf-8'))
            assignment = json.loads(assignment_path.read_text('utf-8'))
            completed = (status.get('state') == 'finished' and status.get('remaining') == 0
                         and status.get('completed_attempts') == len(old_asins)
                         and set(assignment.get('asins', [])) == old_asins)
        if not completed:
            excluded.update(old_asins)
    return sorted(a.strip() for a in excluded if a.strip())


def materialize(payload):
    directory = ROOT/'dispatches'/payload['node_id']/payload['assignment_id']
    def json_bytes(value):
        return (json.dumps(value,ensure_ascii=False,sort_keys=True,indent=2)+'\n').encode()

    def reuse_existing(relative, body):
        path = directory/relative
        if not path.exists():
            return body
        actual = path.read_bytes()
        if actual == body:
            return actual
        if relative.endswith('.json'):
            try:
                # PostgreSQL jsonb does not preserve key order. Preserve the original
                # file bytes (and remote hashes) when JSON values are unchanged.
                if json_bytes(json.loads(actual.decode('utf-8-sig'))) == json_bytes(json.loads(body)):
                    return actual
            except (ValueError,UnicodeError):
                pass
        raise ValueError(f'existing assignment file values/content changed: {path}; restore from DB into a new location before upload')

    bodies = {
        'input/asins.txt': ('\n'.join(payload['asins'])+'\n').encode(),
        'config/collector.json': json_bytes(payload['config']),
        'compose.yaml': payload['compose'].encode(),
    }
    if hashlib.sha256(bodies['input/asins.txt']).hexdigest() != payload['asins_sha256']:
        raise ValueError('database assignment manifest hash differs')
    bodies = {relative:reuse_existing(relative,body) for relative,body in bodies.items()}
    info = {k: payload[k] for k in ('node_id','assignment_id','target','asins_sha256','excluded_asin_count','database_status','package_size')}
    info.update(count=len(payload['asins']),files={name:hashlib.sha256(body).hexdigest() for name,body in bodies.items()})
    bodies['selection.json'] = reuse_existing('selection.json',json_bytes(info))
    for relative,body in bodies.items():
        path = directory/relative
        if not path.exists():
            atomic_bytes(path,body)
    return directory, {name:hashlib.sha256(body).hexdigest() for name,body in bodies.items()}


def find_ssh_tool(name):
    native = Path(os.environ.get('WINDIR','C:/Windows'))/'System32/OpenSSH'/f'{name}.exe'
    # Keep Windows ssh/ssh-add on the same client implementation for ssh-agent.
    if os.name == 'nt' and native.is_file():
        return str(native)
    found = shutil.which(name)
    if found:
        return found
    candidates = [native,
                  Path('C:/Program Files/Git/usr/bin')/f'{name}.exe']
    for path in candidates:
        if path.is_file():
            return str(path)
    raise ValueError(f'{name} not found; install the Windows OpenSSH Client')


def transfer(payload, directory, hashes, identity_file=None, runner=subprocess.run):
    target = payload['target']
    ssh = find_ssh_tool('ssh')
    endpoint = f"{target['ssh_user']}@{target['server_ip']}"
    options = ['-o','ConnectTimeout=20','-o','ServerAliveInterval=15']
    if identity_file:
        options += ['-i',str(identity_file)]
    ssh_base = [ssh,*options,'-p',str(target['ssh_port']),endpoint]
    final = target['remote_directory']
    staging = final+'.uploading'
    q = shlex.quote
    checks = '\n'.join(f'{digest}  {relative}' for relative,digest in hashes.items())+'\n'
    def check_at(path):
        return f"(cd {q(path)} && printf %s {q(checks)} | sha256sum -c -)"
    # A ready assignment is immutable, including after its collector has started.
    probe = (f"set -eu; command -v sha256sum >/dev/null; "
        f"if test -e {q(final)}; then if {check_at(final)} && test -f {q(final+'/READY.json')}; "
        f"then exit 42; else exit 1; fi; fi; "
        f"mkdir -p -- {q(staging+'/input')} {q(staging+'/config')} {q(staging+'/data')}")
    receipt = json.dumps({'node_id':payload['node_id'],'assignment_id':payload['assignment_id'],
                         'count':len(payload['asins']),'files':hashes},separators=(',',':'))+'\n'
    # Publish only after remote hashes pass. No remote container is started here.
    finalize = (f"{check_at(staging)}; "
        f"chmod 0755 {q(staging)} {q(staging+'/input')} {q(staging+'/config')} {q(staging+'/data')}; "
        f"chmod 0644 {' '.join(q(staging+'/'+name) for name in FILES)}; "
        f"if test \"$(id -u)\" = 0; then chown 10001:10001 {q(staging+'/data')}; "
        f"elif test \"$(stat -c %u {q(staging+'/data')})\" != 10001; then "
        f"sudo -n chown 10001:10001 {q(staging+'/data')}; fi; "
        f"printf %s {q(receipt)} > {q(staging+'/READY.json')}; "
        f"test ! -e {q(final)}; mv -T -- {q(staging)} {q(final)}")
    command = (probe+'; '+f"tar -xf - --no-same-owner --no-same-permissions -C {q(staging)}; "+finalize)
    # A single SSH session receives a tar stream, checks it and publishes it.
    # SSH handles authentication through the local terminal; no password is stored.
    with tempfile.TemporaryFile(dir=directory) as stream:
        with tarfile.open(fileobj=stream,mode='w') as bundle:
            for relative in FILES:
                bundle.add(directory/relative,arcname=relative,recursive=False)
        stream.seek(0)
        result = runner([*ssh_base,command],stdin=stream,check=False)
    if result.returncode not in (0,42):
        raise RuntimeError(f'SSH upload failed (exit {result.returncode}); assignment stays reserved; retry with the same assignment ID')
    return 'already_uploaded' if result.returncode == 42 else 'uploaded'


def parser():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--count',type=int,default=1000)
    p.add_argument('--server',default='47.111.159.50')
    p.add_argument('--user',default='root')
    p.add_argument('--port',type=int,default=22)
    p.add_argument('--remote-root',default='/srv/collector')
    p.add_argument('--node-id',default='aliyun01')
    p.add_argument('--assignment-id')
    p.add_argument('--identity-file',type=Path)
    p.add_argument('--project-root',type=Path,default=ROOT.parent)
    p.add_argument('--export-only',action='store_true',help='reserve and prepare files without SSH')
    p.add_argument('--allow-retries',action='store_true',help='include pending ASINs with history; retain all previous attempts')
    p.add_argument('--reuse-stopped-local-selection',action='store_true',
        help='allow pending DB rows from the latest local selection only after verifying its stopped/closed state')
    p.add_argument('--release',action='store_true')
    p.add_argument('--confirm-server-stopped',action='store_true')
    p.add_argument('--migrate-only',action='store_true')
    return p


def main():
    args = parser().parse_args()
    if args.count < 1 or not 1 <= args.port <= 65535:
        raise ValueError('count must be positive and SSH port must be 1..65535')
    args.server = str(ipaddress.IPv4Address(args.server))
    if not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_-]*',args.user):
        raise ValueError('invalid SSH user')
    if args.assignment_id is None:
        if args.release:
            raise ValueError('--release requires --assignment-id')
        args.assignment_id = 'server_'+dt.datetime.now().strftime('%Y%m%d_%H%M%S')+'_'+uuid.uuid4().hex[:6]
    for value in (args.node_id,args.assignment_id):
        if not re.fullmatch(r'[A-Za-z0-9_-]{1,64}',value):
            raise ValueError('node/assignment IDs must be 1..64 letters, digits, underscore or hyphen')
    if not re.fullmatch(r'[a-z0-9][a-z0-9_-]{0,63}',args.assignment_id):
        raise ValueError('assignment-id must also be a lowercase Docker Compose project name')
    if (not re.fullmatch(r'/[A-Za-z0-9_./-]+',args.remote_root)
            or '..' in PurePosixPath(args.remote_root).parts or args.remote_root.rstrip('/') == ''):
        raise ValueError('remote-root must be an absolute Linux path without spaces or ..')
    if args.identity_file and not args.identity_file.is_file():
        raise ValueError('identity file not found')
    if args.release and not args.confirm_server_stopped:
        raise ValueError('stop the remote collector first, then pass --confirm-server-stopped to release its remaining reservation')
    if not (args.export_only or args.release or args.migrate_only):
        find_ssh_tool('ssh')
    sys.path.insert(0,str(args.project_root.resolve()/'task2_page_collection/scrapy/amazon_pages'))
    from amazon_pages.utils.stage2_db import connect
    with connect(options='-c statement_timeout=60000') as conn:
        changed = migrate(conn)
    if args.migrate_only:
        print(json.dumps({'migration_applied':changed,'reserved':0})); return
    if args.release:
        with connect(options='-c statement_timeout=60000') as conn:
            released = release(conn,args.node_id,args.assignment_id)
        print(json.dumps({'released':released,'node_id':args.node_id,'assignment_id':args.assignment_id})); return
    remote = f"{args.remote_root.rstrip('/')}/{args.node_id}/{args.assignment_id}"
    config = json.loads((ROOT/'config/collector.json').read_text('utf-8-sig'))
    config.update(node_id=args.node_id,assignment_id=args.assignment_id,max_products=args.count,package_size=200)
    if args.allow_retries:
        config.update(amazoncaptcha=False)
    compose = (ROOT/'compose.yaml').read_text('utf-8-sig')
    # The tested image is loaded separately. A dispatch must not depend on build context files.
    compose = compose.replace('    build:\n      context: .\n','')
    print(f'Assignment: {args.assignment_id}',flush=True)
    with connect(options='-c statement_timeout=60000') as conn:
        payload,created = reserve(conn,node_id=args.node_id,assignment_id=args.assignment_id,count=args.count,
            server_ip=args.server,ssh_user=args.user,ssh_port=args.port,remote_directory=remote,
            config=config,compose_text=compose,excluded=latest_exclusions(args.project_root.resolve(),args.reuse_stopped_local_selection),
            allow_retries=args.allow_retries)
    directory,hashes = materialize(payload)
    report = dict(node_id=args.node_id,assignment_id=args.assignment_id,count=len(payload['asins']),
        local_directory=str(directory),remote_directory=remote,server=args.server,reservation_created=created,
        database_status='assigned_remote',asins_sha256=payload['asins_sha256'],uploaded=False,
        reused_stopped_local_selection=args.reuse_stopped_local_selection)
    atomic_json(directory/'dispatch.json',report)
    print(f'Reserved {len(payload["asins"])} ASINs; files: {directory}',flush=True)
    if not args.export_only:
        try:
            with connect(options='-c default_transaction_read_only=on -c statement_timeout=60000') as conn:
                require_reserved(conn,payload)
            result = transfer(payload,directory,hashes,args.identity_file)
            with connect(options='-c statement_timeout=60000') as conn:
                require_reserved(conn,payload)
                conn.execute('UPDATE crawl.remote_assignments SET uploaded_at=coalesce(uploaded_at,now()) '
                    'WHERE node_id=%s AND assignment_id=%s',(args.node_id,args.assignment_id))
            report.update(uploaded=True,transfer=result)
        except Exception as exc:
            report.update(error=str(exc))
            atomic_json(directory/'dispatch.json',report)
            print(f'Retry with the SAME --assignment-id {args.assignment_id}; the database reservation is retained.',file=sys.stderr)
            raise
    atomic_json(directory/'dispatch.json',report)
    command = f'cd {shlex.quote(remote)} && sudo docker compose -p {args.assignment_id} run --rm collector check --config /app/config/collector.json'
    report['server_check_command'] = command
    report['server_start_command'] = f'cd {shlex.quote(remote)} && sudo docker compose -p {args.assignment_id} up -d collector'
    atomic_json(directory/'dispatch.json',report)
    print(json.dumps(report,ensure_ascii=True))


if __name__ == '__main__':
    try:
        main()
    except (ValueError,RuntimeError) as exc:
        print(f'ERROR: {exc}',file=sys.stderr)
        raise SystemExit(1)
