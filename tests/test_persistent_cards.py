import asyncio
from io import BytesIO
import time

import httpx
from PIL import Image

from mcore.catalog import Catalog, normalize
from mcore.images import ImageCache
from mcore.store import Store
from mcore import episodes
from mcore.metadata import parse_detail
from mcore import manifests


def test_rutracker_lazy_images_are_indexed_without_browser_loading_them():
    result = parse_detail('rutracker', '''<h1 id="topic-title">Film</h1><div class="post_body">
        <img class="postImg" src="https://static.rutracker.cc/smiles/tr_oops.gif">
        <var class="postImg" title="https://example.org/poster.jpg"></var>
        <var class="postImg" title="https://example.org/frame.jpg"></var></div>''',
        'https://rutracker.org/forum/viewtopic.php?t=1')
    assert result['poster'] == 'https://example.org/poster.jpg'
    assert result['screenshots'] == ['https://example.org/frame.jpg']


def picture(size=(300, 450)):
    out = BytesIO()
    Image.new('RGB', size, 'blue').save(out, format='PNG')
    return out.getvalue(), 'image/png'


def test_unindexed_search_card_enriches_with_second_release_without_losing_first(tmp_path):
    async def check():
        store=Store(tmp_path)
        catalog=Catalog(store,{'providers':['rutracker','kinozal'],'torapi_url':'http://localhost:1'})
        try:
            first=normalize('rutracker',{'Id':'101','Title':'Example Film (2024) WEB-DL 1080p','Seeds':5})
            catalog.put(first)
            mid=catalog.release(first['id'])['movie']
            initial=catalog.movie_snapshot(mid)
            assert [r['id'] for r in initial['releases']]==[first['id']]
            with store.connect() as db:
                assert db.execute('SELECT count(*) FROM torrent_manifests').fetchone()[0]==0
                db.execute('INSERT INTO history(user,movie,position,updated,torrent,file) VALUES (?,?,?,?,?,?)',
                    ('u',mid,42,1,'first-hash',0))
            files=[{'index':0,'name':'Example Film.mkv','size':100}]
            manifests.save(store,first['id'],'first-hash',{'files':files})
            episodes.register(store,catalog.release(first['id']),'first-hash',files)
            second=normalize('kinozal',{'Id':'202','Title':'Example Film (2024) WEB-DL 720p','Seeds':8})
            catalog.put(second)
            updated=catalog.movie_snapshot(mid)
            assert {r['id'] for r in updated['releases']}=={first['id'],second['id']}
            assert catalog.release(first['id'])['movie']==mid
            assert len(manifests.summaries(store,catalog.movie_releases(mid)))==1
            manifests.save(store,second['id'],'second-hash',{'files':files})
            episodes.register(store,catalog.release(second['id']),'second-hash',files)
            assert len(manifests.summaries(store,catalog.movie_releases(mid)))==2
            with store.connect() as db:
                assert tuple(db.execute('SELECT position,torrent,file FROM history WHERE user=? AND movie=?',('u',mid)).fetchone())==(42,'first-hash',0)
                assert db.execute('SELECT count(*) FROM source_files WHERE release=?',(first['id'],)).fetchone()[0]==1
        finally:
            await catalog.close()
    asyncio.run(check())


def test_media_survives_restart_and_cold_clients_need_no_external_network(tmp_path):
    async def check():
        store = Store(tmp_path)
        calls = []
        async def fetch(url, **kwargs):
            calls.append(url)
            await asyncio.sleep(0.01)
            return picture()
        cache = ImageCache(store, fetch)
        results = await asyncio.gather(*(cache.get('https://example.org/p.jpg', 'poster') for _ in range(6)))
        assert len(calls) == 1 and all(r == picture() for r in results)
        await cache.close()
        async def offline(*args, **kwargs):
            raise AssertionError('Cached image must not use the network')
        restarted = ImageCache(store, offline)
        assert await restarted.get('https://example.org/p.jpg', 'poster') == picture()
        await restarted.close()
    asyncio.run(check())


def test_unopened_releases_enqueue_all_images_and_failed_fetches_back_off(tmp_path):
    async def check():
        store = Store(tmp_path)
        catalog = Catalog(store, {'providers': ['kinozal'], 'torapi_url': 'http://localhost:1'})
        item = normalize('kinozal', dict(Id='1', Title='Film (2024)', Seeds=0))
        item.update(poster='https://example.org/p.jpg', screenshots=['https://example.org/s.jpg'])
        catalog.put(item)
        with store.connect() as db:
            assert db.execute('SELECT count(*) FROM image_jobs').fetchone()[0] == 2
        calls = []
        async def offline(*args, **kwargs):
            calls.append(1)
            raise httpx.ConnectError('offline')
        catalog.images.fetch = offline
        for _ in range(2):
            try:
                await catalog.images.get(item['poster'], 'poster')
            except (httpx.HTTPError, ValueError):
                pass
        assert len(calls) == 1
        await catalog.close()
    asyncio.run(check())


def test_incomplete_refresh_keeps_manifest_description_and_observed_zero(tmp_path):
    async def check():
        store = Store(tmp_path)
        catalog = Catalog(store, {'providers': ['kinozal'], 'torapi_url': 'http://localhost:1'})
        item = normalize('kinozal', dict(Id='1', Title='Film (2024)', Seeds=0))
        item.update(description='Saved synopsis', poster='https://example.org/p.jpg')
        item['availability_checked_at'] = time.time()-86400
        catalog.put(item)
        episodes.register(store, item, 'torrent', [dict(index=0, name='Film.mkv', size=100)])
        before = episodes.version(store, [item], [item['movie']], 'u')
        episodes.register(store, item, 'torrent', [])
        assert episodes.version(store, [item], [item['movie']], 'u') == before
        catalog.put(normalize('kinozal', dict(Id='1', Title='Film (2024)')))
        saved = catalog.release(item['id'])
        public = catalog.source_public(saved)
        assert saved['description'] == 'Saved synopsis' and saved['poster'] == item['poster']
        assert public['seeds'] == 0 and public['availability_known'] and public['swarm_stale']
        assert public['availability_checked_at'] == item['availability_checked_at']
        fresh = normalize('kinozal', dict(Id='1', Title='Film (2024)', Seeds=23))
        catalog.put(fresh)
        assert catalog.source_public(catalog.release(item['id']))['seeds'] == 23
        await catalog.close()
    asyncio.run(check())


def test_invalid_media_never_enters_persistent_cache(tmp_path):
    async def check():
        async def fetch(*args, **kwargs):
            return b'<html>error</html>', 'image/png'
        cache = ImageCache(Store(tmp_path), fetch)
        try:
            await cache.get('https://example.org/p.jpg', 'poster')
        except ValueError:
            pass
        else:
            raise AssertionError('Invalid image accepted')
        assert await cache.cached('https://example.org/p.jpg', 'poster') is None
        await cache.close()
    asyncio.run(check())


def test_background_media_prefetch_and_endpoints_do_not_need_tracker_detail(tmp_path, monkeypatch):
    from mcore import api
    async def check():
        store = Store(tmp_path)
        catalog = Catalog(store, {'providers': ['kinozal'], 'torapi_url': 'http://localhost:1'})
        item = normalize('kinozal', dict(Id='1', Title='Film (2024)', Seeds=5))
        item.update(poster='https://example.org/p.jpg', screenshots=['https://example.org/s.jpg'])
        catalog.put(item)
        fetched = []
        async def fetch(url, **kwargs):
            fetched.append(url)
            return picture((640, 360) if kwargs.get('screenshot') else (300, 450))
        catalog.images.fetch = fetch
        worker = asyncio.create_task(catalog.images.run())
        try:
            async with asyncio.timeout(3):
                while True:
                    with store.connect() as db:
                        done = db.execute('SELECT count(*) FROM image_jobs WHERE completed>0').fetchone()[0]
                    if done == 2:
                        break
                    await asyncio.sleep(.01)
        finally:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)
        assert len(fetched) == 2  # No movie request was needed to populate images.
        async def forbidden(*args, **kwargs):
            raise AssertionError('Warm endpoint contacted external metadata')
        catalog.images.fetch = forbidden
        catalog.detail = forbidden
        monkeypatch.setattr(api.app.state, 'catalog', catalog, raising=False)
        assert (await api.poster(item['movie'], uid='u')).body == picture()[0]
        assert (await api.screenshot(item['id'], 0, uid='u')).body == picture((640, 360))[0]
        await catalog.close()
    asyncio.run(check())
