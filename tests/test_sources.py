import asyncio
from types import SimpleNamespace
import httpx
import pytest
from mcore.sources import resolve


@pytest.mark.parametrize('magnet', ['', 'magnet:?xt=urn:btih:test'])
def test_expired_link_recovers_same_release_or_cached_magnet(magnet):
    release = dict(id='r:1', provider='r', source_id='1', title='Film', download='old', magnet=magnet)
    calls = []
    async def download(url):
        calls.append(url)
        if url == 'old':
            response = httpx.Response(404, request=httpx.Request('GET', 'http://localhost/old'))
            response.raise_for_status()
        return b'new torrent'
    async def search(provider, title):
        calls.append('search')
        release['download'] = 'new'
    catalog = SimpleNamespace(jackett=SimpleNamespace(download=download), metadata=None,
                              release=lambda rid: release if rid=='r:1' else None, provider_search=search)
    assert asyncio.run(resolve(catalog, release)) == (magnet or b'new torrent')
    assert calls == ([] if magnet else ['old', 'search', 'new'])


def test_gateway_failure_is_not_invalid_torrent(monkeypatch):
    from mcore.api import app, Start, start_release
    from fastapi import HTTPException
    release = dict(id='r:1', provider='r', source_id='1', title='Film')
    async def search(*args):
        pass
    async def detail(*args):
        raise ValueError('Tracker detail cooling down')
    catalog = SimpleNamespace(jackett=object(), metadata=SimpleNamespace(detail=detail),
                              release=lambda rid: release, provider_search=search)
    monkeypatch.setattr(app.state, 'catalog', catalog, raising=False)
    monkeypatch.setattr(app.state, 'torrents', SimpleNamespace(handles={}), raising=False)
    with pytest.raises(HTTPException) as caught:
        asyncio.run(start_release(Start(release='r:1'), metadata_only=True))
    assert caught.value.status_code == 502
    assert caught.value.detail['code'] == 'tracker_unavailable'


def test_failed_login_backs_off_only_affected_provider(tmp_path):
    from mcore.jackett import Jackett
    key = tmp_path/'key'
    key.write_text('test')
    async def run():
        jackett = Jackett(dict(url='http://localhost', api_key_file=str(key)))
        calls = []
        async def search(provider, query):
            calls.append(provider)
            if provider == 'rutracker':
                raise ValueError('authentication failed')
            return []
        jackett._search = search
        try:
            for _ in range(3):
                with pytest.raises(ValueError):
                    await jackett.search('rutracker','film')
            assert await jackett.search('kinozal','film') == []
            assert calls == ['rutracker','kinozal']
        finally:
            await jackett.client.aclose()
    asyncio.run(run())


def test_refresh_does_not_download_same_broken_link_twice():
    release=dict(id='r:1',provider='r',source_id='1',title='Film',download='broken')
    calls=[]
    async def download(url):
        calls.append(url)
        httpx.Response(404,request=httpx.Request('GET','http://localhost/broken')).raise_for_status()
    async def search(*args): calls.append('search')
    catalog=SimpleNamespace(jackett=SimpleNamespace(download=download),metadata=None,
        release=lambda rid:release,provider_search=search)
    assert asyncio.run(resolve(catalog,release))==''
    assert calls==['broken','search']
    assert catalog.source_metrics['r']['download']['errors']==1
