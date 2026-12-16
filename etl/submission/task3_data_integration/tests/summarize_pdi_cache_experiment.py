"""Summarize native PDI timings without omitting cache preparation cost."""
from pathlib import Path
import json
import re
from datetime import datetime
import statistics

TASK = Path(__file__).resolve().parents[1]
WORK = TASK / 'output/pdi_parse_cache1000_20261101'


def main():
    report = json.loads((WORK / 'verification.json').read_text(encoding='utf-8'))
    logs = sorted(WORK.glob('kitchen_*.log'))
    raw = logs[-1].read_bytes()
    content = raw.decode('utf-16' if raw.startswith(b'\xff\xfe') else 'utf-8', errors='replace')
    entries = []
    seen = set()
    for line in content.splitlines():
        if ' - pdi_native_parse_cache1000_experiment - ' not in line:
            continue
        # First occurrence is entry start; later completion messages repeat it.
        # Match ASCII entry names even if the localized logger text was lossy.
        match = re.search(r'\[([^]]+)\]', line)
        if match and match[1] not in seen:
            seen.add(match[1])
            entries.append((match[1], datetime.strptime(line[:23], '%Y-%m-%d %H:%M:%S.%f')))
    times = dict(entries)
    cold = (times['warm lookup']-times['cold lookup']).total_seconds()
    warm = (times['baseline 1']-times['warm lookup']).total_seconds()
    measured = {'baseline': [], 'cached': []}
    for (name, begin), (_, end) in zip(entries, entries[1:]):
        if re.fullmatch(r'(baseline|cached) \d+', name):
            lane, batch = name.split()
            measured[lane].append(dict(batch=int(batch),seconds=(end-begin).total_seconds()))
    assert all(len(v)==10 for v in measured.values())
    totals = {k:sum(t['seconds'] for t in v) for k,v in measured.items()}
    native = dict(cold_preparation_seconds=round(cold,3),warm_preparation_seconds=round(warm,3),
        matching_step_seconds=totals,
        cold_total_seconds=round(cold+totals['cached'],3),
        warm_total_seconds=round(warm+totals['cached'],3),
        cold_gain_percent=round(100*(totals['baseline']-cold-totals['cached'])/totals['baseline'],2),
        warm_gain_percent=round(100*(totals['baseline']-warm-totals['cached'])/totals['baseline'],2),
        paired_matching_median_saved_seconds=round(statistics.median(
            next(t['seconds'] for t in measured['baseline'] if t['batch']==b)-
            next(t['seconds'] for t in measured['cached'] if t['batch']==b) for b in range(1,11)),3),
        per_batch_steps=measured)
    report['native_pdi_timings']=native
    (WORK/'verification.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps(native,ensure_ascii=False))


if __name__ == '__main__': main()
