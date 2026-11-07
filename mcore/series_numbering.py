"""Explicit tracker season/part/episode notation; never rewrite the source title."""
import re

VERSION = 2
NUMBERS = r'\d{1,3}(?:\s*[-–—]\s*\d{1,3})?(?:\s*,\s*\d{1,3}(?:\s*[-–—]\s*\d{1,3})?)*'


def numbers(value):
    result = set()
    for segment in value.split(','):
        span = re.split(r'\s*[-–—]\s*', segment.strip())
        first, last = int(span[0]), int(span[-1])
        if not 0 <= first <= last <= 999:
            return []
        result.update(range(first, last+1))
    return sorted(result)


def parse(title):
    result = dict(version=VERSION, seasons=[], parts=[], episodes=[], total=None, explicit_range=False)
    for key, patterns in (
        ('seasons', [rf'(?i)(?<!\d)({NUMBERS})\s*(?:сезон\w*|seasons?)\b',
                     rf'(?i)\b(?:сезоны?|seasons?)\s*[: ._-]*({NUMBERS})(?!\d)',
                     rf'(?i)\bS({NUMBERS})(?=E|\W|$)',
                     r'(?i)\b(\d{1,3})(?:st|nd|rd|th)\s+season\b',
                     r'(?i)\b(\d{1,3})x\d{1,4}']),
        ('parts', [rf'(?i)\b(?:част[ьи]|parts?)\s*[: ._-]*({NUMBERS})(?!\d)'])):
        for pattern in patterns:
            match = re.search(pattern, title)
            if match:
                result[key] = numbers(match[1])
                break
    span = r'(\d{1,4}(?:\s*[-–—]\s*E?\d{1,4})?(?:\s*,\s*\d{1,4}(?:\s*[-–—]\s*\d{1,4})?)*)'
    patterns = [rf'(?i)(?:\bS(?:{NUMBERS})[ ._-]*E|\b\d+x|\bE|сери[ияй]|эпизоды?|episodes?)\s*[: ]*{span}(?!\d)',
                rf'(?i){span}\s*сери[ияй]\b',
                rf'(?i)\bсезон\w*\s*:\s*{span}(?!\d)']
    for pattern in patterns:
        match = re.search(pattern, title)
        if not match:
            continue
        value = re.sub('(?i)E', '', match[1])
        if any(int(n)>999 for n in re.findall(r'\d+',value)):
            continue
        result['episodes'] = numbers(value)
        result['explicit_range'] = bool(re.search('[-–—,]', value))
        tail = title[match.end():]
        total = re.match(r'(?i)\s*(?:сери[ияй]\s*)?(?:из\s*|of\s*|\(\s*)(\d{1,4})(?!\w)', tail)
        if total and 0 < int(total[1]) <= 1000:
            result['total'] = int(total[1])
        break
    return result


def filename(name):
    """Explicit path evidence, including source-local/combined episode notation.

    A/B suffixes and two named stories are not a canonical episode number.
    Keep their season evidence so the UI can offer a release's files separately.
    """
    path = name.replace('\\', '/')
    base = path.rsplit('/', 1)[-1]
    season_labels = re.findall(r'(?i)(?:\bseason|\bсезон)[ ._-]*(\d{1,3})(?!\d)|(?<!\w)(\d{1,3})[ ._-]*сезон', path)
    seasons = {int(a or b) for a,b in season_labels}
    token = r'(\d{1,4})(?:\s*[-–—+]\s*(?:E(?:P)?[ ._-]*)?(\d{1,4}))?([ABab]?)(?![a-z0-9])'
    match = re.search(r'(?i)(?<![a-z0-9])S[ ._-]*(\d{1,3})[ ._-]*E(?:P(?:ISODE)?)?[ ._-]*'+token, base)
    if match:
        seasons.add(int(match[1]))
        first,last,suffix = match.group(2,3,4)
    else:
        match = re.search(r'(?i)(?<![a-z0-9])(?:episodes?|ep|серия|эпизод|E)[ ._-]*'+token,base)
        if not match:
            return dict(season=next(iter(seasons)) if len(seasons)==1 else None, episodes=[], ambiguous=False, explicit=False)
        first,last,suffix = match.group(1,2,3)
    first,last = int(first),int(last or first)
    tail = re.sub(r'^[ ._-]+','',base[match.end():])
    paired = bool(re.search(r'\S\s+-\s+\S',tail) or re.match(r'(?i)E\d',tail))
    ambiguous = bool(suffix or paired or len(seasons)>1 or not 0<first<=last<=999)
    return dict(season=next(iter(seasons)) if len(seasons)==1 else None,
        episodes=list(range(first,last+1)) if 0<first<=last<=999 else [],
        ambiguous=ambiguous, explicit=True)


def remap(release, files):
    """Map a declared part to canonical episodes only with complete manifest proof.

    E10 of 10 in an anime Part 2 is a part count, not evidence for an offset.
    Such unresolved parts remain source-specific instead of colliding with Part 1.
    """
    title = release.get('tracker_title') or release.get('release_title', '')
    notation = parse(title)
    if not notation['parts'] or len(notation['seasons']) != 1 or release.get('cycle'):
        return files
    season = notation['seasons'][0]
    target = notation['episodes']
    by_season = {}
    for file in files:
        if file['season'] is not None and file['number'] is not None:
            by_season.setdefault(file['season'], set()).add(file['number'])
    mapping = {}
    # Explicit ranges locate a part within its parent season. Every unique
    # file number must be accounted for; gaps/combined episodes are not guessed.
    if notation['explicit_range'] and target and all(f['season'] is not None and f['number'] is not None for f in files):
        raw_seasons = sorted(by_season)
        local_part_count = (target[0] == 1 and notation['total'] == target[-1]
                            and len(notation['parts']) == 1 and notation['parts'] != [1] and raw_seasons == [season])
        if raw_seasons == [season] and by_season[season] == set(target) and not local_part_count:
            mapping = {(season,n):n for n in target}
        elif raw_seasons == notation['parts'] and not local_part_count:
            ordered = [(s,n) for s in raw_seasons for n in sorted(by_season[s])]
            contiguous = all(ns == set(range(1,len(ns)+1)) for ns in by_season.values())
            if contiguous and len(ordered) == len(target) and target == list(range(target[0],target[-1]+1)):
                mapping = dict(zip(ordered,target))
        # A first part explicitly starting at episode 1 may use the parent
        # season in filenames, provided every number matches the declared range.
    for file in files:
        raw = (file['season'],file['number'])
        file['source_season'], file['source_number'] = raw
        file['part'] = notation['parts']
        if raw in mapping:
            number = mapping[raw]
            file.update(episode=f's{season:03}e{number:04}',season=season,number=number,numbering_status='mapped-part')
        else:
            file.update(episode=f"file:{file['torrent']}:{file['index']}",season=None,number=None,numbering_status='unresolved-part')
    return files
