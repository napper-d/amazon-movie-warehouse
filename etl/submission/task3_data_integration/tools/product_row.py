"""Readable product-grain projection of the normalized staging records."""


FIELD_COLUMNS = ('page_template', 'canonical_url', 'category_path', 'product_type_signal',
    'source_title_type', 'source_entity_type', 'original_title', 'edition_statement', 'cut_version',
    'genres', 'run_time', 'runtime_minutes',
    'duration_seconds', 'media_format', 'video_format_features', 'format_features',
    'languages', 'subtitles', 'region_code', 'studio', 'number_of_discs', 'mpaa_rating',
    'product_release_date', 'source_release_date', 'source_release_year',
    'publisher', 'publication_date', 'isbn_10', 'isbn_13', 'product_availability',
    'description_excerpt', 'aplus_excerpt', 'rating', 'review_count', 'image_url',
    'json_ld_name', 'json_ld_brand')


def deferred_tasks(row, fields):
    tasks = []
    if row['detail_block_state'] == 'missing':
        tasks.append(('metadata_enrichment', 'detail_block',
            'capture_missing_detail_block; do_not_recrawl; use_existing_or_later_evidence'))
    if row['content_class'] == 'uncertain':
        tasks.append(('content_resolution', 'content_class', row['class_reason']))
    if row['content_class'] in ('movie', 'collection', 'uncertain'):
        if not fields.get('work_release_date') and not fields.get('work_release_year'):
            reason = ('task6_after_work_matching' if row['content_class'] != 'uncertain'
                      else 'task6_if_confirmed_movie_after_content_resolution')
            tasks.append(('release_enrichment', 'work_release', reason))
        for name, signal in [('directors', row['directors_raw']), ('actors', row['actors_raw']),
                             ('run_time', row['runtime_raw']), ('genres', row['genres_raw'])]:
            if not signal:
                tasks.append(('metadata_enrichment', name,
                    'not_extracted_from_current_snapshot; deferred_no_recrawl'))
    return [dict(task_code=t, field_name=n, reason=r, status='deferred') for t, n, r in tasks]


def project(row, data, run_id, batch_no, version):
    fields, source = data['fields'], data['source']
    result = dict(run_id=run_id, seq=int(row['seq']), batch_no=batch_no, asin=row['asin'],
        evidence_id=source.get('evidence_id'), rule_version=version,
        source_url=source.get('url'), snapshot_path=source.get('path'),
        source_sha256=source.get('sha256'), fetched_at=source.get('fetched_at'),
        original_capture_status=source.get('original_outcome', source.get('capture_status')),
        capture_status=row['capture_status'], classification_review_id=source.get('review_id'),
        source_http_status=source.get('http_status'), source_review_rule=source.get('review_classifier_version'),
        page_status=row['page_status'], detail_block_state=row['detail_block_state'],
        input_error=row['input_error'] or None, content_class=row['content_class'],
        class_reason=row['class_reason'], quality_state=row['quality_state'],
        type_signal=row['type_signal'] or None, raw_title=row['raw_title'] or None,
        normalized_title=row['normalized_title'] or None)
    for name in FIELD_COLUMNS:
        result[name] = fields.get(name, {}).get('normalized_value') or None
    credits = data.get('credits', [])
    for role, name in [('director', 'directors'), ('actor', 'actors'), ('starring', 'starring'),
                       ('writer', 'writers'), ('producer', 'producers'),
                       ('contributor', 'contributors'), ('author', 'authors')]:
        # An unsplit source list remains one assertion, not an invented person.
        result[name] = [dict(name=c['raw_name'], quality=c['quality'], location=c['location'])
                        for c in credits if c['role'] == role]
    result['credits'] = credits
    result['product_release_date_raw'] = fields.get('product_release_date', {}).get('raw_value')
    result['source_release_date_raw'] = fields.get('source_release_date', {}).get('raw_value')
    for name in ('product_release_date', 'source_release_date', 'publication_date'):
        value = result.get(name)
        result[name + '_precision'] = ({4: 'year', 7: 'month', 10: 'day'}.get(len(value))
                                      if isinstance(value, str) else None)
    result['quality_issues'] = list(dict.fromkeys(data['issues']))
    result['followup_tasks'] = deferred_tasks(row, fields)
    # Carries every extracted field, including RPI alternatives and raw invalid dates.
    result['field_assertions'] = fields
    result['identity_check'] = data.get('identity_check')
    result['missing_field_reasons'] = {
        name: ('page_not_usable:' + row['page_status'] if row['page_status'] != 'valid_product'
               else 'not_extracted_from_available_snapshot')
        for name in ('normalized_title', 'original_title', 'genres', 'directors', 'starring', 'actors',
                     'run_time', 'media_format', 'languages', 'subtitles', 'region_code', 'studio',
                     'cut_version', 'product_release_date') if not result.get(name)}
    result['missing_field_reasons']['work_release_date_or_year'] = 'deferred_to_task6_after_work_matching'
    return result
