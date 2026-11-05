"""Bounded recovery of expired tracker download links."""
import httpx
import time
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


async def resolve(catalog, release):
    attempted = set()
    if not catalog.jackett:
        release = await catalog.detail(release['id']) or release
    async def download(item):
        if item.get('magnet'):
            return item['magnet']
        if catalog.jackett and item.get('download'):
            if item['download'] in attempted:
                return ''
            attempted.add(item['download'])
            try:
                with measured(catalog, release.get('provider', release['id'].split(':')[0]), 'download'):
                    return await catalog.jackett.download(item['download'])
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
        with measured(catalog, release['provider'], 'search'):
            if await catalog.provider_search(release['provider'], title_key(release['title'])):
                raise ValueError('Source search unavailable')
        # Only the original release may supply the replacement source.
        release = catalog.release(release['id']) or release
        try:
            source = await download(release)
            if source:
                return source
        except httpx.HTTPStatusError as error:
            if error.response.status_code not in (404, 410):
                raise
    if getattr(catalog, 'metadata', None):
        with measured(catalog, release['provider'], 'detail'):
            fresh = await catalog.metadata.detail(release['provider'], release['source_id'])
        if fresh.get('magnet'):
            release['magnet'] = fresh['magnet']
            catalog.put(release)
            return fresh['magnet']
    return ''
