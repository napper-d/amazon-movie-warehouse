"""Source-listed collection members; never infer identity from a bundle's credits.

This is packaging parsing, not film identity resolution. A listed title gets a
source-local provisional entity. In particular it is NOT joined to a same-title
film merely because that title occurs once in the input.
"""
import json
import re
import unicodedata

VERSION = 'collection-membership-v1'


def key(text):
    text = unicodedata.normalize('NFKC', text).casefold()
    return re.sub(r'\s+', ' ', re.sub(r'[^\w\s]', ' ', text)).strip()


def inspect(product):
    title = product.get('raw_title') or product.get('title') or ''
    count = re.search(r'\b(\d+)\s*[- ]?\s*(?:pack|film\s+collection|movie\s+collection)\b', title, re.I)
    marker = re.search(r'\b(?:box\s*set|double\s+feature|triple\s+feature|trilogy)\b|\bset\s+includes\b', title, re.I)
    is_collection = product.get('content_class') == 'collection' or bool(count or marker)
    if not is_collection:
        return None  # Criterion/Disney Gold Classic Collection alone is a brand.
    evidence = dict(source_field='raw_title', raw_value=title,
                    evidence_id=product.get('evidence_id'), source_sha256=product.get('source_sha256'),
                    rule=VERSION, confidence='syntactic_source_listing_not_verified_identity')
    result = dict(asin=product['asin'], rule=VERSION, status='members_unresolved',
                  reason='包装线索存在，但未能从原始标题明确列出多部电影', evidence=evidence, members=[])
    if product.get('page_status','valid_product') != 'valid_product' or product.get('content_class') in {'non_movie','not_applicable','concert_or_other'}:
        result.update(status='content_review', reason='页面或内容类型不足以确认电影组件，保留包装线索')
        return result
    episodic = product.get('content_class') == 'series' or product.get('imdb_title_type') in {'tvSeries','tvMiniSeries','tvEpisode'}
    episodic = episodic or bool(re.search(r'\b(?:episodes?|season|vol(?:ume)?\.?)\s*(?:\d+|[ivx]+)\b', title, re.I))
    if episodic:
        result.update(status='episodic_review', reason='存在剧集或卷号线索，不能拆成普通电影')
        return result
    expected = int(count[1]) if count else (2 if re.search(r'\bdouble feature\b', title, re.I)
                 else 3 if re.search(r'\b(?:triple feature|trilogy)\b', title, re.I) else None)
    if expected is not None and expected < 2:
        return result
    includes = re.search(r'\bset\s+includes\s+(.+)$', title, re.I)
    parts = []
    if includes:
        # Explicit list only; no splitting arbitrary subtitles, slashes or colons.
        parts = re.split(r',\s*(?:and\s+)?|\s+and\s+', includes[1], flags=re.I)
        evidence['parser'] = 'explicit_set_includes_list'
    elif expected == 2:
        wrapper = r'(?:2\s*[- ]?\s*pack|double\s+feature)'
        body = re.sub(r'\s*[-–:]?\s*'+wrapper+r'\s*$', '', title, flags=re.I)
        body = re.sub(r'^\s*'+wrapper+r'\s*[:\-]\s*', '', body, flags=re.I)
        if body != title:
            parts = re.split(r'\s+[&+]\s+', body)
            evidence['parser'] = 'explicit_two_pack_ampersand_list'
    members = []
    for part in parts:
        raw = part.strip()
        clean = re.sub(r'\((?:wide\s*screen|full\s*screen)\)|\[(?:vhs|dvd|blu[ -]?ray)\]', '', raw, flags=re.I).strip()
        year = re.search(r'\((\d{4})\)\s*$', clean)
        component_title = clean[:year.start()].strip() if year else clean
        if not component_title or not key(component_title):
            return result
        members.append(dict(member_no=len(members)+1, raw_title=raw, title=component_title,
                            title_key=key(component_title), year=int(year[1]) if year else None))
    if len(members) < 2 or len({m['title_key'] for m in members}) != len(members) or (expected and len(members) != expected):
        return result
    result.update(status='members_listed', reason='原始商品标题明确列出组件；组件身份独立待核实，未按同名归并', members=members)
    return result


def materialize(connection, entity):
    """Called inside the movie phase's existing atomic finalization transaction."""
    for row in connection.execute('SELECT asin,payload FROM collection_product ORDER BY asin').fetchall():
        package = json.loads(row['payload'])
        for member in package['members']:
            mid = entity('m:', 'component|' + row['asin'] + '|' + str(member['member_no']))
            connection.execute('''INSERT INTO movie(movie_id,representative_asin,display_title,identity_status)
                VALUES (?,?,?,'source_listed_unresolved')''', (mid,row['asin'],member['title']))
            basis = json.dumps(dict(rule=VERSION, member=member, source=package['evidence'],
                                    identity='source_local_no_cross_product_merge',
                                    inherited_bundle_fields=False), ensure_ascii=False, separators=(',',':'))
            connection.execute('INSERT INTO collection_member VALUES (?,?,?,?,?,?,?)',
                               (row['asin'],member['member_no'],member['raw_title'],member['title'],member['year'],mid,basis))
            connection.execute('''INSERT INTO product_movie VALUES (?,?,'collection_member',?,
                'source_listed_identity_unresolved',?)''', (row['asin'],mid,member['member_no'],basis))
