import asyncio
from types import SimpleNamespace

from mcore.catalog import Catalog, normalize
from mcore.sources import resolve
from mcore.store import Store
from mcore.sync import Synchronizer


def test_source_lookup_saves_description_even_without_magnet(tmp_path):
    async def check():
        catalog = Catalog(Store(tmp_path),dict(providers=['kinozal'],torapi_url='http://localhost:1'))
        item = normalize('kinozal',dict(Id='44',Title='Пример / Example (2025) 1080p'))
        catalog.put(item)
        async def search(*args):
            return None
        async def detail(*args):
            return dict(detail_title=item['release_title'],description='Описание фильма',magnet='')
        catalog.jackett = object()
        catalog.metadata = SimpleNamespace(detail=detail)
        catalog.provider_search = search
        try:
            assert await resolve(catalog,item)==''
            saved = catalog.release(item['id'])
            assert saved['detail_verified'] and saved['description']=='Описание фильма'
            assert saved['title_origin']=='tracker-detail'
        finally:
            catalog.jackett = catalog.metadata = None
            await catalog.close()
    asyncio.run(check())


def test_cooldown_does_not_consume_detail_turn(tmp_path):
    store = Store(tmp_path)
    metadata = SimpleNamespace(cooling_down=lambda provider:True)
    sync = Synchronizer(SimpleNamespace(store=store,metadata=metadata,config={}))
    with store.connect() as db:
        for kind in ('search','detail','archive'):
            sync.enqueue(db,kind,'kinozal',{},0)
    job,turn = sync._next_job('kinozal',2)
    assert job['kind']=='search' and turn==2
    metadata.cooling_down=lambda provider:False
    assert sync._next_job('kinozal',turn)[0]['kind']=='detail'
