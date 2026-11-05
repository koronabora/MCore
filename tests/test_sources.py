import asyncio
from types import SimpleNamespace
import httpx
import pytest
from mcore.sources import resolve
from mcore.store import Store
from mcore.jackett_gate import Deferred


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


def test_resolution_resumes_after_admission_deferral_and_restart(tmp_path):
    release=dict(id='r:1',provider='r',source_id='1',title='Film',download='old')
    calls=[]
    blocked=[True]
    async def download(url):
        calls.append(url)
        if url=='old': httpx.Response(410,request=httpx.Request('GET','http://localhost/old')).raise_for_status()
        if blocked[0]: raise Deferred(1,'busy')
        return b'torrent'
    async def search(*args):
        calls.append('search'); release['download']='new'
    def catalog():
        return SimpleNamespace(store=Store(tmp_path),jackett=SimpleNamespace(download=download),metadata=None,
            release=lambda rid:dict(release),provider_search=search)
    with pytest.raises(Deferred): asyncio.run(resolve(catalog(),dict(release)))
    blocked[0]=False
    assert asyncio.run(resolve(catalog(),dict(release)))==b'torrent'
    assert calls==['old','search','new','new']


def test_resolution_negative_checkpoint_expires_and_new_link_is_tried(tmp_path,monkeypatch):
    from mcore import sources
    now=[1000]; monkeypatch.setattr(sources.time,'time',lambda:now[0])
    release=dict(id='r:1',provider='r',source_id='1',title='Film',download='broken')
    calls=[]
    async def download(url):
        calls.append(url)
        if url=='new': return b'torrent'
        httpx.Response(404,request=httpx.Request('GET','http://localhost/broken')).raise_for_status()
    async def search(*args): calls.append('search')
    async def detail(*args): calls.append('detail'); return {}
    def catalog():
        return SimpleNamespace(store=Store(tmp_path),jackett=SimpleNamespace(download=download),
            metadata=SimpleNamespace(detail=detail),release=lambda rid:dict(release),provider_search=search)
    assert asyncio.run(resolve(catalog(),release))==''
    assert asyncio.run(resolve(catalog(),release))==''
    assert calls==['broken','search','detail']
    now[0]+=21601
    assert asyncio.run(resolve(catalog(),release))==''
    assert calls==['broken','search','detail']*2
    release['download']='new'
    assert asyncio.run(resolve(catalog(),release))==b'torrent'
    assert calls[-1]=='new'


def test_deferred_search_is_not_checkpointed_as_success(tmp_path):
    release=dict(id='r:1',provider='r',source_id='1',title='Film')
    calls=[]
    async def search(*args): calls.append('search'); raise Deferred(2,'busy')
    catalog=SimpleNamespace(store=Store(tmp_path),jackett=object(),metadata=None,
        release=lambda rid:release,provider_search=search)
    for _ in range(2):
        with pytest.raises(Deferred): asyncio.run(resolve(catalog,release))
    assert calls==['search','search']


def test_resolved_magnet_is_persisted_before_releasing_singleflight(tmp_path):
    async def check():
        release=dict(id='r:1',provider='r',source_id='1',title='Film',download='link')
        calls=[]; magnet='magnet:?xt=urn:btih:'+'a'*40
        async def download(url):
            calls.append(url); await asyncio.sleep(.01); return magnet
        catalog=SimpleNamespace(store=Store(tmp_path),jackett=SimpleNamespace(download=download),metadata=None,
            release=lambda rid:dict(release),put=lambda item:release.update(item))
        assert await asyncio.gather(*(resolve(catalog,dict(release)) for _ in range(3)))==[magnet]*3
        assert calls==['link'] and release['magnet']==magnet
    asyncio.run(check())
