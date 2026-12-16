"""Include PDI routing overhead in the fixed-1000 retrieval comparison."""
from pathlib import Path
from datetime import datetime
import json
import re
import statistics

TASK=Path(__file__).resolve().parents[1]
WORK=TASK/'output/retrieval_opt1000_20261101'


def main():
    report=json.loads((WORK/'verification.json').read_text(encoding='utf-8'))
    log=next(WORK.glob('kitchen_*.log')).read_bytes()
    text=log.decode('utf-16' if log.startswith(b'\xff\xfe') else 'utf-8',errors='replace')
    entries=[];seen=set()
    for line in text.splitlines():
        if ' - retrieval_optimization_1000_test - ' not in line:continue
        m=re.search(r'\[([^]]+)\]',line)
        if m and m[1] not in seen:
            seen.add(m[1]);entries.append((m[1],datetime.strptime(line[:23],'%Y-%m-%d %H:%M:%S.%f')))
    spans={a:(end-start).total_seconds() for (a,start),(_,end) in zip(entries,entries[1:])}
    routing={b:spans['prepare '+str(b)]+spans['partition '+str(b)] for b in range(1,11)}
    result=dict(native_metadata_and_filter_seconds=sum(routing.values()),per_batch_routing=routing)
    base=sum(spans['baseline '+str(b)] for b in range(1,11))
    result['baseline_seconds']=base
    for lane in ['filter','exact_first']:
        matching=sum(spans[lane+' '+str(b)] for b in range(1,11))
        total=matching+result['native_metadata_and_filter_seconds']
        result[lane]=dict(matching_seconds=matching,total_seconds=total,
            gain_percent=100*(base-total)/base,
            paired_median_saved_seconds=statistics.median(spans['baseline '+str(b)]-
                spans[lane+' '+str(b)]-routing[b] for b in range(1,11)))
    for lane in ['filter','exact_first']:
        result[lane]['filtered_rows']=sum(t['execution']['filtered'] for t in report[lane]['per_batch'])
        result[lane]['fast_accepted']=sum(t['execution']['fast_accepted'] for t in report[lane]['per_batch'])
    report['native_pdi_timings']=result
    (WORK/'verification.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps(result,ensure_ascii=False))


if __name__=='__main__':main()
