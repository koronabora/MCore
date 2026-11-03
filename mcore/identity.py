"""Conservative identity checks: a translated title alone is not a series ID."""
import re


def facts(item):
    from .catalog import normalize, title_key
    parsed = normalize(item['provider'], {'Id': item.get('source_id', item['id'].split(':')[-1]),
                       'Title': item.get('release_title', item.get('title', '')),
                       'series': item.get('series', False) if item['provider'] == 'local' else False}) or item
    aliases = {title_key(a) for a in parsed.get('title_aliases', []) if a}
    foreign = {a for a in aliases if re.search('[a-z]', a) and not re.search('[а-яё]', a)}
    season = re.search(r'\d+', str(parsed.get('season', '')))
    year = parsed.get('year', '')
    return dict(series=bool(item.get('series') or parsed.get('series')), year=int(year) if str(year).isdigit() else 0,
                season=int(season[0]) if season else 0, aliases=aliases, foreign=foreign)


def compatible(left, right):
    if left['id'] == right['id']:
        return True
    a, b = facts(left), facts(right)
    ids_a, ids_b = left.get('external_ids') or {}, right.get('external_ids') or {}
    common = set(ids_a) & set(ids_b)
    if any(ids_a[k] != ids_b[k] for k in common):
        return False
    if common:
        return True
    if a['series'] != b['series']:
        return False
    if not a['series']:
        return bool(a['year'] and a['year'] == b['year'] and a['aliases'] & b['aliases'])
    if a['foreign'] and b['foreign'] and not a['foreign'] & b['foreign']:
        return False
    if not a['aliases'] & b['aliases']:
        return False
    if not a['year'] or not b['year']:
        return bool(a['foreign'] & b['foreign'])
    if a['season'] == b['season'] or min(a['season'], b['season']) <= 1 and max(a['season'], b['season']) <= 1:
        return a['year'] == b['year']
    # Later seasons may carry their own release year. Require the same original
    # title and chronological seasons, not a shared translated title bridge.
    delta_year, delta_season = a['year']-b['year'], a['season']-b['season']
    same_name = bool(a['foreign'] & b['foreign']) or not a['foreign'] and not b['foreign'] and a['aliases'] == b['aliases']
    return bool(same_name and delta_year*delta_season >= 0
                and abs(delta_year) <= max(3, 4*abs(delta_season)))
