"""A duplicate product title is not evidence of different movie identities."""
from imdb_pilot_v2 import decide as previous_decide


def decide(p,candidates,local_counts,by_key):
    # Keep the real product counts as evidence; simply stop treating them as a veto.
    status,reason,chosen=previous_decide(p,candidates,local_counts,by_key)
    if status=='matched_title_unique':
        return status,'unique_imdb_title_product_duplicates_allowed',chosen
    if status=='unidentified' and len(candidates)==1:
        candidate=candidates[0]
        if not candidate['hard_conflicts'] and not candidate.get('article_collision',False):
            if any(len(by_key[k])==1 for k in candidate['matched_title_keys']):
                return 'matched_title_unique','unique_imdb_title_product_duplicates_allowed',candidate
    return status,reason,chosen


def summary_info():
    return dict(product_title_duplicates_used_as_veto=False)
