"""Server-only Jackett adapter. API keys and download links never reach MApp."""
from pathlib import Path
import asyncio
import re
import time
import httpx
from . import tracker_control
from .jackett_gate import Gate, AuthRequired, Deferred, is_auth


class Jackett:
    def __init__(self, config):
        self.url = config['url'].rstrip('/')
        self.key = Path(config['api_key_file']).read_text().strip()
        self.endpoints = {provider: (settings['url'].rstrip('/'), Path(settings['api_key_file']).read_text().strip())
                          for provider, settings in config.get('endpoints', {}).items()}
        self.indexers = config.get('indexers', {'rutracker': 'rutracker', 'kinozal': 'kinozal-magnet'})
        self.client = httpx.AsyncClient(timeout=150, trust_env=False)
        self.search_locks = {}
        self.retry_at = {}
        self.failures = {}
        self.gate = Gate(config.get('state_dir'), config.get('request_interval', 3))

    async def search(self, provider, query):
        tracker_control.check()
        async def operation():
            result = await asyncio.wait_for(self._guarded_search(provider, query), 150)
            self.gate.observe(provider, 'ok', len(result))
            return result
        return await self.gate.run(provider, operation)

    async def _guarded_search(self, provider, query):
        lock = self.search_locks.setdefault(provider, asyncio.Lock())
        if lock.locked() or time.monotonic() < self.retry_at.get(provider, 0):
            raise ValueError('Tracker search busy or cooling down')
        async with lock:
            try:
                result = await self._search(provider, query)
            except tracker_control.TrackerPaused:
                raise
            except (httpx.HTTPError, ValueError):
                failures = self.failures.get(provider, 0)+1
                self.failures[provider] = failures
                self.retry_at[provider] = time.monotonic()+min(900, 60*2**min(failures-1, 4))
                raise
            self.failures[provider] = 0
            return result

    async def _search(self, provider, query):
        tracker_control.check()
        url, key = self.endpoints.get(provider, (self.url, self.key))
        response = await self.client.get(url + '/api/v2.0/indexers/' + self.indexers[provider] + '/results',
                                         params={'apikey': key, 'Query': query, 'Category': '2000,5000'})
        response.raise_for_status()
        data = response.json()
        errors = ' '.join(str(i.get('Error') or '') for i in data.get('Indexers', []))
        if is_auth(errors):
            raise AuthRequired('Jackett authentication required')
        if errors.strip():
            raise ValueError('Jackett indexer unavailable')
        results = []
        for row in data['Results']:
            if not any(2000 <= int(c) < 3000 or 5000 <= int(c) < 6000 for c in row.get('Category', [])):
                continue
            match = re.search(r'[?&](?:t|id)=(\d+)', row.get('Details') or row.get('Guid') or '')
            if match:
                results.append({'Id': match[1], 'Title': row['Title'], 'Size': self.size(row.get('Size', 0)),
                                'Seeds': row.get('Seeders'), 'Peers': row.get('Peers'),
                                'Magnet': row.get('MagnetUri') or '', 'download': row.get('Link') or '',
                                'description': row.get('Description') or '', 'poster': row.get('Poster') or ''})
        return results

    @staticmethod
    def size(value):
        value = int(value or 0)
        return f'{value / 1024**3:.2f} GiB' if value >= 1024**3 else f'{value / 1024**2:.1f} MiB'

    async def download(self, url):
        if url.startswith('magnet:?'):
            return url
        target = httpx.URL(url)
        provider = next((p for p, indexer in self.indexers.items() if '/'+indexer+'/' in target.path), 'unknown')
        origin = httpx.URL(self.endpoints.get(provider, (self.url, self.key))[0])
        if (target.scheme, target.host, target.port) != (origin.scheme, origin.host, origin.port):
            old = httpx.URL(self.url)
            if provider in self.endpoints and (target.scheme, target.host, target.port) == (old.scheme, old.host, old.port):
                # Opaque download tokens belong to the old instance. The caller
                # already recovers expired links with a bounded provider search.
                response = httpx.Response(410, request=httpx.Request('GET', target))
                raise httpx.HTTPStatusError('Jackett instance migrated; refresh source', request=response.request, response=response)
            raise ValueError('Download must go through Jackett')
        tracker_control.check()
        return await self.gate.run(provider, lambda: asyncio.wait_for(self._download(url, origin), 150))

    async def _download(self, url, origin=None):
        origin = origin or httpx.URL(self.url)
        for _ in range(4):
            tracker_control.check()
            if url.startswith('magnet:?'):
                return url
            target = httpx.URL(url)
            if (target.scheme, target.host, target.port) != (origin.scheme, origin.host, origin.port):
                raise ValueError('Download must go through Jackett')
            async with self.client.stream('GET', target) as response:
                if response.is_redirect:
                    url = str(target.join(response.headers['location']))
                    continue
                chunks, size = [], 0
                async for chunk in response.aiter_bytes():
                    size += len(chunk)
                    if size > 16 * 1024**2:
                        raise ValueError('Torrent metadata too large')
                    chunks.append(chunk)
                content = b''.join(chunks)
                if not content.startswith((b'd',b'magnet:?')):
                    text = content[:65536].decode(errors='replace').lower()
                    if 'вы использовали доступное вам количество торрент-файлов в сутки' in text:
                        raise Deferred(86400,'quota')
                if not response.is_success:
                    if is_auth(content[:32768].decode(errors='replace')):
                        raise AuthRequired('Jackett authentication required')
                    response.raise_for_status()
                if content.startswith(b'magnet:?'):
                    return content.decode().strip()
                if not content.startswith(b'd'):
                    if is_auth(content[:32768].decode(errors='replace')):
                        raise AuthRequired('Jackett authentication required')
                    raise ValueError('Jackett did not return torrent metadata')
                return content
        raise ValueError('Too many Jackett redirects')
