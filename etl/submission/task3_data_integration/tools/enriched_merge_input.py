"""Original values plus committed enrichment, with the frozen demo's normalization."""
from prepare_enriched_merge_demo import raw_names,people_names,identity_flags


def adapt(p,result,effective):
    original=dict(work_title=[p.get('normalized_title') or p.get('raw_title')],
                  directors=raw_names(p,['directors']),actors=raw_names(p,['actors','starring']),
                  runtime_minutes=[p['runtime_minutes']] if p.get('runtime_minutes') is not None else [],
                  work_release_year=[p['source_release_year']] if p.get('source_release_year') is not None else [])
    fields,lineage={},{}
    for field in ('work_title','directors','actors','runtime_minutes','work_release_year','original_title','imdb_title_type'):
        value=effective['effective_fields'].get(field,{})
        values=value.get('values',[]);source=value.get('selected_source')
        if source!='imdb_rule_match' and original.get(field): values,source=original[field],'amazon_existing'
        elif not values: values,source=original.get(field,[]),'amazon_existing' if original.get(field) else 'missing'
        if field in ('directors','actors'): values=people_names(values)
        fields[field]=values
        lineage[field]=dict(selected_source=source,selected_assertion_ids=value.get('selected_assertion_ids',[]),
                            imdb_alternative_assertions=value.get('imdb_alternative_assertions',[]),
                            match_method=result['status'] if source=='imdb_rule_match' else None,
                            evidence_id=p['evidence_id'] if source=='amazon_existing' else None)
    def first(field): return fields[field][0] if fields[field] else None
    title=p.get('raw_title') or p.get('normalized_title') or first('work_title') or ''
    return dict(seq=p['seq'],asin=p['asin'],raw_title=title,title=first('work_title') or title,
                directors=fields['directors'],actors=fields['actors'],
                runtime=float(first('runtime_minutes')) if first('runtime_minutes') is not None else None,
                year=int(first('work_release_year')) if first('work_release_year') is not None else None,
                page_status=p['page_status'],content_class=p['content_class'],imdb_title_type=first('imdb_title_type'),
                original_title=first('original_title'),evidence_id=p['evidence_id'],source_sha256=p['source_sha256'],
                enrichment_status=result['status'],enrichment_support=result['support'],
                enrichment_warnings=result['quality_warnings'],newly_filled_fields=effective['newly_filled_fields'],
                field_lineage=lineage,identity_flags=identity_flags(title,p['content_class'],first('imdb_title_type')),cohort='primary')
