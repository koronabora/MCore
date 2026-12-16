"""Stable episode identities across releases. Ambiguous files stay release-specific."""
import re
import json
import hashlib
from contextlib import nullcontext
from types import SimpleNamespace
from . import series_numbering
from . import manifests as torrent_manifests
from . import dvd
from . import media_sources
from . import film_collections


SOURCE_CATALOG_VERSION = 7


def identify(name, release):
    normalized = name.replace('\\', '/')
    film = re.search(r'(?i)(?:фильм|film)\s*[._ -]*(\d{1,3})', normalized)
    part = re.search(r'(?i)(?:часть|part|серия)\s*[._ -]*(\d{1,3})', normalized)
    if release.get('cycle') and film:
        number = int(part[1]) if part else 1
        return f'film{int(film[1]):03}part{number:03}', int(film[1]), number
    evidence = series_numbering.filename(name)
    if evidence['explicit']:
        if evidence['ambiguous'] or len(evidence['episodes']) != 1:
            return '', None, None
        season = evidence['season']
        notation = series_numbering.parse(release.get('tracker_title') or release.get('release_title',''))
        if season is None and len(notation['seasons']) == 1:
            season = notation['seasons'][0]
        if season is None and not notation['seasons'] and str(release.get('season','')).isdigit():
            season = int(release['season'])
        if season is not None:
            number = evidence['episodes'][0]
            return f's{season:03}e{number:04}', season, number
    if re.search(r'(?i)S\d+[ ._-]*E\d+(?:[ ._-]+E?\d+(?![\da-z])|E\d+)', normalized):
        return '', None, None
    if re.search(r'(?i)(?<![a-z0-9])\d+x\d+\s*[-–]\s*(?:\d+x)?\d+(?![\da-z])', normalized):
        return '', None, None
    # Some releases use ep.-06x13 for episode 6 of 13, not season 6/episode 13.
    numbered = re.search(r'(?i)\bep[._ -]+(\d{1,4})x(\d{1,4})(?!\d)', normalized.rsplit('/', 1)[-1])
    if numbered:
        ordinal = re.search(r'(?i)\b(\d{1,3})(?:st|nd|rd|th)[ ._-]+season\b', normalized)
        season_value = ordinal[1] if ordinal else release.get('season', '')
        if str(season_value).isdigit() and 0 < int(numbered[1]) <= int(numbered[2]):
            season, number = int(season_value), int(numbered[1])
            return f's{season:03}e{number:04}', season, number
    match = re.search(r'(?i)(?<![a-z0-9])S(\d{1,3})[ ._-]*E(\d{1,4})(?!\d|[ ._-]*E\d)', normalized)
    if not match:
        match = re.search(r'(?i)(?<![a-z0-9])(\d{1,3})x(\d{1,4})(?!\d)', normalized)
    if match:
        season, episode = map(int, match.groups())
        return f's{season:03}e{episode:04}', season, episode
    season = re.search(r'(?i)(?:сезон|season)[ ._-]*(\d{1,3})|(\d{1,3})[ ._-]*сезон', normalized)
    value = next((x for x in season.groups() if x), '') if season else release.get('season', '')
    episode = re.search(r'(?i)(?:серия|эпизод|episode|\bE)[ ._-]*(\d{1,4})|(\d{1,4})[ ._-]*(?:серия|эпизод)', normalized)
    if not episode:
        episode = re.search(r'^(\d{1,3})[ ._-]', normalized.rsplit('/', 1)[-1])
    if str(value).isdigit() and episode:
        number = int(next(x for x in episode.groups() if x))
        return f's{int(value):03}e{number:04}', int(value), number
    # Explicit episode labels identify a series even when the tracker omitted its season.
    # Plain numeric filenames alone are not evidence of episodes.
    explicit = re.search(r'(?i)(?:серия|эпизод|episode)[ ._-]*(\d{1,4})(?!\d)', normalized.rsplit('/', 1)[-1])
    if explicit and not value:
        number = int(explicit[1])
        return f's000e{number:04}', 0, number
    return '', None, None


def pack_file(data):
    # The release and index already form the row key. Keep the torrent hash
    # here so a stale file can never be attached to a replacement torrent.
    item = dict(data)
    del item['release'], item['index']
    item['_row_key'] = 1
    return json.dumps(item,ensure_ascii=False,separators=(',',':'))


def unpack_file(row):
    item = json.loads(row['data'])
    if item.pop('_row_key',None)==1:
        item.update(release=row['release'],index=row['file'])
    return item


def register(store, release, torrent, files):
    if not files:
        return  # A failed/incomplete metadata refresh must not erase a manifest.
    annotated=[dict(file) for file in files]
    film_collections.annotate(release,annotated)
    sources, episodes = [], []
    for file in annotated:
        episode, season, number = identify(file['name'], release)
        if file.get('work_kind')=='film':
            episode,season,number=file['episode'],None,file['number']
        if not release.get('series') and not episode:
            episode = 'movie' if len(files) == 1 else ''
        episode = episode or f"file:{torrent}:{file['index']}"
        data = dict(file, episode=episode, season=season, number=number, torrent=torrent, release=release['id'])
        sources.append((release['id'], file['index'], pack_file(data)))
        episodes.append((release['id'], torrent, file['index'], release['movie'], episode, season, number, file['name']))
    with store.connect() as db:
        db.execute('BEGIN IMMEDIATE')
        previous = db.execute('SELECT release,file,data FROM source_files WHERE release=? ORDER BY file',(release['id'],)).fetchall()
        if (sources == [tuple(row) for row in previous] and
                episodes == [tuple(row) for row in db.execute('SELECT * FROM episode_files WHERE release=? ORDER BY file',(release['id'],))]):
            return
        db.execute('DELETE FROM source_files WHERE release=?', (release['id'],))
        db.execute('DELETE FROM episode_files WHERE release=?', (release['id'],))
        db.executemany('INSERT OR REPLACE INTO source_files VALUES (?,?,?)',sources)
        db.executemany('INSERT OR REPLACE INTO episode_files VALUES (?,?,?,?,?,?,?,?)',episodes)
        db.execute('INSERT INTO source_versions(release,revision) VALUES (?,1) ON CONFLICT(release) DO UPDATE SET revision=revision+1', (release['id'],))
    refresh_season_totals(store, release['movie'])


def version(store, releases, aliases, uid):
    ids = tuple(r['id'] for r in releases)
    marks = ','.join('?' for _ in ids) or 'NULL'
    movies = ','.join('?' for _ in aliases) or 'NULL'
    with store.connect() as db:
        revisions = [tuple(r) for r in db.execute(f'SELECT release,revision FROM source_versions WHERE release IN ({marks}) ORDER BY release', ids)]
        history = [tuple(r) for r in db.execute(f'SELECT movie,episode,updated FROM episode_history WHERE user=? AND movie IN ({movies}) ORDER BY movie,episode', (uid,*aliases))]
        history += [tuple(r) for r in db.execute(f'SELECT movie,source,updated FROM dvd_history WHERE user=? AND movie IN ({movies}) ORDER BY movie,source', (uid,*aliases))]
        history += [tuple(r) for r in db.execute(f'SELECT movie,source,updated FROM media_history WHERE user=? AND movie IN ({movies}) ORDER BY movie,source', (uid,*aliases))]
        totals = [tuple(r) for r in db.execute(f'SELECT * FROM season_metadata WHERE movie IN ({movies}) ORDER BY movie,season', aliases)]
        external = [tuple(r) for r in db.execute(f'SELECT * FROM external_episodes WHERE movie IN ({movies}) ORDER BY movie,episode', aliases)]
    stable = [{k:v for k,v in r.items() if k not in ('seeds','peers','availability_checked_at','checked_at','metadata_at','screenshots_at','search_queries')} for r in sorted(releases,key=lambda r:r['id'])]
    return hashlib.sha256(json.dumps([SOURCE_CATALOG_VERSION,stable,revisions,history,totals,external],sort_keys=True,ensure_ascii=False).encode()).hexdigest()


def pending(store, releases):
    ids = tuple(r['id'] for r in releases)
    with store.connect() as db:
        rows = db.execute('SELECT completed,due FROM source_index_jobs WHERE release IN ('+(','.join('?' for _ in ids) or 'NULL')+')', ids).fetchall()
    import time
    return any(not r['completed'] and r['due'] <= time.time()+5 for r in rows)


def listing(store, aliases, uid):
    placeholders = ','.join('?' for _ in aliases)
    with store.connect() as db:
        files = db.execute(f'SELECT * FROM episode_files WHERE movie IN ({placeholders}) ORDER BY season,number,name', aliases).fetchall()
        history = db.execute(f'SELECT * FROM episode_history WHERE user=? AND movie IN ({placeholders}) ORDER BY updated', (uid, *aliases)).fetchall()
    progress = {row['episode']: dict(row) for row in history}
    groups = {}
    for row in files:
        key = row['episode']
        item = groups.setdefault(key, {'id': key, 'season': row['season'], 'number': row['number'], 'name': row['name'], 'sources': [], 'position': 0, 'completed': False})
        item['sources'].append({k: row[k] for k in ('release', 'torrent', 'file', 'name')})
        if key in progress:
            item.update({k: progress[key][k] for k in ('position', 'duration', 'completed')})
    return list(groups.values())


def catalog(store, releases, aliases, uid, ignore_derived=False):
    """Works first; source lists are built only from inspected torrent manifests."""
    by_release = {r['id']: r for r in releases}
    placeholders = ','.join('?' for _ in by_release) or 'NULL'
    movie_placeholders = ','.join('?' for _ in aliases) or 'NULL'
    with store.connect() as db:
        rows = db.execute(f'SELECT release,file,data FROM source_files WHERE release IN ({placeholders})', tuple(by_release)).fetchall()
        history = db.execute(f'SELECT * FROM episode_history WHERE user=? AND movie IN ({movie_placeholders}) ORDER BY updated', (uid, *aliases)).fetchall()
        totals = {}
        for row in db.execute(f'SELECT * FROM season_metadata WHERE movie IN ({movie_placeholders})', aliases):
            if row['origin'].startswith('catalog:') and (ignore_derived or row['origin'] != 'catalog:season-wide-v5'):
                continue
            totals[row['season']] = max(totals.get(row['season'], 0), row['total'])
        jobs = {r['release']: dict(r) for r in db.execute(f'SELECT * FROM source_index_jobs WHERE release IN ({placeholders})', tuple(by_release))}
        external = db.execute(f'SELECT * FROM external_episodes WHERE movie IN ({movie_placeholders})', aliases).fetchall()
    groups, manifests = {}, {}
    media = media_sources.snapshot(store, releases, uid)
    for row in rows:
        if row['release'] not in by_release:
            continue
        file = unpack_file(row)
        if (file.get('release') != row['release'] or file.get('index') != row['file']
                or by_release[row['release']].get('torrent_id') and file.get('torrent') != by_release[row['release']]['torrent_id']):
            continue
        # Reinterpret cached manifests as well as newly indexed torrents.
        identity, season, number = identify(file['name'], by_release[row['release']])
        if identity:
            file.update(episode=identity, season=season, number=number)
            by_release[row['release']]['series'] = True
        else:
            evidence = series_numbering.filename(file['name'])
            if evidence['explicit'] and (evidence['ambiguous'] or len(evidence['episodes']) != 1):
                file.update(episode=f"file:{file['torrent']}:{file['index']}",season=None,number=None,
                            numbering_status='ambiguous-file')
        manifests.setdefault(row['release'], []).append(file)
    # Remux files are episode sources too. They must not appear under every work.
    for source in media:
        if source['kind'] != 'remux':
            continue
        release = by_release[source['release']]
        identity, season, number = identify(source['name'],release)
        evidence = series_numbering.filename(source['name'])
        if not identity and release.get('series'):
            season = evidence['season']
            identity = f"release:{release['id']}:season:{season}"
            source['numbering_status'] = 'unresolved-source-numbering'
        source.update(episode=identity or f"media:{source['torrent']}:{source['disc']}",season=season,number=number)
        manifests.setdefault(source['release'], []).append(source)
    physical = {}
    for rid, files in manifests.items():
        series_numbering.remap(by_release[rid], files)
        film_collections.annotate(by_release[rid],files)
        for file in files:
            if 'index' in file:
                physical[file['torrent'],file['index']] = file['episode']
    # History follows its physical torrent/file, not an ambiguous old season ID.
    # Original database rows are kept intact, including old canonical IDs.
    progress = {}
    for row in history:
        key = physical.get((row['torrent'],row['file']),row['episode'])
        if key not in progress or row['updated'] > progress[key]['updated']:
            progress[key] = dict(row, episode=key)
    latest = max(progress.values(), key=lambda r: r['updated'], default={}).get('episode', '')
    for row in external:
        key = row['episode']
        groups[key] = dict(id=key, season=row['season'], number=row['number'], name=f"Серия {row['number']}", external_id=row['external_id'], sources=[], position=0, completed=False, last_watched=key == latest)
        if key in progress: groups[key].update({k: progress[key][k] for k in ('position', 'duration', 'completed')})
    for file in (f for files in manifests.values() for f in files):
        if file.get('supplemental'):
            continue
        key = file['episode']
        item = groups.setdefault(key, dict(id=key, season=file['season'], number=file['number'], name=file['name'], sources=[], position=0, completed=False, last_watched=key == latest))
        if file.get('numbering_status') == 'unresolved-source-numbering':
            item['name'] = 'Файлы раздачи · отдельная нумерация'
        if file.get('work_kind')=='film':
            if not item.get('kind') or re.search('[А-Яа-я]',file['work_name']):
                item.update(name=file['work_name'],kind='film',year=file['work_year'])
        if file.get('supplemental'):
            item['supplemental']=True
        item['sources'].append(file)
        item['last_watched'] = key == latest
        if key in progress:
            item.update({k: progress[key][k] for k in ('position', 'duration', 'completed')})
    # A release's claimed total cannot override a larger season-wide total.
    declared = {}
    for release in releases:
        counts = declared.setdefault(release['id'], {})
        season = str(release.get('season', ''))
        notation = series_numbering.parse(release.get('tracker_title') or release.get('release_title',''))
        if notation['parts'] and (not notation['explicit_range'] or not manifests.get(release['id'])
                or any(f.get('numbering_status')=='unresolved-part' for f in manifests[release['id']])):
            continue  # A part's own 10/10 is not the parent season's total.
        if (len(notation['parts']) == 1 and notation['episodes'] and notation['episodes'][0] == 1
                and notation['total'] == notation['episodes'][-1]
                and {f.get('source_season') for f in manifests.get(release['id'],[])} == set(notation['seasons'])):
            continue  # Even Part 1's local count does not prove a complete season.
        if len(notation['seasons']) > 1:
            season = ''  # Noncontiguous season packs cannot be treated as season 1.
        elif len(notation['seasons']) == 1 and (not season or notation['parts']):
            season = str(notation['seasons'][0])
        manifest_seasons = {f['season'] for f in manifests.get(release['id'], []) if f['season'] is not None and f['season'] > 0}
        single_season = len(manifest_seasons) <= 1
        if season.isdigit() and notation['total'] and single_season and (not notation['seasons'] or notation['seasons']==[int(season)]):
            totals[int(season)] = max(totals.get(int(season),0),notation['total'])
        if not season and not notation['seasons']:
            known = {f['season'] for f in manifests.get(release['id'], [])}
            if len(known) == 1 and None not in known:
                season = str(next(iter(known)))
        match = re.search(r'(?i)(?:сери[ияй]|episodes?|\bE)\s*[: ]*(?:0*1\s*[-–]\s*E?)?(\d{1,4})\s*(?:из\s*|of\s*|\(\s*)(\d{1,4})(?!\w)', release.get('release_title', ''))
        if not match:
            match = re.search(r'(?i)(?<!\d)(?:0*1\s*[-–]\s*)?(\d{1,4})\s*сери[ияй]\s*(?:из|of)\s*(\d{1,4})(?!\w)', release.get('release_title', ''))
        compact = re.search(r'(?i)\bS(\d{1,3})[ ._-]*E0*1\s*[-–]\s*E?(\d{1,4})\s*(?:из|of|\()\s*(\d{1,4})(?!\w)', release.get('release_title', ''))
        if (single_season and season.isdigit() and compact and int(compact[1]) == int(season)
                and 0 < int(compact[2]) <= int(compact[3]) <= 1000):
            counts[int(season)] = int(compact[3])
            totals[int(season)] = max(totals.get(int(season), 0), int(compact[3]))
        if single_season and season.isdigit() and match and 0 < int(match[1]) <= int(match[2]) <= 1000:
            counts[int(season)] = max(counts.get(int(season), 0), int(match[2]))
            totals[int(season)] = max(totals.get(int(season), 0), int(match[2]))
        # A complete multi-season pack must prove both its declared total and
        # contiguous episode numbering in every declared season. Duplicate cuts
        # of one episode do not count as additional episodes.
        span = re.fullmatch(r'(\d+)\s*[-–]\s*(\d+)', str(release.get('season','')))
        if span and match and int(match[1]) == int(match[2]) and 0 < int(match[2]) <= 1000:
            first, last = map(int, span.groups())
            files = manifests.get(release['id'], [])
            numbers = {}
            for f in files:
                if f['season'] is not None and f['number'] is not None:
                    numbers.setdefault(f['season'], set()).add(f['number'])
            if (0 < first <= last <= 1000 and set(numbers) == set(range(first, last+1))
                    and sum(map(len, numbers.values())) == int(match[2])
                    and all(ns == set(range(1, len(ns)+1)) for ns in numbers.values())
                    and all(f['season'] is not None and f['number'] is not None for f in files)):
                for n, ns in numbers.items():
                    counts[n] = len(ns)
                    totals[n] = max(totals.get(n, 0), len(ns))
    # Real episode numbers provide a lower bound even when a title says 10/10.
    # Without any declared/external total, an observed last episode alone does
    # not prove that an ongoing season has finished.
    for files in manifests.values():
        for file in files:
            season, number = file['season'], file['number']
            if season in totals and number is not None and 0 < number <= 1000:
                totals[season] = max(totals[season], number)
    complete = {}
    for rid, files in manifests.items():
        complete[rid] = []
        for season, count in totals.items():
            numbers = {f['number'] for f in files if f['season'] == season and f['number'] is not None}
            expected = set(range(1, count+1))
            if count > 0 and numbers >= expected:
                complete[rid].append(season)
    return dict(works=sorted(groups.values(), key=lambda x: (x['season'] if x['season'] is not None else 9999, x['number'] if x['number'] is not None else 9999, x['name'])),
                complete_seasons=complete, season_totals=totals,
                indexed_releases=list(manifests), indexing=pending(store, releases),
                source_manifests=torrent_manifests.summaries(store, releases),
                dvd_sources=dvd.snapshot(store, releases, uid),
                media_sources=media,
                index_errors={rid: j['error'] for rid, j in jobs.items() if j['error']})


def refresh_season_totals(store, movie, connection=None):
    """Persist season-wide evidence in the background, including unopened cards."""
    if connection is not None:
        store = SimpleNamespace(connect=lambda: nullcontext(connection))
    with store.connect() as db:
        releases = [json.loads(r['data']) for r in db.execute('SELECT data FROM releases WHERE movie=?', (movie,))]
    if not releases:
        return
    totals = catalog(store, releases, [movie], '', ignore_derived=True)['season_totals']
    with store.connect() as db:
        db.execute("DELETE FROM season_metadata WHERE movie=? AND origin LIKE 'catalog:%'", (movie,))
        for season, total in totals.items():
            db.execute('INSERT OR IGNORE INTO season_metadata(movie,season,total,origin) VALUES (?,?,?,?)',
                       (movie, season, total, 'catalog:season-wide-v5'))
