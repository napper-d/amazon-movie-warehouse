#!/bin/sh
# Executed from the verified update bundle. Existing assignment files stay intact.
set -eu
cd "$(dirname "$0")"
assignment_dir=$1
start=${2:-}
sha256sum -c SHA256SUMS
base=$(docker image inspect hw1-filecollector:local --format '{{.Id}}')
expected=$(cat BASE_IMAGE)
if [ "$base" != "$expected" ]; then
    printf 'Base image differs from the validated release; update not installed.\n' >&2
    exit 1
fi
python3 - "$assignment_dir" <<'PY'
import json, pathlib, sys
root = pathlib.Path(sys.argv[1])
config = json.loads((root/'config/collector.json').read_text())
assignment = json.loads((root/'data/assignment.json').read_text())
for key in ('assignment_id', 'node_id'):
    if config[key] != assignment[key]:
        raise SystemExit('configuration/assignment mismatch')
override = root/'compose.override.yaml'
if override.exists():
    try:
        owned = json.loads(override.read_text()).get('x-hw1-resume-update') == 1
    except ValueError:
        owned = False
    if not owned:
        raise SystemExit('existing custom compose.override.yaml requires review; preserved')
PY
release=$(sha256sum SHA256SUMS | cut -c1-12)
image="hw1-filecollector:cooldown-$release"
docker build --pull=false --network=none -f Dockerfile.resume -t "$image" .
docker run --rm --network none --entrypoint python \
    -e FILECOLLECTOR_TEST_ROOT=/tmp/collector-tests -e FILECOLLECTOR_BROWSER_TEST=1 \
    "$image" -m unittest discover -s tests -v
python3 - "$assignment_dir" "$image" <<'PY'
import json, os, pathlib, shutil, sys
root, image = pathlib.Path(sys.argv[1]), sys.argv[2]
for name in ('compose.override.yaml', 'resume.sh'):
    path = root/name
    if path.exists():
        shutil.copyfile(path, pathlib.Path(name+'.before'))
override = {'x-hw1-resume-update': 1, 'services': {'collector': {'image': image,
            'command': ['supervise', '--config', '/app/config/collector.json', '--cooldown-seconds', '300']}}}
temporary = root/'compose.override.yaml.resume-tmp'
temporary.write_text(json.dumps(override, indent=2)+'\n')
os.replace(temporary, root/'compose.override.yaml')
temporary = root/'resume.sh.tmp'
shutil.copyfile('resume.sh', temporary)
temporary.chmod(0o755)
os.replace(temporary, root/'resume.sh')
pathlib.Path('INSTALLED.json').write_text(json.dumps({'directory':str(root), 'image':image}, indent=2)+'\n')
print(json.dumps({'event':'resume_update_installed', 'directory':str(root), 'image':image}))
PY
if [ "$start" = '--resume' ]; then
    sh "$assignment_dir/resume.sh"
elif [ "$start" = '--restart' ]; then
    cd "$assignment_dir"
    project=$(python3 -c 'import json; print(json.load(open("config/collector.json"))["assignment_id"])')
    docker compose -p "$project" stop collector
    docker compose -p "$project" up -d --no-deps collector
    docker compose -p "$project" ps -a collector
fi
