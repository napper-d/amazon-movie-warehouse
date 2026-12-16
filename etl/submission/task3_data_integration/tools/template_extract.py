"""Local, identity-verified template adapters. Never fetches remote data."""
import json
import re

from amazon_pages.utils.offline_extract import _parse_date


def put(payload, name, raw, location, normalized=None, quality='source_value'):
    if raw not in (None, '', [], {}):
        payload['fields'][name] = dict(raw_value=raw,
            normalized_value=raw if normalized is None else normalized,
            field_location=location, quality=quality)


def prime_header(selector, asin):
    """Caller must first verify primary_video_identity via inspect_local_html."""
    texts = selector.xpath('//script[@id="dv-web-page-hydration-data" and @type="application/json"]/text()').getall()
    if len(texts) != 1:
        return None
    try:
        data = json.loads(texts[0])
        state = data['init']['preparations']['body']['atf']['state']
        if state['pageTitleId'] != asin:
            return None
        header = state['detail']['headerDetail'][asin]
        return header if isinstance(header, dict) else None
    except (ValueError, KeyError, TypeError):
        return None


def enrich_prime(selector, payload, row, asin):
    header = prime_header(selector, asin)
    if header is None:
        payload['issues'].append('prime_primary_metadata_not_readable')
        return False
    loc = 'script#dv-web-page-hydration-data $.init.preparations.body.atf.state.detail.headerDetail[' + asin + ']'
    payload['page_template'] = 'prime_video_detail'
    put(payload, 'title', header.get('title'), loc + '.title')
    row['raw_title'] = header.get('title') or row['raw_title']
    put(payload, 'media_format', 'Prime Video', loc, quality='template_derived_digital_carrier')
    row['media_format_raw'] = 'Prime Video'
    for source, target in [('titleType', 'source_title_type'), ('entityType', 'source_entity_type'),
                           ('runtime', 'run_time'), ('duration', 'duration_seconds'),
                           ('studios', 'studio'), ('audioTracks', 'languages'), ('subtitles', 'subtitles')]:
        put(payload, target, header.get(source), loc + '.' + source)
    kind = str(header.get('titleType') or '').lower()
    entity = str(header.get('entityType') or '').lower()
    if kind == 'movie':
        row['type_signal'] += '|PrimeMovie'
    if kind in ('tvseries', 'series', 'season', 'episode', 'tvseason', 'tvepisode'):
        row['type_signal'] += '|TVSeries'
    if kind == 'movie' and entity in ('series', 'tvseries', 'season', 'episode', 'tvseason', 'tvepisode'):
        row['type_signal'] += '|PrimeTypeConflict'
        payload['issues'].append('prime_type_conflict')
    genres = header.get('genres')
    if isinstance(genres, list):
        names = [g.get('text') for g in genres if isinstance(g, dict) and isinstance(g.get('text'), str)]
        put(payload, 'genres', names, loc + '.genres[*].text')
        row['genres_raw'] = ' | '.join(names)
    # Source explicitly labels these entries as cast, not necessarily starring.
    contributors = header.get('contributors')
    if isinstance(contributors, dict):
        for group, role in [('directors', 'director'), ('cast', 'actor'),
                            ('writers', 'writer'), ('producers', 'producer')]:
            values = contributors.get(group)
            if not isinstance(values, list):
                continue
            for ordinal, value in enumerate(values, 1):
                name = value.get('name') if isinstance(value, dict) else None
                if not isinstance(name, str) or not name.strip():
                    continue
                if name.strip().lower() in ('---', '--', '-', 'n/a', 'unknown'):
                    payload['issues'].append('placeholder_credit:' + role)
                    continue
                payload['credits'].append(dict(raw_name=name, role=role, ordinal=ordinal,
                    location=loc + '.contributors.' + group + '[' + str(ordinal - 1) + '].name',
                    quality='source_named_credit'))
    for role, column in [('director', 'directors_raw'), ('actor', 'actors_raw')]:
        row[column] = ' | '.join(c['raw_name'] for c in payload['credits'] if c['role'] == role)
    row['runtime_raw'] = str(header.get('runtime') or '')
    synopsis = header.get('synopsis')
    if isinstance(synopsis, str):
        row['description_excerpt'] = synopsis[:4000]
        put(payload, 'description_excerpt', synopsis[:4000], loc + '.synopsis',
            quality='first_4000_char_excerpt_not_structured_fact')
    for source, target in [('releaseDate', 'source_release_date'), ('releaseYear', 'source_release_year')]:
        put(payload, target, header.get(source), loc + '.' + source,
            quality='platform_date_semantics_unverified_not_work_release')
    row['strong_content_count'] = str(sum(bool(row[k]) for k in
        ('directors_raw', 'actors_raw', 'runtime_raw', 'genres_raw')))
    row['product_metadata_count'] = str(sum(bool(header.get(k)) for k in
        ('studios', 'releaseDate', 'releaseYear', 'audioTracks')))
    row['detail_block_state'] = 'present'
    put(payload, 'detail_block_state', {'template': 'prime_video_detail', 'primary_header': True},
        loc, normalized='present', quality='verified_primary_metadata_structure')
    return True


def normalize_values(payload):
    fields = payload['fields']
    # Empty normalized dates remain field assertions with their raw source values.
    for name in ('product_release_date', 'source_release_date', 'publication_date', 'rpi_publication_date'):
        field = fields.get(name)
        if field and isinstance(field.get('raw_value'), str):
            normalized = _parse_date(field['raw_value'])
            field['normalized_value'] = normalized or None
            if not normalized:
                field['quality'] = 'unparsed_or_invalid_source_date'
                payload['issues'].append('unparsed_or_invalid_source_date:' + name)
    field = fields.get('run_time') or fields.get('runtime')
    if field and isinstance(field.get('raw_value'), str):
        raw = field['raw_value']
        hours = re.search(r'(\d+(?:\.\d+)?)\s*(?:hours?|hrs?|h)\b', raw, re.I)
        minutes = re.search(r'(\d+(?:\.\d+)?)\s*(?:minutes?|mins?|m)\b', raw, re.I)
        if hours or minutes:
            value = (float(hours[1]) * 60 if hours else 0) + (float(minutes[1]) if minutes else 0)
            # Multiple editions/discs and ranges cannot be safely collapsed to one duration.
            numbers = re.findall(r'\d+(?:\.\d+)?', raw)
            if value > 0 and len(numbers) == int(bool(hours)) + int(bool(minutes)):
                put(payload, 'runtime_minutes', raw, field['field_location'],
                    normalized=round(value, 3), quality='normalized_source_display_duration')
            else:
                payload['issues'].append('ambiguous_runtime')
    if field and 'runtime_minutes' not in fields:
        payload['issues'].append('runtime_not_normalized')
