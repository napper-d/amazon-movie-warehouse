#!/bin/sh
# Installs code only. Production data is never acknowledged or reclaimed here.
set -eu
cd "$(dirname "$0")"
node_dir=$1
sha256sum -c SHA256SUMS
python3 - "$node_dir" <<'PY'
import json, os, pathlib, re, subprocess, sys
node = pathlib.Path(sys.argv[1])
if node.is_symlink() or not node.is_dir():
    raise SystemExit('invalid node directory')
jobs = []
selected=set(filter(None,os.environ.get('HW1_ASSIGNMENTS','').split(',')))
for config in sorted(node.glob('*/config/collector.json')):
    root = config.parent.parent
    if selected and root.name not in selected:
        continue
    if root.is_symlink() or root.resolve().parent != node.resolve():
        raise SystemExit('assignment outside selected node')
    c = json.loads(config.read_text('utf-8-sig'))
    a = json.loads((root/'data/assignment.json').read_text('utf-8'))
    if c['assignment_id'] != root.name or not re.fullmatch('[a-z0-9][a-z0-9_-]{0,63}',root.name):
        raise SystemExit('assignment project differs')
    if any(c[k]!=a[k] for k in ('node_id','assignment_id')):
        raise SystemExit('assignment/config mismatch')
    override = root/'compose.override.yaml'
    capability = root/'reclaim-capability.json'
    same_protocol = False
    if capability.exists():
        if capability.is_symlink():
            raise SystemExit('capability marker must be a regular file')
        same_protocol = json.loads(capability.read_text()).get('protocol') == 'verified-local-receipt-v1'
    if override.exists():
        try:
            v = json.loads(override.read_text())
        except ValueError:
            raise SystemExit('custom compose override preserved; cannot install')
        if v.get('x-hw1-resume-update')!=1 and v.get('x-hw1-reclaim-update')!=1:
            raise SystemExit('custom compose override preserved; cannot install')
    running = subprocess.check_output(['docker','compose','-p',root.name,'ps','-q','--status','running','collector'],cwd=root,text=True).strip()
    jobs.append(dict(directory=str(root),running=bool(running),same_protocol=same_protocol))
if selected and {pathlib.Path(j['directory']).name for j in jobs} != selected:
    raise SystemExit('selected assignments not found')
if not jobs:
    raise SystemExit('no initialized assignments found')
pathlib.Path('jobs.json').write_text(json.dumps(jobs,indent=2)+'\n')
PY
release=$(sha256sum SHA256SUMS | cut -c1-12)
image="hw1-filecollector:reclaim-$release"
docker build --pull=false --network=none -f Dockerfile.reclaim -t "$image" .
if [ "${HW1_TEST_SCOPE:-full}" = "compact-history" ]; then
    docker run --rm --network none --entrypoint python \
        -e PYTHONPATH=/app:/app/tests -e FILECOLLECTOR_TEST_ROOT=/tmp/collector-tests -e FILECOLLECTOR_BROWSER_TEST=1 \
        "$image" -m unittest -v \
        test_storage.StorageTests.test_compact_history_keeps_full_evidence_on_disk_and_in_export \
        test_storage.StorageTests.test_pending_metadata_change_cannot_be_hidden_by_rewriting_marker \
        test_storage.StorageTests.test_400_two_packages_resume_without_reexport \
        test_storage.StorageTests.test_saved_snapshot_tampering_blocks_restart \
        test_storage.StorageTests.test_incomplete_is_not_silently_retried \
        test_reclaim.ReclaimTests.test_store_retains_summary_and_full_inventory_is_revalidated_on_demand \
        test_reclaim.ReclaimTests.test_live_reclamation_does_not_cache_full_file_inventory \
        test_reclaim.ReclaimTests.test_receipt_reclaims_both_copies_and_restart_keeps_progress \
        test_receipt_transport.ReceiptTransportTests.test_incremental_transfer_reclaim_repeat_and_lost_cache_detection \
        test_supervisor.RealSupervisorTest.test_real_worker_and_chrome_restart_skip_first_failure
else
    docker run --rm --network none --entrypoint python \
        -e FILECOLLECTOR_TEST_ROOT=/tmp/collector-tests -e FILECOLLECTOR_BROWSER_TEST=1 \
        "$image" -m unittest discover -s tests -v
fi
if [ "${HW1_TEST_ONLY:-0}" = "1" ]; then
    printf '\nTEST_ONLY_PASSED: production containers unchanged\n'
    exit 0
fi
python3 - "$image" <<'PY'
import json, os, pathlib, shutil, subprocess, sys
image = sys.argv[1]
jobs = json.loads(pathlib.Path('jobs.json').read_text())
backup = pathlib.Path('assignment-backups')
backup.mkdir(exist_ok=True)
for job in jobs:
    root = pathlib.Path(job['directory'])
    if job['running']:
        # Stop only the long-lived collector. A concurrent pull can have a
        # one-off `collector reclaim` container in the same Compose project.
        subprocess.run(['docker','stop','--time','900',root.name+'-collector-1'],cwd=root,check=True)
    if (root/'data/STOP').exists():
        raise SystemExit('operator STOP present; preserved')
    folder = backup/root.name
    folder.mkdir(exist_ok=True)
    for name in ('compose.override.yaml','reclaim-capability.json'):
        if (root/name).exists():
            shutil.copyfile(root/name,folder/name)
    override = json.loads((root/'compose.override.yaml').read_text()) if (root/'compose.override.yaml').exists() else {}
    override['x-hw1-reclaim-update'] = 1
    service = override.setdefault('services',{}).setdefault('collector',{})
    service.update(image=image, command=['supervise','--config','/app/config/collector.json','--cooldown-seconds','300'])
    tmp = root/'compose.override.yaml.reclaim-tmp'
    tmp.write_text(json.dumps(override,indent=2)+'\n')
    os.replace(tmp,root/'compose.override.yaml')
    # First migration verifies the legacy payloads. A subsequent code-only update
    # keeps existing ledgers; normal run/download still verifies their bytes.
    action = 'check' if job['same_protocol'] else 'verify'
    print(json.dumps(dict(event='assignment_update_check',directory=str(root),action=action)),flush=True)
    subprocess.run(['docker','compose','-p',root.name,'run','--rm','--no-deps','-T','collector',
                    action,'--config','/app/config/collector.json'],cwd=root,check=True)
    tmp = root/'reclaim-capability.json.tmp'
    tmp.write_text(json.dumps({'protocol':'verified-local-receipt-v1','image':image})+'\n')
    os.replace(tmp,root/'reclaim-capability.json')
    start_stopped = os.environ.get('HW1_START_STOPPED') == '1'
    if start_stopped and not job['running']:
        incomplete=any(p.is_dir() and not (p/'COMPLETE.json').exists() for p in (root/'data/captures').iterdir())
        if incomplete:
            subprocess.run(['docker','compose','-p',root.name,'run','--rm','--no-deps','-T','collector','recover','--config','/app/config/collector.json'],cwd=root,check=True)
        subprocess.run(['docker','compose','-p',root.name,'run','--rm','--no-deps','-T','collector','resume','--config','/app/config/collector.json'],cwd=root,check=True)
    if job['running'] or start_stopped:
        subprocess.run(['docker','compose','-p',root.name,'up','-d','--no-deps','collector'],cwd=root,check=True)
    print(json.dumps(dict(event='reclaim_update_installed',directory=str(root),image=image,
                          restarted=job['running'],production_receipts_submitted=0)),flush=True)
# Future assignments use the updated default image as well.
subprocess.run(['docker','tag',image,'hw1-filecollector:local'],check=True)
pathlib.Path('INSTALLED.json').write_text(json.dumps({'image':image,'jobs':jobs},indent=2)+'\n')
PY
