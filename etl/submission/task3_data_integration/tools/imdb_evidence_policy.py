"""Rank strictly stronger identity evidence and retain low-quality date conflicts."""
import json
import sys
import imdb_library_policy as base
from imdb_pilot_v2 import TASK,first

VERSION='imdb-v4.0-evidence-dominance-date-quality'
OUT=TASK/'output/imdb_pilot1000_v4'
keys=base.keys
credits=base.credits
person_key=base.person_key
load_candidates=base.load_candidates
candidate_info=base.candidate_info


def adjust_candidate(product,candidate):
    support=set(candidate['support'])
    # Never override director/work-year conflicts, or a fuzzy title identity.
    if (candidate['hard_conflicts']==['work_year_after_product_release_year']
        and candidate['retrieval']['kind']=='exact_variant'
        and len(support)>=2 and support & {'director','actor'}):
        candidate['original_hard_conflicts']=list(candidate['hard_conflicts'])
        candidate['hard_conflicts']=[]
        candidate['quality_warnings']=['product_release_date_conflicts_with_supported_work']
        candidate['quality_warning_details']={
            'product_release_date':first(product,'product_release_date'),
            'imdb_start_year':candidate['imdb']['startYear'],
            'support':sorted(support),
            'decision':'retain_source_date_conflict; identity_supported_by_multiple_fields'}


def strict_dominant(candidates):
    winners=[c for c in candidates if len(set(c['support']))>=2
        and set(c['support']) & {'director','actor'}
        and all(set(other['support']) < set(c['support'])
                for other in candidates if other is not c)]
    return winners[0] if len(winners)==1 else None


def decide(product,candidates,local_counts,by_key):
    status,reason,chosen=base.decide(product,candidates,local_counts,by_key)
    if reason=='multiple_candidates_satisfy_clues':
        exact=[c for c in candidates if c['support'] and not c['hard_conflicts']
               and c['retrieval']['kind']=='exact_variant']
        if len(exact)>1:
            dominant=strict_dominant(exact)
            if dominant:
                dominant['selection_evidence']={
                    'rule':'strict_support_set_superset',
                    'selected':dominant['support'],
                    'other_supports':[c['support'] for c in exact if c is not dominant]}
                return 'matched_supporting_evidence','exact_title_stronger_evidence',dominant
    return status,reason,chosen


def summary_info():
    return dict(base.summary_info(),
        retrieval_changed=False,library_selection_changed=False,
        evidence_policy='strict superset of all other supported exact-title candidates; at least two categories including a person',
        date_policy='exact title plus multiple identity clues can retain product date as a quality warning; other identity conflicts remain hard')


def run():
    import imdb_pilot_v2 as engine
    name_cache=base.OUT/'normalized_person_keys.json'
    if name_cache.exists():
        cached=json.loads(name_cache.read_text(encoding='utf-8'))
        expected='nameparser:'+base.PACKAGES['nameparser']+':given-middle-family-suffix-v1'
        if cached['signature']==expected:base.person_lookup.update(cached['keys'])
    engine.main(output_dir=OUT,rule_version=VERSION,adapter=sys.modules[__name__])


if __name__=='__main__':run()
