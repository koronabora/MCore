"""Conservative identity checks: a translated title alone is not a series ID."""
import re
from functools import lru_cache


def identity_name(value):
    """Reject tracker format/episode fields masquerading as slash-separated titles."""
    return bool(value.strip()) and not re.match(
        r'(?ix)^\s*(?:web[ ._-]?(?:dl\w*|rip)|bd[ ._-]?(?:rip|remux)|blu[ ._-]?ray|'
        r'uhd\b|hdrip|hdtv\w*|dvd(?:rip|remux|[ ._-]?[59])?|satrip|tv[ ._-]?rip|'
        r'(?:s\d{1,3})?e\d+(?:\b|[-_])|s\d{1,3}(?:\b|e\d)|'
        r'(?:seasons?|episodes?|сезоны?|серии)\s*[:\d]|'
        r'(?:dub|mvo|dvo|avo|sub|hevc|avc|h[ .]?26[45]|x26[45]|aac|ac3|dts|sdr|hdr|'
        r'original\s+(?:eng|rus)|rus\s+sub)\b|(?:720|1080|2160)[pi]\b)',value)


def event_key(title):
    # Sports titles contain competition, round, teams and date. A generic
    # championship name (or "Men") is never an alternative work title.
    if not re.search(r'(?i)\b(?:футбол|волейбол|гандбол|баскетбол|хоккей|биатлон|плавание|теннис|бильярд|гимнастика|формула[ -]?1|олимпийские игры|лыжные гонки|водное поло|прыжки в воду)\b', title):
        return ''
    from .catalog import title_key
    header = title.split('[')[0].strip()
    date = re.search(r'\b\d{2}\.\d{2}\.(?:19|20)\d{2}\b', title)
    return title_key(header) + (':'+date[0] if date else '')


@lru_cache(maxsize=131072)
def _facts(provider, rid, title, series):
    from .catalog import normalize, title_key
    parsed = normalize(provider, {'Id': rid, 'Title': title, 'series': series})
    if not parsed:
        year_match = re.search(r'\b(?:19|20)\d{2}\b', title)
        parsed = {'title_aliases':[title], 'year':year_match[0] if year_match else '', 'series':series}
    aliases = {title_key(a) for a in parsed.get('title_aliases', []) if identity_name(a)}
    # Some tracker headers put the season before the slash/original title.
    # The display-title parser intentionally stops at that season; identity
    # still needs the subsequent original name, not technical slash segments.
    header = re.sub(r'\([^)]*\)', '', title.split('[')[0])
    header = re.split(r'\b(?:19|20)\d{2}\b', header)[0]
    for part in header.split('/'):
        part = re.split(r'(?i)\b(?:series|seasons?|s\d+e?\d*|WEB\w*|BDRip|BDRemux|HDRip|HDTV\w*|DVD\w*|SATRip|DUB|MVO|DVO|AVO|HEVC)\b',part)[0].strip(' .,-')
        if identity_name(part) and re.match(r'[A-Za-z]',part) and not re.search('[а-яё]',part,re.I) and len(part)>3:
            aliases.add(title_key(part))
    foreign = {a for a in aliases if re.search('[a-z]', a) and not re.search('[а-яё]', a)}
    season = re.search(r'\d+', str(parsed.get('season', '')))
    year = parsed.get('year', '')
    return dict(series=bool(series or parsed.get('series')), year=int(year) if str(year).isdigit() else 0,
                season=int(season[0]) if season else 0, aliases=aliases, foreign=foreign, event=event_key(title))


def facts(item):
    return _facts(item['provider'], str(item.get('source_id', item['id'].split(':')[-1])),
                  item.get('release_title', item.get('title', '')), bool(item.get('series')))


def compatible(left, right):
    if left['id'] == right['id']:
        return True
    a, b = facts(left), facts(right)
    if a['event'] or b['event']:
        return bool(a['event'] and a['event'] == b['event'])
    ids_a, ids_b = left.get('external_ids') or {}, right.get('external_ids') or {}
    common = set(ids_a) & set(ids_b)
    matching_id = any(ids_a[k] and ids_a[k] == ids_b[k] for k in common)
    if a['series'] != b['series']:
        return False
    if not a['series']:
        if matching_id and a['year'] and a['year'] == b['year'] and all(ids_a[k] == ids_b[k] for k in common):
            return True
        return bool(a['year'] and a['year'] == b['year'] and a['aliases'] & b['aliases']
                    and (not a['foreign'] or not b['foreign'] or a['foreign'] & b['foreign']))
    if a['foreign'] and b['foreign'] and not a['foreign'] & b['foreign']:
        return False
    if not a['aliases'] & b['aliases']:
        return False
    # Tracker links can identify an episode instead of the entire series.
    # Conversely, a shared scraped ID must not override unrelated titles.
    if matching_id:
        return True
    if not a['year'] or not b['year']:
        return bool(a['foreign'] & b['foreign'])
    if a['season'] == b['season'] or min(a['season'], b['season']) <= 1 and max(a['season'], b['season']) <= 1:
        return abs(a['year']-b['year']) <= ((3 if a['season']>1 else 1) if a['foreign'] & b['foreign'] else 0)
    # Later seasons may carry their own release year. Require the same original
    # title and chronological seasons, not a shared translated title bridge.
    delta_year, delta_season = a['year']-b['year'], a['season']-b['season']
    # A missing original name is not a conflicting original name. Shared
    # translated titles still require chronological season/year evidence below;
    # known conflicting originals were rejected above, including across groups.
    same_name = bool(a['foreign'] & b['foreign']) or (not a['foreign'] or not b['foreign']) and bool(a['aliases'] & b['aliases'])
    later_seasons = min(a['season'],b['season']) > 1 and bool(a['foreign'] & b['foreign'])
    return bool(same_name and (delta_year*delta_season >= 0 or later_seasons and abs(delta_year)<=3)
                and abs(delta_year) <= max(30 if later_seasons else 3, 4*abs(delta_season)))
