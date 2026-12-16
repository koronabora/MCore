import asyncio
import json
import threading
from types import SimpleNamespace

from mcore.source_index import SourceIndex
from mcore.store import Store
from mcore.sync import Synchronizer


def test_seed_pages_equal_timestamps_without_skipping_releases(tmp_path):
    store = Store(tmp_path)
    with store.connect() as db:
        db.executemany('INSERT INTO releases VALUES (?,?,?,1)', [
            (str(i),'m',json.dumps({'id':str(i),'provider':'kinozal'})) for i in range(275)])
    sync = Synchronizer(SimpleNamespace(store=store,metadata=None,config={'providers':['kinozal']},enabled=lambda item:True))
    sync.seed()
    sync.seed()
    with store.connect() as db:
        assert db.execute("SELECT count(*) FROM sync_jobs WHERE kind='detail'").fetchone()[0]==275


def test_magnet_scan_moves_past_completed_page_and_wraps(tmp_path):
    store = Store(tmp_path)
    with store.connect() as db:
        for i in range(513):
            rid = f'rutracker:{i:04}'
            db.execute('INSERT INTO releases VALUES (?,?,?,0)', (rid,'m',json.dumps({'magnet':'magnet:?xt=test'})))
            db.execute('INSERT INTO source_index_jobs(release,due,completed) VALUES (?,0,?)',(rid,int(i<512)))
    worker = SourceIndex(store,None,None,None)
    _, rows, cursor = worker._known_page('')
    assert not rows and cursor=='rutracker:0511'
    _, rows, cursor = worker._known_page(cursor)
    assert [r['release'] for r in rows]==['rutracker:0512'] and not cursor


def test_background_sql_does_not_block_loop(tmp_path):
    async def check():
        main = threading.get_ident()
        store = Store(tmp_path)
        catalog = SimpleNamespace(store=store,config={'providers':[]})
        index = SourceIndex(store,catalog,SimpleNamespace(add=None),None)
        sync = Synchronizer(catalog)
        calls = {}
        def watch(name, method):
            def invoke(*args):
                calls[name] = threading.get_ident()
                return method(*args)
            return invoke
        index._frontier = watch('frontier',index._frontier)
        index._known_page = watch('magnets',index._known_page)
        sync.seed = watch('seed',lambda:None)
        sync.progress = watch('progress',lambda:{})
        tasks = [asyncio.create_task(w.run()) for w in (index,sync)]
        try:
            async with asyncio.timeout(3):
                while len(calls)<4:
                    await asyncio.sleep(.01)
            assert main not in calls.values()
        finally:
            for task in tasks: task.cancel()
            await asyncio.gather(*tasks,return_exceptions=True)
    asyncio.run(check())
