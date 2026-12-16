import asyncio
from collections import defaultdict, deque
from contextlib import asynccontextmanager
import json
import hashlib
import time
import re
from pathlib import PurePath
from urllib.parse import quote
import httpx
from fastapi import FastAPI, Depends, Header, HTTPException, Query, Request
from fastapi.responses import Response, StreamingResponse, FileResponse
from starlette.background import BackgroundTask
from pydantic import BaseModel, Field
from .config import load
from .store import Store
from .catalog import Catalog
from .torrents import Torrents, byte_range
from .inspection import Inspection
from .remux import Remux, Busy as RemuxBusy
from . import dvd
from . import media_sources
from . import episodes
from . import telemetry
from . import updates
from .source_index import SourceIndex
from .workers import supervise
from .priority import user_work
from .tracker_control import TrackerPaused
from .jackett_gate import Deferred


@asynccontextmanager
async def lifespan(app):
    config = load()
    app.state.store = Store(config['state_dir'])
    # Keep SQLite's WAL and SHM files available to the read-only monitor
    # between short-lived connections. Never pin a read transaction.
    wal_anchor = app.state.store.connect()
    wal_anchor.execute('SELECT 1 FROM sqlite_schema LIMIT 1').fetchall()
    app.state.catalog = Catalog(app.state.store, config)
    app.state.torrents = Torrents(app.state.store, config)
    app.state.inspection = Inspection(app.state.torrents, config['state_dir'])
    app.state.remux = Remux(app.state.torrents)
    app.state.dvd = dvd.DVDs(app.state.store, app.state.torrents, config['state_dir'])
    app.state.media_sources = media_sources.MediaSources(app.state.store, app.state.torrents, config['state_dir'])
    async def index_start(rid):
        return (await start(Start(release=rid), uid='indexer'))['id']
    app.state.source_index = SourceIndex(app.state.store, app.state.catalog, app.state.torrents, index_start)
    directory = app.state.store.path.parent
    tasks = [asyncio.create_task(supervise('catalog', app.state.catalog.synchronize, directory)), asyncio.create_task(app.state.catalog.images.run()), asyncio.create_task(app.state.torrents.maintain()), asyncio.create_task(app.state.torrents.alerts()), asyncio.create_task(supervise('source-index', app.state.source_index.run, directory)), asyncio.create_task(telemetry.publish(app.state.torrents, config['state_dir']))]
    tasks.append(asyncio.create_task(app.state.dvd.run()))
    tasks.append(asyncio.create_task(app.state.media_sources.run()))
    try:
        yield
    finally:
        wal_anchor.close()
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    await app.state.remux.close()
    await app.state.inspection.close()
    await app.state.catalog.close()
    app.state.torrents.session.pause()


app = FastAPI(title='MCore', version='0.5.1', docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
attempts = defaultdict(deque)


@app.middleware('http')
async def user_priority(request: Request, call_next):
    path = request.url.path
    foreground = path == '/v1/search' or path.startswith('/v1/movies/') or (path == '/v1/torrents' and request.method == 'POST')
    with user_work(foreground):
        return await call_next(request)


@app.middleware('http')
async def limits(request: Request, call_next):
    if int(request.headers.get('content-length', '0')) > 16384:
        return Response(status_code=413)
    if request.url.path in ('/v1/pair', '/v1/search'):
        now = time.monotonic()
        for key in list(attempts):
            if not attempts[key] or attempts[key][-1] < now-60:
                del attempts[key]
        key = (request.client.host, request.url.path)
        queue = attempts[key]
        while queue and queue[0] < now-60:
            queue.popleft()
        if len(queue) >= 30:
            return Response(status_code=429, headers={'Retry-After': '60'})
        queue.append(now)
    response = await call_next(request)
    response.headers['Cache-Control'] = 'no-store'
    response.headers['X-Content-Type-Options'] = 'nosniff'
    return response


def user(authorization: str = Header(default='')):
    if not authorization.startswith('Bearer '):
        raise HTTPException(401, 'Authentication required')
    uid = app.state.store.authenticate(authorization[7:])
    if not uid:
        raise HTTPException(401, 'Invalid or revoked key')
    return uid


class Pair(BaseModel):
    token: str = Field(min_length=32, max_length=100)
    device: str = Field(default='', max_length=128)


@app.post('/v1/pair')
def pair(body: Pair):
    result = app.state.store.redeem(body.token, body.device)
    if not result:
        raise HTTPException(401, 'Invitation expired or already used')
    return result


@app.get('/v1/health')
def health(uid=Depends(user)):
    return {'status': 'ok', 'service': 'MCore', 'version': app.version, 'sync': app.state.catalog.sync_status}


@app.get('/v1/app-update')
def app_update(uid=Depends(user)):
    return updates.latest(app.state.catalog.config['state_dir'])


@app.get('/')
def download_latest_app():
    state_dir = app.state.catalog.config['state_dir']
    release = updates.latest(state_dir)
    if not release['version_code']:
        raise HTTPException(404, 'No APK published yet')
    version = re.sub(r'[^a-zA-Z0-9._-]', '_', release['version_name'])
    return FileResponse(updates.artifact(state_dir, release['sha256']),
                        media_type='application/vnd.android.package-archive', filename=f'MApp-{version}.apk')


@app.get('/v1/app-update/{digest}.apk')
def app_update_apk(digest: str, uid=Depends(user)):
    return FileResponse(updates.artifact(app.state.catalog.config['state_dir'], digest),
                        media_type='application/vnd.android.package-archive', filename='MApp.apk')


@app.get('/v1/search')
async def search(q: str = Query(min_length=1, max_length=150), live: bool = True, uid=Depends(user)):
    q = q.strip()
    if not q:
        raise HTTPException(400, 'Empty query')
    catalog = app.state.catalog
    if live:
        with app.state.store.connect() as db:
            db.execute('INSERT OR REPLACE INTO queries VALUES (?,?,?)', (uid, q, time.time()))
    if live:
        catalog.refresh_search(q)
    movies = await asyncio.to_thread(catalog.movies, q)
    refreshing = q in catalog.search_refresh and not catalog.search_refresh[q][1].done()
    return {'movies': movies, 'unavailable_providers': [], 'refreshing': refreshing}


@app.get('/v1/movies/{mid}')
async def movie(mid: str, uid=Depends(user)):
    # Index known sources while refreshing counters and the card's description.
    app.state.source_index.schedule(app.state.catalog.movie_releases(mid))
    result = await app.state.catalog.movie(mid)
    if result is None:
        raise HTTPException(404, 'Movie not found')
    aliases = result.get('aliases', [mid])
    with app.state.store.connect() as db:
        row = db.execute('SELECT position,torrent,file FROM history WHERE user=? AND movie IN (' + ','.join('?' for _ in aliases) + ') ORDER BY updated DESC LIMIT 1', (uid, *aliases)).fetchone()
    result['position'] = row['position'] if row else 0
    result['resume'] = {'torrent': row['torrent'], 'file': row['file']} if row and row['torrent'] else None
    if result['resume']:
        result['resume']['release'] = next((i['id'] for i in app.state.catalog.movie_releases(mid) if i.get('torrent_id') == row['torrent']), '')
    result['episodes'] = episodes.listing(app.state.store, aliases, uid)
    releases = app.state.catalog.movie_releases(mid)
    app.state.source_index.schedule(releases)
    result.update(episodes.catalog(app.state.store, releases, aliases, uid))
    result['releases'] = [app.state.catalog.source_public(r) for r in releases]
    result['sources_version'] = episodes.version(app.state.store, releases, aliases, uid)
    return result


@app.get('/v1/movies/{mid}/sources')
async def movie_sources(mid: str, since: str = '', uid=Depends(user)):
    releases = app.state.catalog.movie_releases(mid)
    if not releases:
        raise HTTPException(404, 'Movie not found')
    catalog = app.state.catalog
    catalog.background(mid, catalog.movie_refresh, lambda: catalog.refresh_movie(mid), cooldown=300)
    app.state.source_index.schedule(releases)
    aliases = list({mid, *(r['movie'] for r in releases), *(a for r in releases for a in r.get('movie_aliases', []))})
    version = episodes.version(app.state.store, releases, aliases, uid)
    result = {'unchanged': True, 'indexing': episodes.pending(app.state.store,releases)} if since == version else episodes.catalog(app.state.store, releases, aliases, uid)
    if since == version:
        result['availability'] = [{k:v for k,v in app.state.catalog.source_public(r).items() if k in ('id','seeds','peers','availability_known','availability_checked_at','swarm_stale')} for r in releases]
    else:
        result['releases'] = [app.state.catalog.source_public(r) for r in releases]
        snapshot = catalog.movie_snapshot(mid, releases)
        result.update({k: snapshot[k] for k in ('title', 'year', 'director', 'description', 'series', 'animated', 'catalog_identity_version')})
    result['sources_version'] = version
    return result


@app.get('/v1/releases/{rid}/manifest')
async def release_manifest(rid: str, offset: int = Query(default=0, ge=0), limit: int = Query(default=500, ge=1, le=1000), uid=Depends(user)):
    release = app.state.catalog.release(rid)
    if not release:
        raise HTTPException(404, 'Release not found')
    with app.state.store.connect() as db:
        row = db.execute('SELECT torrent,data,updated FROM torrent_manifests WHERE release=?', (rid,)).fetchone()
    if not row or release.get('torrent_id') and row['torrent'] != release['torrent_id']:
        return {'release':rid, 'metadata_ready':False, 'files':[]}
    data = json.loads(row['data'])
    files = data.pop('files')
    return dict(data, release=rid, metadata_ready=True, updated=row['updated'],
                total_files=len(files), offset=offset, files=files[offset:offset+limit])


@app.get('/v1/index-status')
def index_status(uid=Depends(user)):
    from .sync import Synchronizer
    return Synchronizer(app.state.catalog).progress()


@app.get('/v1/library/match')
def match_saved(name: str = Query(min_length=1, max_length=500), uid=Depends(user)):
    """Conservative catalog-only association for legacy files without a sidecar."""
    stem = PurePath(name).stem.replace('.', ' ')
    year = re.search(r'\b(?:19|20)\d{2}\b', stem)
    title = re.split(r'(?i)[\[(]|\b(?:19|20)\d{2}\b|\bs\d{1,3}e\d+\b|\b\d{1,2}x\d+\b|\b(?:BDRip|WEB-DL|WEBRip|HDRip|1080p|720p|2160p)\b', stem)[0].strip(' -_')
    if not title:
        return {'movie': None}
    choices = [m for m in app.state.catalog.movies(title) if m['exact'] and (not year or m['year'] == year[0])]
    return {'movie': choices[0] if len(choices) == 1 else None}


@app.get('/v1/home')
def home(uid=Depends(user)):
    with app.state.store.connect() as db:
        queries = [r['query'] for r in db.execute('SELECT query FROM queries WHERE user=? ORDER BY updated DESC LIMIT 8', (uid,))]
        history = []
        seen = set()
        for row in db.execute('SELECT * FROM history WHERE user=? ORDER BY updated DESC LIMIT 30', (uid,)):
            releases = app.state.catalog.movie_releases(row['movie'])
            if releases:
                item = releases[0]
                identity = tuple(sorted(i['id'] for i in releases))
                if identity in seen:
                    continue
                seen.add(identity)
                history.append({'id': row['movie'], 'title': item['title'], 'year': item['year'], 'director': item.get('director',''),
                                'series': item.get('series',False), 'animated': any(app.state.catalog.animated(r) for r in releases), 'position': row['position']})
    return {'queries': queries, 'history': history}


@app.get('/v1/movies/{mid}/poster')
async def poster(mid: str, uid=Depends(user)):
    items = app.state.catalog.movie_releases(mid)
    url = next((item['poster'] for item in items if item.get('poster')), None)
    if not url:
        catalog = app.state.catalog
        catalog.background(mid, catalog.movie_refresh, lambda: catalog.refresh_movie(mid), cooldown=300)
        raise HTTPException(404, 'Poster unavailable')
    urls = list(dict.fromkeys([url]+[i['poster'] for i in app.state.catalog.movie_releases(mid) if i.get('poster')]))
    content = None
    cache = app.state.catalog.images
    for candidate in urls:
        cached = await cache.cached(candidate, 'poster')
        if cached:
            content, media_type = cached
            break
    if content is None:
        for candidate in urls[:3]:
            try:
                content, media_type = await cache.get(candidate, 'poster')
                break
            except (ValueError, OSError, TimeoutError, httpx.HTTPError):
                continue
    if content is None:
        raise HTTPException(502, 'Poster source unavailable')
    director = next((item.get('director') for item in app.state.catalog.movie_releases(mid) if item.get('director')), '')
    return Response(content, media_type=media_type, headers={'X-MCore-Director': quote(director)})


@app.get('/v1/releases/{rid}/screenshots/{index}')
async def screenshot(rid: str, index: int, uid=Depends(user)):
    if not 0 <= index <= 2:
        raise HTTPException(404, 'Screenshot not found')
    release = app.state.catalog.release(rid)
    if not release:
        raise HTTPException(404, 'Release not found')
    try:
        sources = release.get('screenshots') or []
        if not sources and release['provider'] != 'local':
            catalog = app.state.catalog
            catalog.background('screens:'+rid, catalog.movie_refresh,
                               lambda: catalog.refresh_screenshots(rid), cooldown=900)
        if index < len(sources):
            content, media_type = await app.state.catalog.images.get(sources[index], 'screenshot')
        else:
            content, media_type = await app.state.inspection.frame(release, index), 'image/jpeg'
    except (ValueError, RuntimeError, KeyError, OSError, TimeoutError, httpx.HTTPError):
        raise HTTPException(404, 'Screenshot not yet available')
    return Response(content, media_type=media_type)


@app.get('/v1/torrents/{key}/files/{index}/info')
async def media_info(key: str, index: int, uid=Depends(user)):
    try:
        return await app.state.inspection.metadata(key, index)
    except (ValueError, KeyError, OSError, TimeoutError):
        raise HTTPException(409, 'Media metadata is not yet available')


@app.get('/v1/releases/{rid}/dvd')
async def dvd_catalog(rid: str, uid=Depends(user)):
    release=app.state.catalog.release(rid)
    if not release:
        raise HTTPException(404,'Release not found')
    app.state.dvd.requested.add(rid)
    data=dvd.snapshot(app.state.store,[release])
    with app.state.store.connect() as db:
        for disc in data:
            for title in disc['titles']:
                row=db.execute('SELECT position,completed FROM dvd_history WHERE user=? AND source=?',(uid,title['source'])).fetchone()
                title.update(position=row['position'] if row else 0,completed=bool(row['completed']) if row else False)
    return {'dvd_sources':data}


def dvd_title(rid, disc, title, kind='dvd'):
    release=app.state.catalog.release(rid)
    if not release:
        raise HTTPException(404,'Release not found')
    with app.state.store.connect() as db:
        job=db.execute(f'SELECT * FROM {kind}_jobs WHERE release=? AND disc=? AND torrent=?',
            (rid,disc,release.get('torrent_id',''))).fetchone()
        cached=db.execute(f'SELECT data FROM {kind}_catalog WHERE release=? AND disc=? AND torrent=?',
            (rid,disc,release.get('torrent_id',''))).fetchone()
    item=next((t for t in json.loads(cached['data'])['titles'] if t['title']==title),None) if cached else None
    if not job or not item:
        raise HTTPException(409,'DVD title not yet indexed')
    return release,dict(job),item


@app.get('/v1/releases/{rid}/dvd/{disc}/{title}/stream.mkv')
async def dvd_stream(rid: str, disc: str, title: int, position: float = Query(default=0,ge=0,le=604800),
                     range: str = Header(default=''), uid=Depends(user)):
    if range:
        raise HTTPException(416,'Use time-based DVD seeking')
    release,job,item=dvd_title(rid,disc,title)
    if position*1000>=item['duration_ms']:
        raise HTTPException(416,'Position beyond DVD title')
    try:
        session=await app.state.remux.dvd(app.state.dvd.view(job),title,position)
    except RemuxBusy:
        raise HTTPException(429,'DVD stream busy',headers={'Retry-After':'2'})
    except (ValueError,KeyError,OSError,TimeoutError):
        raise HTTPException(409,'DVD data unavailable from peers')
    return StreamingResponse(session.chunks(),media_type='video/x-matroska',headers={'Accept-Ranges':'none'},
        background=BackgroundTask(session.close))


class DVDPosition(BaseModel):
    position: int = Field(ge=0,le=604800000)
    completed: bool = False


@app.put('/v1/releases/{rid}/dvd/{disc}/{title}/history')
async def dvd_position(rid: str, disc: str, title: int, body: DVDPosition, uid=Depends(user)):
    release,job,item=dvd_title(rid,disc,title)
    with app.state.store.connect() as db:
        db.execute('INSERT OR REPLACE INTO dvd_history VALUES (?,?,?,?,?,?,?)',
            (uid,item['source'],release['movie'],0 if body.completed else min(body.position,item['duration_ms']),
             item['duration_ms'],int(body.completed),time.time()))
        # Preserve existing physical-file resume; DVD history has its own stable title identity.
        db.execute('''INSERT INTO history(user,movie,position,updated) VALUES (?,?,0,?)
            ON CONFLICT(user,movie) DO UPDATE SET updated=excluded.updated''',(uid,release['movie'],time.time()))
    return {'ok':True}


@app.get('/v1/releases/{rid}/media')
async def media_catalog(rid: str, uid=Depends(user)):
    release=app.state.catalog.release(rid)
    if not release:
        raise HTTPException(404,'Release not found')
    app.state.media_sources.requested.add(rid)
    return {'media_sources':media_sources.snapshot(app.state.store,[release],uid)}


@app.get('/v1/releases/{rid}/media/{disc}/{title}/stream.mkv')
async def media_stream(rid: str, disc: str, title: int, position: float = Query(default=0,ge=0,le=604800),
                       range: str = Header(default=''), uid=Depends(user)):
    if range:
        raise HTTPException(416,'Use time-based seeking')
    release,job,item=dvd_title(rid,disc,title,'media')
    if item['duration_ms'] and position*1000>=item['duration_ms']:
        raise HTTPException(416,'Position beyond title')
    try:
        if job['kind']=='bluray':
            session=await app.state.remux.bluray(app.state.media_sources.view(job),title,position)
        else:
            key=await app.state.media_sources.restore(job)
            session=await app.state.remux.open(key,app.state.media_sources.file_index(key,job),position)
    except RemuxBusy:
        raise HTTPException(429,'Remux capacity busy',headers={'Retry-After':'2'})
    except (ValueError,KeyError,OSError,TimeoutError):
        raise HTTPException(409,'Source unavailable or incompatible with stream-copy Matroska')
    return StreamingResponse(session.chunks(),media_type='video/x-matroska',headers={'Accept-Ranges':'none'},
        background=BackgroundTask(session.close))


@app.put('/v1/releases/{rid}/media/{disc}/{title}/history')
async def media_position(rid: str, disc: str, title: int, body: DVDPosition, uid=Depends(user)):
    release,job,item=dvd_title(rid,disc,title,'media')
    with app.state.store.connect() as db:
        db.execute('INSERT OR REPLACE INTO media_history VALUES (?,?,?,?,?,?,?)',
            (uid,item['source'],release['movie'],0 if body.completed else min(body.position,item['duration_ms'] or 604800000),
             item['duration_ms'],int(body.completed),time.time()))
        db.execute('''INSERT INTO history(user,movie,position,updated) VALUES (?,?,0,?)
            ON CONFLICT(user,movie) DO UPDATE SET updated=excluded.updated''',(uid,release['movie'],time.time()))
    return {'ok':True}


@app.get('/v1/torrents/{key}/files/{index}/remux.mkv')
async def remux_file(key: str, index: int, position: float = Query(default=0, ge=0, le=604800),
                     range: str = Header(default=''), uid=Depends(user)):
    if range:
        raise HTTPException(416, 'Live remux uses position in seconds, not byte ranges')
    try:
        session = await app.state.remux.open(key, index, position)
    except RemuxBusy:
        raise HTTPException(429, 'Remux capacity busy', headers={'Retry-After':'5'})
    except (ValueError, KeyError, OSError, TimeoutError):
        raise HTTPException(409, 'Standalone source unavailable; disc sources require title/playlist selection')
    return StreamingResponse(session.chunks(), media_type='video/x-matroska',
        headers={'Accept-Ranges':'none'}, background=BackgroundTask(session.close))


class Position(BaseModel):
    position: int = Field(ge=0, le=604800000)
    torrent: str | None = Field(default=None, pattern=r'^[a-f0-9]{40,64}$')
    file: int | None = Field(default=None, ge=0)
    episode: str | None = Field(default=None, max_length=150)
    duration: int = Field(default=0, ge=0, le=604800000)
    completed: bool = False


@app.put('/v1/history/{mid}')
def history(mid: str, body: Position, uid=Depends(user)):
    with app.state.store.connect() as db:
        releases = app.state.catalog.movie_releases(mid)
        if not releases:
            raise HTTPException(404, 'Movie not found')
        mapping = db.execute('SELECT * FROM episode_files WHERE torrent=? AND file=?', (body.torrent, body.file)).fetchone()
        episode = body.episode or (mapping['episode'] if mapping else None)
        if mapping and episode==f'file:{body.torrent}:{body.file}' and mapping['episode'].startswith('collection:'):
            episode=mapping['episode']  # Older cached cards still identify the same physical file.
        if episode:
            if not mapping or mapping['episode'] != episode or mapping['release'] not in {r['id'] for r in releases}:
                raise HTTPException(400, 'Episode does not belong to this movie/file')
            db.execute('''INSERT INTO episode_history VALUES (?,?,?,?,?,?,?,?,?)
                          ON CONFLICT(user,movie,episode) DO UPDATE SET position=excluded.position,duration=excluded.duration,
                          completed=excluded.completed,torrent=excluded.torrent,file=excluded.file,updated=excluded.updated''',
                       (uid, releases[0]['movie'], episode, body.position, body.duration, int(body.completed), body.torrent, body.file, time.time()))
        db.execute('''INSERT INTO history(user,movie,position,updated,torrent,file) VALUES (?,?,?,?,?,?)
                      ON CONFLICT(user,movie) DO UPDATE SET position=excluded.position,updated=excluded.updated,
                      torrent=COALESCE(excluded.torrent,history.torrent),file=COALESCE(excluded.file,history.file)''',
                   (uid, mid, body.position, time.time(), body.torrent, body.file))
    return {'ok': True}


class Start(BaseModel):
    release: str = Field(max_length=100)


@app.post('/v1/torrents')
async def start(body: Start, uid=Depends(user)):
    lock = app.state.catalog.detail_locks.setdefault('torrent:'+body.release, asyncio.Lock())
    async with lock:
        cached = app.state.catalog.release(body.release)
        if cached and cached.get('torrent_id') in app.state.torrents.handles:
            if uid != 'indexer': app.state.torrents.activate(cached['torrent_id'])
            return {'id': cached['torrent_id']}
        return await start_release(body, metadata_only=uid == 'indexer')


async def start_release(body, metadata_only=False):
    release = app.state.catalog.release(body.release)
    # An existing torrent/link is sufficient for a file list; fetching the full
    # description first used to serialize indexing behind unrelated HTML requests.
    if metadata_only and release and release.get('torrent_id') in app.state.torrents.handles:
        return {'id': release['torrent_id']}
    if not release:
        release = await app.state.catalog.detail(body.release)
    if not release:
        raise HTTPException(404, 'Release not found')
    if release.get('torrent_id'):
        key = await app.state.torrents.restore_cached(release['torrent_id'], metadata_only=metadata_only)
        if key:
            return {'id': key}
    try:
        from .sources import resolve
        source = await resolve(app.state.catalog, release)
        if not source:
            raise HTTPException(409, detail={'code': 'source_missing', 'message': 'Источник не предоставил torrent или magnet. Выберите другую раздачу.'})
    except TrackerPaused as error:
        if metadata_only:
            raise
        raise HTTPException(503, detail={'code':'tracker_paused', 'message':'Обращения к трекерам приостановлены администратором.'}) from error
    except Deferred as error:
        if metadata_only:
            raise
        if error.reason=='quota':
            raise HTTPException(503, detail={'code':'tracker_quota','message':'Достигнут лимит скачиваний трекера. Выберите другую раздачу.'}, headers={'Retry-After':str(error.seconds)}) from error
        raise HTTPException(503, detail={'code':'tracker_busy', 'message':'Трекер занят или ожидает повторной авторизации. Повторите позже.'}, headers={'Retry-After':str(error.seconds)}) from error
    except (httpx.HTTPError, ValueError, RuntimeError) as error:
        raise HTTPException(502, detail={'code':'tracker_unavailable', 'message':'Трекер временно не отдаёт раздачу. Повторите позже или выберите другую.'})
    try:
        key = await app.state.torrents.add(source, metadata_only=metadata_only)
    except (ValueError, RuntimeError) as error:
        raise HTTPException(409, detail={'code':'torrent_invalid', 'message':'Не удалось прочитать данные торрента. Выберите другую раздачу.'}) from error
    release = app.state.catalog.release(body.release) or release
    release['torrent_id'] = key
    app.state.catalog.put(release)
    return {'id': key}


@app.get('/v1/torrents/{key}')
async def status(key: str, file: int = Query(default=0, ge=0), buffer: int = Query(default=180, ge=1, le=900), position: int = Query(default=0, ge=0, le=604800000), percent: int = Query(default=10, ge=1, le=100), uid=Depends(user)):
    try:
        result = app.state.torrents.status(key, file, buffer, position, percent)
        if result.get('metadata_ready') and not result['files']:
            result['error'] = 'В раздаче нет поддерживаемых видеофайлов. Для образов дисков и папок Blu-ray выберите другую раздачу (например, MKV или MP4).'
        if result['files']:
            app.state.inspection.schedule(key, file)
            with app.state.store.connect() as db:
                rows = db.execute("SELECT data FROM releases WHERE json_extract(data,'$.torrent_id')=?", (key,)).fetchall()
            for row in rows:
                release = json.loads(row['data'])
                episodes.register(app.state.store, release, key, result['files'])
            with app.state.store.connect() as db:
                for item in result['files']:
                    mapping = db.execute('SELECT * FROM episode_files WHERE torrent=? AND file=?', (key, item['index'])).fetchone()
                    if mapping:
                        item.update(episode=mapping['episode'], season=mapping['season'], number=mapping['number'])
                        related = app.state.catalog.movie_releases(mapping['movie'])
                        aliases = list({mapping['movie'], *(r['movie'] for r in related), *(a for r in related for a in r.get('movie_aliases', []))})
                        saved = db.execute('SELECT * FROM episode_history WHERE user=? AND episode=? AND movie IN ('+','.join('?' for _ in aliases)+') ORDER BY updated DESC LIMIT 1', (uid, mapping['episode'], *aliases)).fetchone()
                        item.update(position=saved['position'] if saved else 0, completed=bool(saved['completed']) if saved else False)
        return result
    except KeyError:
        raise HTTPException(404, 'Torrent not found')
    except ValueError as error:
        raise HTTPException(409, str(error))


@app.api_route('/v1/torrents/{key}/files/{index}', methods=['GET', 'HEAD'])
async def media(key: str, index: int, request: Request, uid=Depends(user)):
    try:
        _, _, _, size, _ = app.state.torrents.file(key, index)
    except KeyError:
        raise HTTPException(404, 'Torrent not found')
    except ValueError as error:
        raise HTTPException(409, str(error))
    try:
        start, end, code = byte_range(request.headers.get('range'), size)
    except ValueError:
        return Response(status_code=416, headers={'Content-Range': f'bytes */{size}'})
    headers = {'Accept-Ranges': 'bytes', 'Content-Length': str(end-start+1)}
    if code == 206:
        headers['Content-Range'] = f'bytes {start}-{end}/{size}'
    integrity = request.headers.get('x-mcore-integrity')
    if integrity is not None:
        if integrity != 'sha256' or code != 206 or end-start+1 > 4*1024*1024:
            raise HTTPException(400, 'SHA-256 requires a byte range of at most 4 MiB')
        try:
            content = bytearray()
            async for chunk in app.state.torrents.stream(key, index, start, end):
                content.extend(chunk)
            if len(content) != end-start+1:
                raise OSError('Incomplete range')
        except (TimeoutError, OSError):
            raise HTTPException(503, 'Verified range temporarily unavailable')
        headers['X-MCore-SHA256'] = hashlib.sha256(content).hexdigest()
        headers['Cache-Control'] = 'no-store'
        return Response(content=b'' if request.method == 'HEAD' else bytes(content),
                        status_code=code, headers=headers, media_type='application/octet-stream')
    if request.method == 'HEAD':
        return Response(status_code=code, headers=headers, media_type='application/octet-stream')
    return StreamingResponse(app.state.torrents.stream(key, index, start, end),
                             status_code=code, headers=headers, media_type='application/octet-stream')
