"""Low-frequency, best-effort Linux memory samples; never control collection."""
import json
import os
from pathlib import Path
import sys
from collector.core.utils.live_capture import atomic_json, now


def process_memory(folder):
    values = {}
    for line in (folder/'status').read_text().splitlines():
        key, _, value = line.partition(':')
        if key in ('VmRSS','VmHWM','VmSwap'):
            values[key] = int(value.split()[0])*1024
    rollup = folder/'smaps_rollup'
    if rollup.exists():
        for line in rollup.read_text().splitlines():
            if line.startswith('Pss:'): values['Pss'] = int(line.split()[1])*1024
    return values


def sample(root, stage, completed):
    if os.name != 'posix': return
    try:
        own = Path('/proc/self')
        result = {'at':now(),'stage':stage,'completed':completed,'pid':os.getpid(),
                  'python':process_memory(own),'browser_count':0,'browser_pss_bytes':0}
        session = os.getsid(0)
        for folder in Path('/proc').iterdir():
            if not folder.name.isdigit(): continue
            try:
                stat = (folder/'stat').read_text().rsplit(')',1)[1].split()
                if int(stat[3]) != session or (folder/'comm').read_text().strip() not in ('chromium','chrome','chromedriver'): continue
                mem = process_memory(folder)
                result['browser_count'] += 1
                result['browser_pss_bytes'] += mem.get('Pss',0)
            except (OSError,ValueError,IndexError): continue
        for line in (own/'cgroup').read_text().splitlines():
            hierarchy, controllers, path = line.split(':',2)
            if hierarchy=='0':
                base=Path('/sys/fs/cgroup')/path.lstrip('/')
                result['cgroup']={name:(base/name).read_text().strip() for name in
                    ('memory.current','memory.max','memory.swap.current','memory.events') if (base/name).exists()}
            elif 'memory' in controllers.split(','):
                base=Path('/sys/fs/cgroup/memory')/path.lstrip('/')
                result['cgroup']={name:(base/name).read_text().strip() for name in
                    ('memory.usage_in_bytes','memory.limit_in_bytes','memory.max_usage_in_bytes','memory.failcnt') if (base/name).exists()}
        root=Path(root)
        with (root/'memory-samples.jsonl').open('a',encoding='utf-8') as stream:
            stream.write(json.dumps(result)+'\n')
        atomic_json(root/'memory.latest.json',result)
    except (OSError,ValueError,IndexError):
        print(json.dumps({'event':'memory_sample_unavailable','stage':stage}),file=sys.stderr,flush=True)
