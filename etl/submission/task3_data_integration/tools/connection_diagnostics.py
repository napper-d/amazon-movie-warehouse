"""Bounded, local-only connection evidence. Never records DSNs or credentials."""
from concurrent.futures import ThreadPoolExecutor
import datetime as dt
import json
import os
from pathlib import Path
import select
import socket
import struct
import subprocess
import sys
import time


def protocol_probe(address, port, timeout=2):
    """Separate TCP establishment from PostgreSQL's pre-authentication response."""
    result = {'address': address, 'port': port, 'tcp': 'not_started',
              'postgres_ssl_request': 'not_started'}
    started = time.monotonic()
    try:
        with socket.create_connection((address, port), timeout=timeout) as stream:
            result.update(tcp='connected', tcp_seconds=round(time.monotonic() - started, 4))
            stream.settimeout(timeout)
            stream.sendall(struct.pack('!II', 8, 80877103))
            reply = stream.recv(1)
            result['postgres_ssl_request'] = {
                b'N': 'responded_ssl_unavailable', b'S': 'responded_ssl_available',
                b'': 'closed', b'E': 'server_error_response',
            }.get(reply, 'unexpected_response')
    except OSError as error:
        result.update(error_type=type(error).__name__, winerror=getattr(error, 'winerror', None))
        key = 'tcp' if result['tcp'] != 'connected' else 'postgres_ssl_request'
        result[key] = 'timeout' if isinstance(error, TimeoutError) else 'failed'
    result['total_seconds'] = round(time.monotonic() - started, 4)
    return result


def libpq_probe(conninfo, address, port, timeout=3):
    """Capture libpq state transitions without logging wire traffic or passwords."""
    import psycopg
    from psycopg import pq
    from psycopg.conninfo import make_conninfo
    started = time.monotonic()
    result = {'address': address, 'port': port, 'states': [], 'outcome': 'not_started'}
    connection = None

    def observe():
        state = pq.ConnStatus(connection.status).name
        if not result['states'] or result['states'][-1]['state'] != state:
            result['states'].append({'state': state, 'seconds': round(time.monotonic() - started, 4)})

    try:
        # Retain host for certificate/password-file semantics; fix only transport address.
        info = make_conninfo(conninfo, hostaddr=address, port=port, connect_timeout=timeout,
                             application_name='task3_connection_diagnosis',
                             options='-c default_transaction_read_only=on -c statement_timeout=3000')
        connection = pq.PGconn.connect_start(info.encode())
        observe()
        deadline = started + timeout
        while True:
            status = pq.PollingStatus(connection.connect_poll())
            observe()
            if status == pq.PollingStatus.OK:
                result.update(outcome='authenticated', backend_pid=connection.backend_pid)
                break
            if status == pq.PollingStatus.FAILED:
                result['outcome'] = 'failed'
                # Classify a few known errors without retaining the raw server text.
                message = connection.error_message.decode('utf-8', errors='replace').lower()
                known = ('password authentication failed', 'no pg_hba.conf entry',
                         'too many clients', 'connection refused', 'server closed',
                         'database system is starting up', 'could not fork')
                result['error_category'] = next((v for v in known if v in message), 'other')
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                result['outcome'] = 'timeout'
                break
            fd = connection.socket
            readers = [fd] if status == pq.PollingStatus.READING else []
            writers = [fd] if status == pq.PollingStatus.WRITING else []
            if readers or writers:
                select.select(readers, writers, [], min(remaining, 0.1))
    except (OSError, psycopg.Error, ValueError) as error:
        result.update(outcome='probe_error', error_type=type(error).__name__)
    finally:
        if connection is not None:
            connection.finish()
    result['total_seconds'] = round(time.monotonic() - started, 4)
    return result


def system_snapshot():
    import psutil
    memory = psutil.virtual_memory()
    processes = []
    # Query expensive process attributes only for PostgreSQL and Java processes.
    for process in psutil.process_iter(['pid', 'name']):
        try:
            info = process.info
            if (info['name'] or '').lower() not in ('postgres.exe', 'java.exe', 'javaw.exe'):
                continue
            processes.append(dict(pid=info['pid'], ppid=process.ppid(), name=info['name'],
                                  rss_bytes=process.memory_info().rss,
                                  threads=process.num_threads()))
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return dict(available_memory_bytes=memory.available, total_memory_bytes=memory.total,
                processes=processes)


def capture(conninfo, work, attempt, elapsed_seconds, event='connection_failure'):
    """Called on first and final connection failures; probes run concurrently."""
    import psycopg
    from psycopg import pq
    from psycopg.conninfo import conninfo_to_dict
    work = Path(work)
    params = conninfo_to_dict(conninfo)
    host = params.get('host', 'localhost')
    hostaddr = params.get('hostaddr', '')
    port = int(params.get('port', 5432))
    record = dict(at=dt.datetime.now(dt.timezone.utc).isoformat(), event=event,
                  pid=os.getpid(), attempt=attempt, failed_attempt_seconds=round(elapsed_seconds, 4),
                  psycopg_version=psycopg.__version__, libpq_version=pq.version(),
                  implementation=pq.__impl__, host=host, hostaddr=hostaddr or None, port=port)

    def save(phase):
        with (work / 'connection_diagnostics.jsonl').open('a', encoding='utf-8') as out:
            out.write(json.dumps(dict(record, phase=phase), ensure_ascii=False) + '\n')

    for filename in ('current.json', 'latest.json'):
        try:
            source = json.loads((work / filename).read_text(encoding='utf-8'))
            record[filename] = {key: source[key] for key in ('batch', 'previous', 'expected', 'committed_at')
                                if key in source}
        except (OSError, ValueError):
            pass
    save('started')
    if host in ('localhost', '127.0.0.1', '::1') and hostaddr in ('', '127.0.0.1', '::1'):
        addresses = [hostaddr] if hostaddr else (['::1', '127.0.0.1'] if host == 'localhost' else [host])
        def probe_endpoint(address):
            return protocol_probe(address, port), libpq_probe(conninfo, address, port)

        # At most two diagnostic connections at once; do not create a connection burst.
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(probe_endpoint, addresses))
            record['protocol_probes'] = [value[0] for value in results]
            record['libpq_probes'] = [value[1] for value in results]
            record['max_parallel_diagnostic_connections'] = len(addresses)
    else:
        record['probe_skipped'] = 'only_single_local_loopback_endpoints_are_probed'
    save('protocol_complete')
    try:
        record['system'] = system_snapshot()
    except Exception as error:
        record['system_error_type'] = type(error).__name__
    save('complete')
    return record


def capture_bounded(mode, work, attempt, elapsed_seconds):
    """A blocked OS/library diagnostic must not hang the ETL recovery path."""
    arguments = [sys.executable, str(Path(__file__).resolve()), '--mode', mode,
                 '--work', str(work), '--attempt', str(attempt), '--elapsed', str(elapsed_seconds)]
    flags = subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0
    result = subprocess.run(arguments, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, timeout=12, creationflags=flags)
    if result.returncode:
        raise RuntimeError('Connection diagnostic subprocess failed; inspect partial evidence')


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--mode', choices=('postgres', 'sandbox'), required=True)
    parser.add_argument('--work', type=Path, required=True)
    parser.add_argument('--attempt', type=int, default=0)
    parser.add_argument('--elapsed', type=float, default=0)
    args = parser.parse_args()
    if args.mode == 'postgres':
        import staging  # Establish the existing task2 package path and private settings loader.
        from amazon_pages import settings
        from amazon_pages.utils.db import build_dsn
        info = build_dsn(vars(settings))
    else:
        from psycopg.conninfo import make_conninfo
        target = json.loads((args.work / 'target.json').read_text(encoding='utf-8'))
        if target['dbname'] != 'task3_pilot' or target['port'] == 5432 or target['host'] != '127.0.0.1':
            raise ValueError('Diagnostic target must be the separate local pilot database')
        info = make_conninfo(**target)
    capture(info, args.work, args.attempt, args.elapsed,
            event='connection_failure' if args.attempt else 'diagnostic_baseline')
