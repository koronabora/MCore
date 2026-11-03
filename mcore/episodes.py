"""Stable episode identities across releases. Ambiguous files stay release-specific."""
import re
import json
import hashlib
from contextlib import nullcontext
from types import SimpleNamespace


SOURCE_CATALOG_VERSION = 3


def identify(name, release):
    normalized = name.replace('\\', '/')
    film = re.search(r'(?i)(?:фильм|film)\s*[._ -]*(\d{1,3})', normalized)
    part = re.search(r'(?i)(?:часть|part|серия)\s*[._ -]*(\d{1,3})', normalized)
    if release.get('cycle') and film:
        number = int(part[1]) if part else 1
        return f'film{int(film[1]):03}part{number:03}', int(film[1]), number
    if re.search(r'(?i)S\d+[ ._-]*E\d+(?:[ ._-]+E?\d+(?![\da-z])|E\d+)', normalized):
        return '', None, None
    # Some releases use ep.-06x13 for episode 6 of 13, not season 6/episode 13.
    numbered = re.search(r'(?i)\bep[._ -]+(\d{1,4})x(\d{1,4})(?!\d)', normalized.rsplit('/', 1)[-1])
    if numbered:
        ordinal = re.search(r'(?i)\b(\d{1,3})(?:st|nd|rd|th)[ ._-]+season\b', normalized)
        season_value = ordinal[1] if ordinal else release.get('season', '')
        if str(season_value).isdigit() and 0 < int(numbered[1]) <= int(numbered[2]):
            season, number = int(season_value), int(numbered[1])
            return f's{season:03}e{number:04}', season, number
    match = re.search(r'(?i)\bS(\d{1,3})[ ._-]*E(\d{1,4})(?!\d|[ ._-]*E\d)', normalized)
    if not match:
        match = re.search(r'(?i)\b(\d{1,3})x(\d{1,4})(?!\d)', normalized)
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


def register(store, release, torrent, files):
    if not files:
        return  # A failed/incomplete metadata refresh must not erase a manifest.
    with store.connect() as db:
        db.execute('DELETE FROM source_files WHERE release=?', (release['id'],))
        db.execute('DELETE FROM episode_files WHERE release=?', (release['id'],))
        for file in files:
            episode, season, number = identify(file['name'], release)
            if not release.get('series') and not episode:
                episode = 'movie' if len(files) == 1 else ''
            episode = episode or f"file:{torrent}:{file['index']}"
            data = dict(file, episode=episode, season=season, number=number, torrent=torrent, release=release['id'])
            db.execute('INSERT OR REPLACE INTO source_files VALUES (?,?,?)', (release['id'], file['index'], json.dumps(data)))
            db.execute('INSERT OR REPLACE INTO episode_files VALUES (?,?,?,?,?,?,?,?)',
                       (release['id'], torrent, file['index'], release['movie'], episode, season, number, file['name']))
        db.execute('INSERT INTO source_versions(release,revision) VALUES (?,1) ON CONFLICT(release) DO UPDATE SET revision=revision+1', (release['id'],))
    refresh_season_totals(store, release['movie'])


def version(store, releases, aliases, uid):
    ids = tuple(r['id'] for r in releases)
    marks = ','.join('?' for _ in ids) or 'NULL'
    movies = ','.join('?' for _ in aliases) or 'NULL'
    with store.connect() as db:
        revisions = [tuple(r) for r in db.execute(f'SELECT release,revision FROM source_versions WHERE release IN ({marks}) ORDER BY release', ids)]
        history = [tuple(r) for r in db.execute(f'SELECT movie,episode,updated FROM episode_history WHERE user=? AND movie IN ({movies}) ORDER BY movie,episode', (uid,*aliases))]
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


def catalog(store, releases, aliases, uid):
    """Works first; source lists are built only from inspected torrent manifests."""
    by_release = {r['id']: r for r in releases}
    placeholders = ','.join('?' for _ in by_release) or 'NULL'
    movie_placeholders = ','.join('?' for _ in aliases) or 'NULL'
    with store.connect() as db:
        rows = db.execute(f'SELECT release,file,data FROM source_files WHERE release IN ({placeholders})', tuple(by_release)).fetchall()
        history = db.execute(f'SELECT * FROM episode_history WHERE user=? AND movie IN ({movie_placeholders}) ORDER BY updated', (uid, *aliases)).fetchall()
        totals = {}
        for row in db.execute(f'SELECT * FROM season_metadata WHERE movie IN ({movie_placeholders})', aliases):
            totals[row['season']] = max(totals.get(row['season'], 0), row['total'])
        jobs = {r['release']: dict(r) for r in db.execute(f'SELECT * FROM source_index_jobs WHERE release IN ({placeholders})', tuple(by_release))}
        external = db.execute(f'SELECT * FROM external_episodes WHERE movie IN ({movie_placeholders})', aliases).fetchall()
    groups, manifests = {}, {}
    progress = {r['episode']: dict(r) for r in history if r['movie'] in aliases}
    latest = max(progress.values(), key=lambda r: r['updated'], default={}).get('episode', '')
    for row in external:
        key = row['episode']
        groups[key] = dict(id=key, season=row['season'], number=row['number'], name=f"Серия {row['number']}", external_id=row['external_id'], sources=[], position=0, completed=False, last_watched=key == latest)
        if key in progress: groups[key].update({k: progress[key][k] for k in ('position', 'duration', 'completed')})
    for row in rows:
        if row['release'] not in by_release:
            continue
        file = json.loads(row['data'])
        if (file.get('release') != row['release'] or file.get('index') != row['file']
                or by_release[row['release']].get('torrent_id') and file.get('torrent') != by_release[row['release']]['torrent_id']):
            continue
        # Reinterpret cached manifests as well as newly indexed torrents.
        identity, season, number = identify(file['name'], by_release[row['release']])
        if identity:
            for prior in (file['episode'], f"file:{file['torrent']}:{file['index']}"):
                if prior in progress and (identity not in progress or progress[prior]['updated'] > progress[identity]['updated']):
                    progress[identity] = progress[prior]
                if latest == prior:
                    latest = identity
            file.update(episode=identity, season=season, number=number)
            by_release[row['release']]['series'] = True
        manifests.setdefault(row['release'], []).append(file)
        key = file['episode']
        item = groups.setdefault(key, dict(id=key, season=file['season'], number=file['number'], name=file['name'], sources=[], position=0, completed=False, last_watched=key == latest))
        item['sources'].append(file)
        item['last_watched'] = key == latest
        if key in progress:
            item.update({k: progress[key][k] for k in ('position', 'duration', 'completed')})
    # A release's claimed total cannot override a larger season-wide total.
    declared = {}
    for release in releases:
        counts = declared.setdefault(release['id'], {})
        season = str(release.get('season', ''))
        manifest_seasons = {f['season'] for f in manifests.get(release['id'], []) if f['season'] is not None and f['season'] > 0}
        single_season = len(manifest_seasons) <= 1
        if not season:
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
        span = re.fullmatch(r'(\d+)\s*[-–]\s*(\d+)', season)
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
                index_errors={rid: j['error'] for rid, j in jobs.items() if j['error']})


def refresh_season_totals(store, movie, connection=None):
    """Persist season-wide evidence in the background, including unopened cards."""
    if connection is not None:
        store = SimpleNamespace(connect=lambda: nullcontext(connection))
    with store.connect() as db:
        releases = [json.loads(r['data']) for r in db.execute('SELECT data FROM releases WHERE movie=?', (movie,))]
    if not releases:
        return
    totals = catalog(store, releases, [movie], '')['season_totals']
    with store.connect() as db:
        for season, total in totals.items():
            db.execute('''INSERT INTO season_metadata(movie,season,total,origin) VALUES (?,?,?,?)
                ON CONFLICT(movie,season) DO UPDATE SET total=excluded.total,origin=excluded.origin
                WHERE excluded.total > season_metadata.total''', (movie, season, total, 'catalog:season-wide-v3'))
