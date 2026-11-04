"""Bounded recovery of expired tracker download links."""
import httpx


async def resolve(catalog, release):
    if not catalog.jackett:
        release = await catalog.detail(release['id']) or release
    async def download(item):
        if item.get('magnet'):
            return item['magnet']
        if catalog.jackett and item.get('download'):
            try:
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
        await catalog.provider_search(release['provider'], title_key(release['title']))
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
        fresh = await catalog.metadata.detail(release['provider'], release['source_id'])
        if fresh.get('magnet'):
            release['magnet'] = fresh['magnet']
            catalog.put(release)
            return fresh['magnet']
    return ''
