import asyncio
from collections import deque
from contextlib import nullcontext
import hashlib
import json
import logging
import re
import time
import unicodedata
import httpx
from rapidfuzz.fuzz import WRatio
from .jackett import Jackett
from .metadata import Metadata, clean_description
from .images import ImageCache
from .identity import compatible, event_key, identity_name
from .relocation import moved
from . import episodes, series_numbering, tracker_control, rt_sections
from .jackett_gate import Deferred

log = logging.getLogger(__name__)


def number(value):
    try:
        return int(re.sub(r'[^0-9]', '', str(value)))
    except ValueError:
        return 0


def title_key(value):
    return re.sub(r'\W+', ' ', unicodedata.normalize('NFKC', value).casefold().replace('ё', 'е')).strip()


SEASON = re.compile(r'(?i)\b(?:s(\d{1,3}(?:-\d{1,3})?)(?:e\d+)?|(\d{1,3}(?:-\d{1,3})?)\s*сезон\w*|(?:сезоны?|seasons?)\s*[: .-]*([\d,-]+)|(\d{1,2})x\d+|сери[ияй]\s*[: .-]*\d+)')


def video_title(title):
    return not re.search(r'(?i)\b(?:ArtBook|Wallpapers?|OST|Soundtrack)\b|\[(?:JPG|PNG|BMP|PDF|EPUB|MP3|FLAC)(?:[/,\s\w]*)\]|Anime Creditless|Fan-Made Trailer|[,\[]\s*трейлер\b|русский фан-ролик', title)


def normalize(provider, row):
    title = str(row.get('Title') or row.get('Name') or row.get('title') or '').strip()
    rid = str(row.get('Id') or row.get('id') or '')
    if not rid.isdigit():
        link = str(row.get('link', ''))
        match = re.search(r'(?:[?&](?:t|id)=|/torrent/)(\d+)', link)
        rid = match[1] if match else ''
    if not title or not rid or not video_title(title):
        return None
    year = re.search(r'\b(?:19|20)\d{2}\b', str(row.get('Year') or title))
    season = SEASON.search(title)
    title_part = re.sub(r'\([^)]*(?:сезон|сери[яий]|\bS\d|\bseason)[^)]*\)', '', title, flags=re.I)
    outside_season = SEASON.search(title_part)
    title_part = title_part[:outside_season.start()] if outside_season else title_part
    title_part = re.sub(r'^(?:National Geographic|Discovery(?: Channel)?|BBC)\s*[.:\-]?\s+', '', title_part, flags=re.I)
    title_part = re.sub(r"(?i)\((?:режисс[её]рская версия|director'?s cut|IMAX(?: Edition)?|extended(?: cut| edition)?)\)", '', title_part)
    clean = re.split(r'\s*[\[(]|\s*/\s*|\b(?:19|20)\d{2}\b', title_part)[0].strip(' -./') or title
    aliases = [clean]
    bilingual = re.split(r'(?<=[а-яё])\s+(?=[A-Za-z])', clean, maxsplit=1, flags=re.I)
    if len(bilingual) == 2 and re.search('[а-яё]', bilingual[0], re.I):
        clean = bilingual[0].strip(' -./')
        aliases = bilingual
    # Preserve alternate-language titles for exact search, without treating every query as exact.
    before_year = re.split(r'\[|\b(?:19|20)\d{2}\b', title_part)[0]
    before_year = re.sub(r'\([^)]*(?:\)|$)', '', before_year)
    for part in before_year.split('/')[:8]:
        alias = re.split(r'[\[(]', part)[0].strip(' -./')
        if alias and alias not in aliases:
            aliases.append(alias)
    translated = re.search(r'\)\s+/?\s*([A-Za-z][A-Za-z0-9 .:\'’-]+?)\s*[-/]*\s*$', title_part)
    if translated:
        aliases.append(translated[1].strip(' -/'))
    aliases = [a for a in aliases if identity_name(a)]
    original = next((a for a in aliases if re.search('[a-z]', a, re.I) and not re.search('[а-яё]', a, re.I)), clean)
    canonical = title_key(original)
    cycle = bool(re.search(r'(?i)цикл фильмов|сборник фильмов|фильмы\s*[: ]*\d+\s*[-–]\s*\d+', title))
    series = cycle or bool(season) or bool(row.get('series')) or bool(re.search(r'(?i)\[TV\]|\bсериал\b|\b\d+\s+сери[яий]', title))
    anime = bool(re.search(r'(?i)\[TV\]|\bаниме\b|сёнэн', title))
    event = event_key(title)
    if event:
        canonical = event
        clean = title.split('[')[0].strip(' -/')
        aliases = [clean]
    # Unknown year is deliberately not merged across sources.
    identity = canonical + ':' + ('anime-series' if series and anime else 'series' if series else year[0] if year else provider + ':' + rid)
    resolution = re.search(r'\b(2160|1080|720|576|480)[piр]?\b', title, re.I)
    dimensions = re.search(r'\b\d{3,4}\s*[xх×]\s*(\d{3,4})\b', title, re.I)
    source = re.search(r'(?i)\b(?:UHD\s*BDRemux|BDRemux|BDRip|Blu-?Ray(?:\s*Remux)?|WEB-?DL|WEBRip|HDRip|HDTV|DVDRip|DVD[-59]?|CAMRip|TS)\b', title)
    numbering = series_numbering.parse(title)
    season_label = ','.join(map(str,numbering['seasons']))
    if len(numbering['seasons']) > 1 and numbering['seasons'] == list(range(numbering['seasons'][0],numbering['seasons'][-1]+1)):
        season_label = f"{numbering['seasons'][0]}-{numbering['seasons'][-1]}"
    return {'id': provider + ':' + rid, 'movie': hashlib.sha256(identity.encode()).hexdigest()[:24], 'parser_version': 7,
            'title_origin': row.get('TitleOrigin', 'indexer'),
            **({'tracker_title': title} if row.get('TitleOrigin') in ('tracker-list','tracker-detail') else {'indexer_title': title}),
            'numbering': numbering,
            'title_aliases': aliases,
            'provider': provider, 'source_id': rid, 'title': clean, 'release_title': title,
            'year': year[0] if year else '', 'director': '', 'description': '', 'poster': '',
            'resolution': resolution[1] + ('i' if resolution[0].lower().endswith('i') else 'p') if resolution else dimensions[0] if dimensions else '2160p' if re.search(r'(?i)\b(?:4K|UHD)\b', title) else 'N\\A',
            'series': series, 'cycle': cycle, 'season': season_label or (next((g for g in season.groups() if g), '') if season else ''),
            'size': str(row.get('Size') or row.get('size') or ''),
            'seeds': number(row.get('Seeds', row.get('seeds', 0))),
            'peers': number(row.get('Peers', row.get('peers', 0))),
            'availability_checked_at': time.time() if re.search(r'\d', str(row.get('Seeds', row.get('seeds', '')) or '')) or row.get('Seeds', row.get('seeds')) == 0 else 0,
            'magnet': row.get('Magnet') or row.get('magnet') or '',
            'release_url': ('https://rutracker.org/forum/viewtopic.php?t='+rid if provider=='rutracker' else 'https://kinozal.tv/details.php?id='+rid if provider=='kinozal' else ''),
            'audio': '', 'screenshots': [], 'checked_at': time.time()}


class Catalog:
    def __init__(self, store, config):
        self.store, self.config = store, config
        self.client = httpx.AsyncClient(base_url=config['torapi_url'], timeout=35, trust_env=False)
        self.limit = asyncio.Semaphore(4)
        self.sync_status = {}
        self.fresh_magnets = deque(maxlen=256)
        self.jackett = Jackett(config['jackett'] | ({'state_dir':config['state_dir']} if config.get('state_dir') else {})) if config.get('jackett') else None
        self.metadata = Metadata(config['jackett'] | ({'state_dir':config['state_dir']} if config.get('state_dir') else {})) if self.jackett else None
        self.detail_locks = {}
        self.refresh_tasks = set()
        self.movie_refresh = {}
        self.search_refresh = {}
        self.images = ImageCache(store)
        with store.connect() as db:
            recheck_images = not db.execute("SELECT 1 FROM sync_state WHERE key='lazy-images-057'").fetchone()
            # put() maintains current rows and both queues transactionally. After the
            # original backfill, only revisit legacy rows and newly enabled sources.
            legacy = '' if recheck_images else """ WHERE json_extract(data,'$.parser_version') IS NOT 7
                OR NOT EXISTS (SELECT 1 FROM source_index_jobs j WHERE j.release=releases.id)"""
            existing = [json.loads(row['data']) for row in db.execute('SELECT data FROM releases'+legacy)]
            image_rechecks = {old['id'] for old in existing if recheck_images and old['provider'] == 'rutracker'
                              and old.get('detail_verified') and not old.get('poster') and not old.get('screenshots')}
            if image_rechecks:
                db.execute("UPDATE sync_jobs SET completed=0,due=0 WHERE kind='detail' AND json_extract(payload,'$.release') IN (SELECT value FROM json_each(?))", (json.dumps(list(image_rechecks)),))
            # Reindex as one transaction; thousands of individual fsyncs delay API startup.
            for old in existing:
                if old['id'] in image_rechecks:
                    old['metadata_at'] = 0
                    db.execute('UPDATE releases SET data=? WHERE id=?', (json.dumps(old,ensure_ascii=False),old['id']))
                if 'availability_checked_at' not in old and (old.get('seeds', 0) > 0 or old.get('peers', 0) > 0):
                    old['availability_checked_at'] = old.get('checked_at', 0)
                    db.execute('UPDATE releases SET data=? WHERE id=?', (json.dumps(old,ensure_ascii=False),old['id']))
                description = clean_description(old.get('description', ''))
                if description != old.get('description', ''):
                    old['description'] = description
                    old['metadata_at'] = 0
                    db.execute('UPDATE releases SET data=? WHERE id=?', (json.dumps(old,ensure_ascii=False),old['id']))
                director = re.split(r'\s+(?:О фильме|О сериале|Описание|В ролях|Акт[её]ры|Жанр|Страна|Год выпуска)\s*:', old.get('director',''), maxsplit=1, flags=re.I)[0]
                if director != old.get('director',''):
                    old['director'] = director
                    db.execute('UPDATE releases SET data=? WHERE id=?', (json.dumps(old,ensure_ascii=False),old['id']))
                if not self.enabled(old) or old['provider'] == 'local' or old.get('parser_version') == 7:
                    continue
                parsed = normalize(old['provider'], {'Id': old['source_id'], 'Title': old['release_title'], 'series': old.get('detail_series')})
                if parsed:
                    updated = old | {k: parsed[k] for k in ('movie', 'title', 'resolution', 'series', 'season', 'title_aliases')}
                    updated['parser_version'] = 7
                    updated['metadata_at'] = 0
                    self.put(updated, db)
            if not db.execute("SELECT 1 FROM sync_state WHERE key='identity-reconcile-031'").fetchone():
                for row in db.execute('SELECT id FROM releases').fetchall():
                    item = json.loads(db.execute('SELECT data FROM releases WHERE id=?', (row['id'],)).fetchone()['data'])
                    if self.enabled(item):
                        self.put(item, db)
                db.execute("INSERT INTO sync_state VALUES ('identity-reconcile-031','done')")
            if not db.execute("SELECT 1 FROM sync_state WHERE key='search-index-051'").fetchone():
                db.execute('DELETE FROM release_search')
                db.execute('DELETE FROM release_search_keys')
                for row in db.execute('SELECT data FROM releases').fetchall():
                    item = json.loads(row['data'])
                    row_id = db.execute('INSERT INTO release_search(release,terms) VALUES (?,?)', (item['id'], self.search_terms(item))).lastrowid
                    db.execute('INSERT INTO release_search_keys VALUES (?,?)', (item['id'],row_id))
                db.execute("INSERT INTO sync_state VALUES ('search-index-051','done')")
            # Backfill the durable metadata queue, including releases never opened by a user.
            db.execute("INSERT OR IGNORE INTO sync_state VALUES ('lazy-images-057','done')")
            missing = '' if recheck_images else ' WHERE NOT EXISTS (SELECT 1 FROM source_index_jobs j WHERE j.release=releases.id)'
            for row in db.execute('SELECT data FROM releases'+missing):
                item = json.loads(row['data'])
                if self.enabled(item):
                    self.images.enqueue(item, db)
                    db.execute('INSERT OR IGNORE INTO source_index_jobs(release,due,completed) VALUES (?,?,CASE WHEN EXISTS(SELECT 1 FROM source_files WHERE release=?) THEN ? ELSE 0 END)',
                               (item['id'], time.time(), item['id'], time.time()))

    async def close(self):
        for task in self.refresh_tasks:
            task.cancel()
        await asyncio.gather(*self.refresh_tasks, return_exceptions=True)
        await self.images.close()
        await self.client.aclose()
        if self.jackett:
            await self.jackett.client.aclose()
            await self.metadata.client.aclose()

    def put(self, item, connection=None):
        with (nullcontext(connection) if connection is not None else self.store.connect()) as db:
            prior = db.execute('SELECT data FROM releases WHERE id=?', (item['id'],)).fetchone()
            if prior:
                old = json.loads(prior['data'])
                if (old.get('tracker_title') and item.get('title_origin') == 'indexer'
                        or old.get('title_origin') == 'tracker-detail' and item.get('title_origin') != 'tracker-detail'
                        or old.get('parser_version') == 7 and old.get('detail_verified') and 'metadata_at' not in item and not item.get('tracker_title')):
                    for field in ('title', 'release_title', 'title_aliases', 'movie', 'series', 'season', 'tracker_title', 'title_origin', 'numbering'):
                        if field not in old:
                            continue
                        item[field] = old[field]
                    item['detail_verified'] = old.get('detail_verified', False)
                if item.get('parser_version') == old.get('parser_version') and item['movie'] in old.get('movie_aliases', []):
                    item['movie'] = old['movie']
                item['movie_aliases'] = list(dict.fromkeys(old.get('movie_aliases', []) + [old['movie']]))
                item['search_queries'] = list(dict.fromkeys(item.get('search_queries', []) + old.get('search_queries', [])))[:16]
                for field in ('director', 'description', 'poster', 'magnet', 'download', 'release_url', 'audio', 'screenshots', 'size'):
                    item[field] = item.get(field) or old.get(field, '')
                if item.get('availability_checked_at', 0) < old.get('availability_checked_at', 0):
                    for field in ('seeds', 'peers', 'availability_checked_at'):
                        item[field] = old.get(field, 0)
                for field in ('metadata_at', 'dimensions', 'torrent_id', 'external_ids', 'screenshots_at', 'detail_series'):
                    if field not in item and field in old:
                        item[field] = old[field]
                if 'indexer_title' not in item and old.get('indexer_title'):
                    item['indexer_title'] = old['indexer_title']
                if item.get('dimensions') and ('не указано' in item['resolution'].lower() or item['resolution'] == 'N\\A'):
                    item['resolution'] = item['dimensions']
            before = item['movie']
            if prior and old.get('identity_version', 0) >= 3 and compatible(item, old):
                current = [json.loads(r['data']) for r in db.execute('SELECT data FROM releases WHERE movie=? AND id<>?', (old['movie'],item['id']))]
                if all(compatible(item, other) for other in current):
                    item['movie'] = old['movie']
                    before = item['movie']
            kind = 'anime' if re.search(r'(?i)\[TV\]|\bаниме\b|сёнэн', item['release_title']) else 'series' if item.get('series') else 'film'
            year = item.get('year', '') if kind == 'film' else ''
            aliases = {title_key(a) for a in item.get('title_aliases', [])+[item['title']] if identity_name(a)}
            ids = item.get('external_ids', {})
            strong = {f'{source}:{value}' for source, value in ids.items() if source in ('imdb', 'kinopoisk') and value}
            candidates = set()
            for alias in strong:
                candidates.update(r['movie'] for r in db.execute('SELECT movie FROM title_links WHERE alias=? AND kind=? AND year=?', (alias, kind, '')))
            for alias in aliases if year or kind == 'series' else set():
                candidates.update(r['movie'] for r in db.execute('SELECT movie FROM title_links WHERE alias=? AND kind=? AND year=?', (alias, kind, year)))
            if prior and old.get('identity_version', 0) >= 3 and item['movie'] == old['movie']:
                candidates.add(old['movie'])
            groups = {mid: [json.loads(r['data']) for r in db.execute('SELECT data FROM releases WHERE movie=?', (mid,))] for mid in candidates}
            groups = {mid: rows for mid, rows in groups.items() if rows and all(compatible(item, r) for r in rows)}
            identifiers = {k: {v} for k, v in ids.items()}
            for rows in groups.values():
                for other in rows:
                    for k, v in other.get('external_ids', {}).items():
                        identifiers.setdefault(k, set()).add(v)
            conflict = any(len(values) > 1 for values in identifiers.values())
            # Compatibility is not transitive: one bilingual/ID-rich release
            # cannot bridge incompatible members hidden behind representatives.
            group_rows = list(groups.values())
            conflict |= any(not compatible(a, b) for n, rows in enumerate(group_rows)
                            for others in group_rows[n+1:] for a in rows for b in others)
            if groups and not conflict:
                target = before if before in groups else sorted(groups)[0]
                item['movie'] = target
                for previous, rows in groups.items():
                    if previous == target:
                        continue
                    # This is a complete, compatibility-checked current card move,
                    # not an ambiguous split. Keep its active URL usable even if
                    # an older split had retired that same ID.
                    outside = db.execute("SELECT 1 FROM releases WHERE movie NOT IN ("+
                        ','.join('?' for _ in groups)+") AND EXISTS (SELECT 1 FROM json_each(releases.data,'$.movie_aliases') WHERE value=?) LIMIT 1",
                        (*groups,previous)).fetchone()
                    if not outside:
                        db.execute('DELETE FROM retired_movie_aliases WHERE alias=?',(previous,))
                    for other in rows:
                        other['movie'] = target
                        other['movie_aliases'] = list(dict.fromkeys(other.get('movie_aliases', [])+[previous]))
                        db.execute('UPDATE releases SET movie=?,data=? WHERE id=?', (target,json.dumps(other,ensure_ascii=False),other['id']))
                        moved(db, other['id'], previous, target)
                    db.execute('INSERT OR IGNORE INTO title_links SELECT alias,kind,year,? FROM title_links WHERE movie=?', (target,previous))
                    db.execute('DELETE FROM title_links WHERE movie=?', (previous,))
                    item['movie_aliases'] = list(dict.fromkeys(item.get('movie_aliases', [])+[previous]))
            elif not candidates and strong:
                item['movie'] = hashlib.sha256((kind+':'+sorted(strong)[0]).encode()).hexdigest()[:24]
            occupied = [json.loads(r['data']) for r in db.execute('SELECT data FROM releases WHERE movie=? AND id<>?', (item['movie'], item['id']))]
            if any(not compatible(item, other) for other in occupied):
                item['movie'] = hashlib.sha256(('isolated:'+item['id']).encode()).hexdigest()[:24]
            if before != item['movie']:
                item['movie_aliases'] = list(dict.fromkeys(item.get('movie_aliases', [])+[before]))
            item['movie_aliases'] = [alias for alias in item.get('movie_aliases', [])
                                     if not db.execute('SELECT 1 FROM retired_movie_aliases WHERE alias=?', (alias,)).fetchone()
                                     and (alias == item['movie'] or all(compatible(item, json.loads(r['data']))
                                         for r in db.execute('SELECT data FROM releases WHERE movie=? AND id<>?', (alias,item['id']))))]
            item['identity_version'] = 3
            item['description'] = clean_description(item.get('description', ''))
            db.execute('''INSERT INTO releases(id,movie,data,updated) VALUES (?,?,?,?)
                ON CONFLICT(id) DO UPDATE SET movie=excluded.movie,data=excluded.data,updated=excluded.updated''',
                       (item['id'], item['movie'], json.dumps(item, ensure_ascii=False,separators=(',',':')), time.time()))
            if prior and old['movie'] != item['movie']:
                moved(db, item['id'], old['movie'], item['movie'])
            self.images.enqueue(item, db)
            if not prior or self.search_terms(old) != self.search_terms(item):
                db.execute('DELETE FROM release_search WHERE rowid=(SELECT row_id FROM release_search_keys WHERE release=?)', (item['id'],))
                row_id = db.execute('INSERT INTO release_search(release,terms) VALUES (?,?)', (item['id'], self.search_terms(item))).lastrowid
                db.execute('INSERT OR REPLACE INTO release_search_keys VALUES (?,?)', (item['id'],row_id))
            if self.enabled(item):
                db.execute('INSERT OR IGNORE INTO source_index_jobs(release,due) VALUES (?,?)', (item['id'], time.time()))
                # Changed torrent identity or contents require a new manifest; counters do not.
                if prior and any(item.get(k) != old.get(k) for k in ('magnet', 'torrent_id', 'size', 'release_title')):
                    db.execute('DELETE FROM source_prepared WHERE release=?',(item['id'],))
                    db.execute("UPDATE source_index_jobs SET completed=0,attempts=0,due=?,error='' WHERE release=?", (time.time(), item['id']))
            for alias in aliases:
                db.execute('INSERT OR IGNORE INTO title_links VALUES (?,?,?,?)', (alias, kind, year, item['movie']))
            for alias in strong:
                db.execute('INSERT OR IGNORE INTO title_links VALUES (?,?,?,?)', (alias, kind, '', item['movie']))
            if prior and old['movie'] != item['movie'] and not db.execute('SELECT 1 FROM releases WHERE movie=? LIMIT 1', (old['movie'],)).fetchone():
                db.execute('DELETE FROM title_links WHERE movie=?', (old['movie'],))
            elif prior and old['movie'] != item['movie']:
                db.execute('INSERT OR IGNORE INTO retired_movie_aliases VALUES (?)', (old['movie'],))
        if item.get('series') and (not prior or any(item.get(k) != old.get(k) for k in ('movie', 'season', 'release_title'))):
            episodes.refresh_season_totals(self.store, item['movie'], connection=connection)

    async def provider_search(self, provider, query):
        if provider not in self.config['providers']:
            return None
        try:
            async with self.limit:
                if self.jackett:
                    rows = await self.jackett.search(provider, query)
                    with self.store.connect() as db:
                        for row in rows:
                            item = normalize(provider, row)
                            if item:
                                item.update(download=row['download'], description=row['description'], poster=row['poster'],
                                            search_queries=[query.casefold()] if query else [])
                                self.put(item, db)
                    return None
                response = await self.client.get('/api/search/title/' + provider, params={'query': query})
                if response.status_code == 400:
                    return None
                response.raise_for_status()
                rows = response.json()
                if not isinstance(rows, list):
                    raise ValueError('Unexpected provider response')
                for row in rows:
                    item = normalize(provider, row)
                    if item:
                        self.put(item)
            return None
        except (tracker_control.TrackerPaused, Deferred):
            raise
        except (httpx.HTTPError, ValueError, TypeError):
            log.warning('Provider search unavailable: %s', provider)
            return provider

    @staticmethod
    def search_terms(item):
        return title_key(' '.join(item.get('title_aliases', [])+[item['title']]+item.get('search_queries', [])))

    @staticmethod
    def _fuzzy_ids(db, query):
        from rapidfuzz.distance import DamerauLevenshtein
        words = sorted(set(query.split()), key=lambda w:(-len(w),w))[:5]
        db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS temp.words USING fts5vocab(main,release_search,'row')")
        tokens = set(words)
        for word in words[:2]:
            if len(word)<3:
                continue
            prefix = word[:2]
            for term, in db.execute('SELECT term FROM words WHERE term>=? AND term<? LIMIT 12000',
                                    (prefix,prefix+'\U0010ffff')):
                if DamerauLevenshtein.distance(term,word,score_cutoff=1)<=1:
                    tokens.add(term)
            # Include a typo in the first letter without scanning the vocabulary.
            alphabet = 'абвгдежзийклмнопрстуфхцчшщъыьэюя' if 'а'<=word[-1]<='я' else 'abcdefghijklmnopqrstuvwxyz'
            variants = [letter+word[1:] for letter in alphabet]+[word[1:],word[1]+word[0]+word[2:]]
            tokens.update(r[0] for r in db.execute('SELECT term FROM words WHERE term IN ('+
                          ','.join('?' for _ in variants)+')',variants))
        ids = []
        match = ' OR '.join('"'+w+'"' for w in sorted(tokens))
        for row in db.execute('SELECT release,terms FROM release_search WHERE release_search MATCH ? LIMIT 8000',(match,)):
            if WRatio(query,row['terms'],score_cutoff=75):
                ids.append(row['release'])
                if len(ids)==2000:
                    break
        return ids

    def movies(self, query=''):
        query_key = title_key(query)
        query_words = query_key.split()
        with self.store.connect() as db:
            def visible(sql,args=()):
                rows=db.execute(sql,args).fetchall()
                return rt_sections.visible_rows(db,rows) if rows and 'rutracker' in self.config['providers'] else rows
            if query_words:
                match = ' AND '.join('"'+word+'"*' for word in query_words)
                rows = visible('SELECT id,data FROM releases WHERE id IN (SELECT release FROM release_search WHERE release_search MATCH ?) ORDER BY updated DESC', (match,))
                # Keep fuzzy matching for misspellings, but avoid parsing the entire catalog for normal searches.
                if not rows:
                    # Restrict typo recovery to indexed title tokens, including
                    # one edit near the beginning, without materialising all releases.
                    ids = self._fuzzy_ids(db,query_key)
                    rows = visible('SELECT id,data FROM releases WHERE id IN ('+(','.join('?' for _ in ids) or 'NULL')+') ORDER BY updated DESC', ids)
            else:
                rows = visible('SELECT id,data FROM releases ORDER BY updated DESC LIMIT 2000')
        grouped = {}
        for row in rows:
            item = json.loads(row['data'])
            if not self.enabled(item):
                continue
            names = {title_key(t) for t in item.get('title_aliases', []) + [item['title']]}
            exact = bool(query_words) and query_key in names
            keyword_match = bool(query_words) and any(all(word in name.split() for word in query_words) for name in names)
            score = max((WRatio(query_key, name) for name in names), default=0) if query else 100
            if keyword_match:
                score = 120 if query_key in names else 110
            if query and query.casefold() in item.get('search_queries', []):
                score = max(score, 75)
            if query and score < 75:
                continue
            mid = item['movie']
            if mid not in grouped:
                grouped[mid] = {k: item[k] for k in ('title', 'year', 'director', 'description')}
                grouped[mid].update(id=mid, releases=[], score=score, exact=exact, keyword_match=keyword_match, series=item.get('series', False))
            grouped[mid]['score'] = max(grouped[mid]['score'], score)
            grouped[mid]['exact'] |= exact
            grouped[mid]['keyword_match'] |= keyword_match
            grouped[mid]['animated'] = grouped[mid].get('animated', False) or self.animated(item)
            for field in ('description', 'director'):
                if not grouped[mid][field] and item.get(field):
                    grouped[mid][field] = item[field]
            grouped[mid]['releases'].append(self.source_public(item))
        return sorted(grouped.values(), key=lambda m: (not m['exact'], not m['keyword_match'], -m['score'], m['series'], m['title']))[:100]

    @staticmethod
    def public(item):
        result = {k: v for k, v in item.items() if k not in ('magnet', 'poster', 'screenshots', 'download', 'torrent_data', 'search_queries')}
        if not result.get('resolution') or 'не указано' in result['resolution'].lower(): result['resolution'] = item.get('dimensions') or 'N\\A'
        result['animated'] = Catalog.animated(item)
        return result

    def source_public(self, item):
        result = self.public(item)
        checked = item.get('availability_checked_at', 0)
        # Old releases predate explicit known/unknown counters. Positive counts
        # prove an observation; legacy zeros may have been parser defaults.
        if not checked and (item.get('seeds', 0) > 0 or item.get('peers', 0) > 0):
            checked = item.get('checked_at', 0)
        result.update(availability_checked_at=checked, availability_known=bool(checked),
                      swarm_stale=not checked or checked < time.time()-1800)
        return result

    def background(self, key, mapping, operation, cooldown=60):
        previous = mapping.get(key)
        if previous and (not previous[1].done() or time.monotonic()-previous[0] < cooldown):
            return previous[1]
        async def run():
            try:
                await operation()
            except (Deferred, tracker_control.TrackerPaused):
                log.debug('Background catalog refresh deferred: %s', key)
            except Exception:
                log.exception('Background catalog refresh failed: %s', key)
        task = asyncio.create_task(run())
        mapping[key] = (time.monotonic(), task)
        self.refresh_tasks.add(task)
        task.add_done_callback(self.refresh_tasks.discard)
        for old, value in list(mapping.items()):
            if value[1].done() and time.monotonic()-value[0] > 600:
                del mapping[old]
        return task

    def refresh_search(self, query):
        async def refresh():
            await asyncio.gather(*(asyncio.wait_for(self.provider_search(p,query),180) for p in self.config['providers']), return_exceptions=True)
        self.background(query,self.search_refresh,refresh)

    @staticmethod
    def animated(item):
        return bool(item.get('animated') or re.search(r'(?i)мульт|animation|animated|аниме|\[TV\]', item.get('release_title', '')+' '+item.get('description', '')))

    def release(self, rid):
        with self.store.connect() as db:
            row = db.execute('SELECT data FROM releases WHERE id=?', (rid,)).fetchone()
        item = json.loads(row['data']) if row else None
        return item if item and self.enabled(item) else None

    def enabled(self, item):
        return item['provider'] == 'local' or (item['provider'] in self.config['providers'] and video_title(item.get('release_title', '')))

    def movie_releases(self, mid):
        with self.store.connect() as db:
            retired = {r[0] for r in db.execute('SELECT alias FROM retired_movie_aliases')}
            def safe(items):
                for item in items:
                    item['movie_aliases'] = [a for a in item.get('movie_aliases',[]) if a not in retired]
                return items
            items = [json.loads(row['data']) for row in db.execute('SELECT data FROM releases WHERE movie=?', (mid,))]
            current = [i for i in items if self.enabled(i)]
            if current:
                return safe(current)
            if db.execute('SELECT 1 FROM retired_movie_aliases WHERE alias=?', (mid,)).fetchone():
                return []
            aliases = [json.loads(row['data']) for row in db.execute("SELECT data FROM releases WHERE EXISTS (SELECT 1 FROM json_each(releases.data, '$.movie_aliases') WHERE value=?)", (mid,))]
            identities = {i['movie'] for i in aliases if self.enabled(i)}
            if len(identities) != 1:
                return []
            rows = db.execute('SELECT data FROM releases WHERE movie IN (' + ','.join('?' for _ in identities) + ')', tuple(identities))
            return safe([i for row in rows if self.enabled(i := json.loads(row['data']))])

    def store_detail(self, rid, detail):
        # A tracker response may arrive after a newer search or availability update.
        item = self.release(rid)
        if not item:
            return None
        if not detail.get('detail_title'):
            raise ValueError('Tracker title missing; retain cached release')
        item.update({k:v for k,v in detail.items() if v and k != 'detail_title'})
        parsed = normalize(item['provider'], {'Id': item['source_id'], 'Title': detail['detail_title'],
                           'series': item.get('detail_series'), 'TitleOrigin': 'tracker-detail'})
        if parsed:
            for field in ('title', 'title_aliases', 'movie', 'series', 'season', 'release_title', 'tracker_title', 'title_origin', 'numbering'):
                item[field] = parsed[field]
        item['metadata_at'] = time.time()
        item['detail_verified'] = True
        self.put(item)
        if (item.get('magnet') or '').startswith('magnet:'):
            self.fresh_magnets.append(rid)
        return item

    async def detail(self, rid):
        item = self.release(rid)
        if item is None:
            return None
        if item['provider'] == 'local':
            return item
        if self.jackett:
            if item.get('metadata_at', 0) < time.time()-86400:
                lock = self.detail_locks.setdefault(rid, asyncio.Lock())
                async with lock:
                    item = self.release(rid)
                    if not item:
                        return None
                    if item.get('metadata_at', 0) < time.time()-86400:
                        try:
                            detail = await self.metadata.detail(item['provider'], item['source_id'])
                            return self.store_detail(rid, detail)
                        except (tracker_control.TrackerPaused, Deferred):
                            raise
                        except (httpx.HTTPError, ValueError, KeyError):
                            item = self.release(rid)
                            if not item or item.get('metadata_at',0) >= time.time()-86400:
                                return item
                            item['metadata_at'] = time.time()-86400+900
                        self.put(item)
            return item
        try:
            async with self.limit:
                response = await self.client.get('/api/search/id/' + item['provider'], params={'query': item['source_id']})
                response.raise_for_status()
                data = response.json()
            row = data[0] if isinstance(data, list) else data
            for dest, source in [('description', 'Description'), ('director', 'Directer'),
                                 ('poster', 'Poster'), ('audio', 'Audio'), ('magnet', 'Magnet')]:
                item[dest] = row.get(source) or item.get(dest, '')
            screenshots = row.get('Screenshots')
            if isinstance(screenshots, list):
                item['screenshots'] = [s for s in screenshots if isinstance(s, str)][:3]
            if not item['magnet'] and re.fullmatch('[a-fA-F0-9]{40}', str(row.get('Hash', ''))):
                item['magnet'] = 'magnet:?xt=urn:btih:' + row['Hash']
            # Detail responses do not always contain swarm counters; do not invent them.
            if 'Seeds' in row:
                item['seeds'] = number(row['Seeds'])
            if 'Peers' in row:
                item['peers'] = number(row['Peers'])
            self.put(item)
        except (httpx.HTTPError, ValueError, TypeError, IndexError):
            log.warning('Provider detail unavailable: %s', rid)
        return item

    async def movie(self, mid):
        items = self.movie_releases(mid)
        if not items:
            return None
        self.background(mid, self.movie_refresh, lambda: self.refresh_movie(mid), cooldown=300)
        return self.movie_snapshot(mid, items)

    def movie_snapshot(self, mid, items=None):
        items = items or self.movie_releases(mid)
        if not items:
            return None
        best = max(items, key=lambda i: len(i.get('description', '')))
        with self.store.connect() as db:
            retired = {r[0] for r in db.execute('SELECT alias FROM retired_movie_aliases')}
        return {'id': mid, 'catalog_identity_version': 3, 'series': any(i.get('series') for i in items), 'animated': any(self.animated(i) for i in items), **{k: best[k] for k in ('title', 'year', 'director', 'description')},
                'releases': [self.source_public(i) for i in items],
                'aliases': list({mid, *(a for i in items for a in i.get('movie_aliases', []) if a and a not in retired), *(i['movie'] for i in items)})}

    async def refresh_movie(self, mid):
        items = self.movie_releases(mid)
        if not items:
            return
        async def refresh(provider):
            try:
                return await asyncio.wait_for(self.provider_search(provider, items[0]['title']), timeout=150)
            except TimeoutError:
                return provider
        providers = {i['provider'] for i in items if i['provider'] in self.config['providers']}
        # One useful detail per card is enough for its poster and synopsis.
        if not any(i.get('description') and i.get('poster') for i in items):
            for item in sorted(items, key=lambda i: (i['provider'] != 'kinozal', -i.get('seeds', 0)))[:2]:
                try:
                    detailed = await asyncio.wait_for(self.detail(item['id']), timeout=80)
                except TimeoutError:
                    continue
                if detailed and detailed.get('description') and detailed.get('poster'):
                    break
        # Persist refreshed counters before the next client poll reads them.
        await asyncio.gather(*(refresh(p) for p in providers))

    async def refresh_screenshots(self, rid):
        item = self.release(rid)
        if item and not item.get('screenshots') and item['provider'] == 'kinozal' and self.metadata:
            screenshots = await self.metadata.screenshots(item['provider'], item['source_id'])
            # Re-read after network I/O so newer counters/details are preserved.
            item = self.release(rid)
            if item:
                item['screenshots'] = screenshots or item.get('screenshots', [])
                item['screenshots_at'] = time.time()
                self.put(item)

    async def enrich(self, movies):
        async def one(movie):
            releases = self.movie_releases(movie['id'])
            if any(r.get('description') and r.get('director') and r.get('poster') for r in releases):
                return
            best = sorted(releases, key=lambda r: (r['provider'] != 'kinozal', -r.get('seeds', 0)))
            if best:
                try:
                    await asyncio.wait_for(self.detail(best[0]['id']), 20)
                except TimeoutError:
                    pass
        await asyncio.gather(*(one(movie) for movie in movies[:12]))

    async def synchronize(self):
        from .sync import Synchronizer
        await Synchronizer(self).run()
