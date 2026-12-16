"""Fingerprint the Windows candidate without committing, switching branches or collecting."""
import datetime
import hashlib
from importlib import metadata
import json
from pathlib import Path
import subprocess
import sys

ROOT=Path(__file__).resolve().parents[2]
TASK=ROOT/'task2'


def git(*args):
    return subprocess.run(['git',*args],cwd=ROOT,check=True,stdout=subprocess.PIPE,
        text=True,encoding='utf-8',creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0)).stdout.strip()


def main():
    packages={dist.metadata['Name']:dist.version for dist in metadata.distributions()}
    lock=TASK/'scrapy/requirements.windows-candidate.lock.txt'
    lock.write_text('# Windows candidate environment; Python '+sys.version.split()[0]+'.\n'
        '# Linux deployment must resolve and validate its own environment.\n'
        +'\n'.join(f'{name}=={version}' for name,version in sorted(packages.items(),key=lambda p:p[0].lower()))+'\n',encoding='utf-8')
    paths=set()
    for directory in (TASK/'scrapy/amazon_pages',TASK/'tests'):
        paths.update(directory.rglob('*.py'))
    for pattern in ('*.ps1','*.cmd','*.sh'):
        paths.update(TASK.glob(pattern))
    paths.update((TASK/'scrapy').glob('requirements*.txt'))
    paths.update((TASK/'sql').glob('*.sql'))
    for directory in (TASK/'deploy/windows',TASK/'deploy/linux'):
        for pattern in ('*.py','*.ps1','*.sh','*.json'):
            paths.update(p for p in directory.glob(pattern) if '.local.' not in p.name)
    for p in (TASK/'scrapy/config').glob('*.json'):
        if '.local.' not in p.name:
            paths.add(p)
    paths.add(TASK/'scrapy/amazon_pages/scrapy.cfg')
    entries={p.relative_to(ROOT).as_posix():hashlib.sha256(p.read_bytes()).hexdigest()
             for p in sorted(paths) if p.is_file()}
    payload='\n'.join(f'{path}\0{digest}' for path,digest in sorted(entries.items())).encode('utf-8')
    sys.path.insert(0,str(TASK/'scrapy/amazon_pages'))
    from amazon_pages import settings
    safe_keys=('DOWNLOAD_TIMEOUT','HW1_BROWSER_COMMAND_TIMEOUT','HW1_BROWSER_SCRIPT_TIMEOUT',
        'HW1_ATOMIC_WRITE_VERSION','HW1_BROWSER_PAGE_LOAD_STRATEGY','HW1_CHROME_BINARY','HW1_CHROMEDRIVER',
        'LOG_VERSIONS')
    report={'created_at':datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).isoformat(),
        'candidate':'Windows stability-test candidate; user has not committed/frozen it yet',
        'git_branch':git('branch','--show-current'),'base_commit':git('rev-parse','HEAD'),
        'working_tree_has_changes':bool(git('status','--porcelain')),
        'source_tree_sha256':hashlib.sha256(payload).hexdigest(),'file_count':len(entries),
        'files':entries,'python':sys.version,'platform':sys.platform,'packages':packages,
        'effective_safe_settings':{key:getattr(settings,key,None) for key in safe_keys},
        'excluded':'credentials/.env, local override contents, profiles, database, output data, logs',
        'required_untracked_runtime_files':[p for p in git('ls-files','--others','--exclude-standard',
            'task2_page_collection/scrapy/amazon_pages').splitlines() if p.endswith('.py')],
        'verification':json.loads((TASK/'output/pipeline_validation/latest.json').read_text('utf-8')),
        'production_read_only_preflight':str(TASK/'output/stability_review/preflight.json'),
        'website_requests':0,'production_database_writes':0}
    target=TASK/'reports/2026-10-26_windows_candidate_manifest.json'
    target.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({'manifest':str(target),'source_tree_sha256':report['source_tree_sha256'],
        'files':len(entries),'branch':report['git_branch'],'untracked_runtime':report['required_untracked_runtime_files']},ensure_ascii=True))


if __name__=='__main__':main()
