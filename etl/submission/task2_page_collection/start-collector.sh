#!/usr/bin/env bash
# One control entry for an already deployed Ubuntu/Debian host.
set -euo pipefail
task2_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
python_exe="$task2_dir/scrapy/.venv/bin/python"
if [[ ! -x "$python_exe" ]]; then
    echo 'Missing Linux project venv; deploy dependencies first.' >&2
    exit 1
fi
action="${1:-start}"
if [[ $# -gt 0 ]]; then shift; fi
export PYTHONPATH="$task2_dir/scrapy/amazon_pages"
export PYTHONIOENCODING=utf-8
exec "$python_exe" -u -m amazon_pages.utils.service_runtime "$action" "$@"
