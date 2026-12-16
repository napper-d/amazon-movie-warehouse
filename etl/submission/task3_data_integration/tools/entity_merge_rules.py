"""Bounded recordlinkage comparisons sharing the accepted demo's decision functions."""
import numpy as np
import pandas as pd
import recordlinkage as rl
import recordlinkage_demo as base
from run_enriched_recordlinkage_demo import movie_guard, person_guard, RULE_VERSION
from collection_membership import inspect as collection_info


def movie_decision(a, b, f):
    na, nb = base.numbers(base.title_key(a['title'])), base.numbers(base.title_key(b['title']))
    special = any(p['content_class'] in {'series','collection','concert_or_other'} or collection_info(p) for p in (a,b))
    runtime_conflict = a['runtime'] is not None and b['runtime'] is not None and abs(a['runtime']-b['runtime']) > max(15,.15*min(a['runtime'],b['runtime']))
    high = f['title_jaro'] >= .94 and f['title_edit'] >= .78
    support = (f['director_shared'] or 0)>=1 and ((f['actor_shared'] or 0)>=1 or (f['runtime_similarity'] or 0)>=.9)
    if special:
        d,r='review','特殊作品形态单独复核，不作为普通电影直接合并'
    elif na != nb and bool(na or nb):
        d,r='do_not_merge','标题数字不同，可能为续集或不同作品，当前不建议合并'
    elif runtime_conflict:
        d,r='review','片长差异较大，先核实作品与版本'
    elif high and support:
        d,r='suggest_merge','标题接近、导演相同，且有演员或片长支持'
    elif f['title_jaro']>=.88:
        d,r='review','标题接近，但独立身份依据不足或未达演示阈值'
    else:
        d,r='do_not_merge','标题依据不足，不因导演相同而合并作品'
    return movie_guard(a,b,f,d,r)


def movie_compare(products,pairs):
    records=[]
    for p in products.values():
        records.append(dict(id=p['asin'],title=base.title_key(p['title']),
                            directors=tuple(sorted(set(map(base.key,p['directors'])))),
                            actors=tuple(sorted(set(map(base.key,p['actors'])))),
                            runtime=p['runtime'] if p['runtime'] is not None else np.nan,
                            year=p['year'] if p['year'] is not None else np.nan))
    df=pd.DataFrame(records).set_index('id')
    comp=rl.Compare(n_jobs=1)
    comp.string('title','title',method='jarowinkler',missing_value=np.nan,label='title_jaro')
    comp.string('title','title',method='levenshtein',missing_value=np.nan,label='title_edit')
    comp.compare_vectorized(base.overlap,'directors','directors',label='director_shared')
    comp.compare_vectorized(base.overlap,'actors','actors',label='actor_shared')
    comp.numeric('runtime','runtime',method='linear',offset=5,scale=30,missing_value=np.nan,label='runtime_similarity')
    comp.numeric('year','year',method='linear',offset=0,scale=2,missing_value=np.nan,label='year_similarity')
    return comp.compute(pd.MultiIndex.from_tuples(pairs),df)


def credit_rows(p,work=None):
    seen=set()
    for role,field in [('director','directors'),('actor','actors')]:
        for ordinal,name in enumerate(p[field],1):
            rid=p['asin']+'|'+role+'|'+base.key(name)
            if rid in seen: continue
            seen.add(rid);n=base.HumanName(name)
            yield dict(cid=rid,asin=p['asin'],name=name,name_key=base.key(name),
                       given=base.key(n.first) or None,family=base.key(n.last) or None,
                       role=role,ordinal=ordinal,proposed_work=work or p['asin'])


def person_compare(credits,pairs):
    df=pd.DataFrame([dict(id=c['cid'],name=c['name_key'],given=c['given'],family=c['family'],
                         role=c['role'],asin=c['asin'],proposed_work=c['proposed_work']) for c in credits.values()]).set_index('id')
    comp=rl.Compare(n_jobs=1)
    comp.string('name','name',method='jarowinkler',missing_value=np.nan,label='name_jaro')
    comp.string('given','given',method='jarowinkler',missing_value=np.nan,label='given_similarity')
    for field,label in [('family','family_equal'),('role','role_equal'),('asin','same_product'),('proposed_work','same_proposed_work')]:
        comp.exact(field,field,missing_value=np.nan if field=='family' else 0,label=label)
    return comp.compute(pd.MultiIndex.from_tuples(pairs),df)


def person_decision(a,b,ca,cb,f):
    if f['name_jaro']<.85 and not f['same_product']: return 'not_displayed','low_name_similarity'
    if f['family_equal']==0:
        d,r='do_not_merge','姓氏不同，不因名字接近直接合并'
    elif f['name_jaro']>=.97 and f['same_proposed_work']:
        d,r='suggest_merge','姓名吻合且属于同商品或同一建议作品；跨商品决定依赖电影建议，尚待核实'
    else:
        d,r='review','仅同名或近似名，作品/身份上下文不足'
    return person_guard(a,b,ca['name'],cb['name'],f,d,r)
