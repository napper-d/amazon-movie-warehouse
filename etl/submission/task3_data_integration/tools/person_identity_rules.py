"""Shared versioned rule for demo, incremental ETL and end-to-end v2 runs."""
import re
import unicodedata

VERSION = 'person-cross-work-unique-nconst-v2-no-component-veto'
ORG = re.compile(r'\b(multimedia|productions?|studios?|entertainment|company|various|unknown|cartoon)\b', re.I)
VALID = {'matched_supporting_evidence', 'matched_title_unique'}


def norm(value):
    value = unicodedata.normalize('NFKC', str(value or '')).casefold()
    return re.sub(r'[^\w]', '', re.sub(r'\s*\([ivx]+\)\s*$', '', value))


def identity(credit, product, assertions):
    field = 'directors' if credit['role'] == 'director' else 'actors'
    matches = [a for a in assertions if a['field_name'] == field
               and norm(a.get('normalized_value')) == norm(credit['name']) and a.get('nconst')]
    return dict(name=credit['name'], name_ids=sorted({a['nconst'] for a in matches}),
                eligible=product.get('enrichment_status') in VALID and not product.get('enrichment_warnings')
                and not ORG.search(credit['name']),
                assertions=sorted({a['assertion_id'] for a in matches}))


def upgrade(raw, cluster, features, left, right):
    old = cluster or raw
    if raw != 'review' or cluster:
        return old, '保留原判定；不覆盖簇级复核'
    if features.get('same_proposed_work') or (features.get('name_jaro') or 0) < .97 or features.get('family_equal') == 0:
        return old, '不满足新增跨作品姓名条件'
    if not left['eligible'] or not right['eligible']:
        return old, '上游匹配警告、状态或组织署名不满足要求'
    if len(left['name_ids']) != 1 or len(right['name_ids']) != 1:
        return old, '人物标识缺失或对应不唯一'
    if left['name_ids'] != right['name_ids']:
        return old, '人物标识不同，保留原判定'
    return 'suggest_merge', '跨作品姓名高度一致，双方角色署名唯一对应同一IMDb人物标识，且无上游匹配警告'
