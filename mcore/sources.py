"""Bounded recovery of expired tracker download links."""
import httpx
import time
import asyncio
import json
import hashlib
from weakref import WeakValueDictionary
from contextlib import contextmanager
from .jackett_gate import Deferred


@contextmanager
def measured(catalog, provider, stage):
    if not hasattr(catalog, 'source_metrics'):
        catalog.source_metrics = {}
    row = catalog.source_metrics.setdefault(provider, {}).setdefault(stage,
        dict(calls=0, seconds=0, ok=0, deferred=0, errors=0))
    row['calls'] += 1
    started = time.monotonic()
    try:
        yield
    except Deferred:
        row['deferred'] += 1
        raise
    except Exception:
        row['errors'] += 1
        raise
    else:
        row['ok'] += 1
    finally:
        row['seconds'] += time.monotonic()-started


def checkpoint(catalog, rid, value=None):
    store = getattr(catalog, 'store', None)
    if store:
        with store.connect() as db:
            if value is not None:
                db.execute('INSERT OR REPLACE INTO source_resolution VALUES (?,?)', (rid, json.dumps(value)))
                return value
            row = db.execute('SELECT data FROM source_resolution WHERE release=?', (rid,)).fetchone()
            return json.loads(row[0]) if row else {}
    if not hasattr(catalog, 'source_resolution'):
        catalog.source_resolution = {}
    if value is not None:
        catalog.source_resolution[rid] = value
    return catalog.source_resolution.get(rid, {})


async def resolve(catalog, release):
    if release.get('magnet'):
        return release['magnet']
    if not hasattr(catalog, 'source_resolution_locks'):
        catalog.source_resolution_locks = WeakValueDictionary()
    # Serialize callers for the same release, while allowing other providers and
    # releases to proceed. Checkpoints outlive cancellation and service restarts.
    locks = catalog.source_resolution_locks
    lock = locks.setdefault(release['id'], asyncio.Lock())
    async with lock:
        current = catalog.release(release['id']) if hasattr(catalog, 'release') else None
        return await _resolve(catalog, current or release)


async def _resolve(catalog, release):
    attempted = set()
    state = checkpoint(catalog, release['id'])
    if state.get('expires', 0) <= time.time():
        state = {'expires': time.time()+21600, 'bad_links': []}
    def save():
        checkpoint(catalog, release['id'], state)
    if not catalog.jackett:
        release = await catalog.detail(release['id']) or release
    async def download(item):
        if item.get('magnet'):
            return item['magnet']
        if catalog.jackett and item.get('download'):
            fingerprint = hashlib.sha256(item['download'].encode()).hexdigest()
            if item['download'] in attempted or fingerprint in state['bad_links']:
                return ''
            attempted.add(item['download'])
            try:
                with measured(catalog, release.get('provider', release['id'].split(':')[0]), 'download'):
                    result = await catalog.jackett.download(item['download'])
                if isinstance(result, str) and result.startswith('magnet:?') and hasattr(catalog, 'put'):
                    fresh = catalog.release(release['id']) or item
                    fresh['magnet'] = result
                    catalog.put(fresh)
                return result
            except httpx.HTTPStatusError as error:
                if error.response.status_code in (404, 410):
                    state['bad_links'] = (state['bad_links']+[fingerprint])[-8:]
                    save()
                raise
            except (httpx.HTTPError, ValueError):
                if item.get('magnet'):
                    return item['magnet']
                raise
        return item.get('magnet', '')

    try:
        source = await download(release)
        if source:
            return source
    except httpx.HTTPStatusError as error:
        if error.response.status_code not in (404, 410):
            raise
    if catalog.jackett:
        from .catalog import title_key
        query = title_key(release['title'])
        if state.get('searched') != query:
            with measured(catalog, release['provider'], 'search'):
                if await catalog.provider_search(release['provider'], query):
                    raise ValueError('Source search unavailable')
            state['searched'] = query
            save()
        # Only the original release may supply the replacement source.
        release = catalog.release(release['id']) or release
        try:
            source = await download(release)
            if source:
                return source
        except httpx.HTTPStatusError as error:
            if error.response.status_code not in (404, 410):
                raise
    if getattr(catalog, 'metadata', None) and not state.get('detail_checked'):
        with measured(catalog, release['provider'], 'detail'):
            fresh = await catalog.metadata.detail(release['provider'], release['source_id'])
        if fresh.get('detail_title') and hasattr(catalog,'store_detail'):
            catalog.store_detail(release['id'], fresh)
            if fresh.get('magnet'):
                return fresh['magnet']
        if fresh.get('magnet'):
            release = catalog.release(release['id']) or release
            release['magnet'] = fresh['magnet']
            catalog.put(release)
            return fresh['magnet']
        state['detail_checked'] = True
        save()
    return ''
