import asyncio
import json
from types import SimpleNamespace
from mcore.store import Store
from mcore.source_index import SourceIndex
from mcore.sync import Synchronizer


def test_provider_workers_progress_independently_and_cancel(tmp_path):
    async def check():
        entered=set(); both=asyncio.Event(); cancelled=[]
        class Worker(Synchronizer):
            def seed(self): pass
            def progress(self): return {}
            async def step(self, provider=None):
                entered.add(provider)
                if len(entered)==2: both.set()
                try: await asyncio.Event().wait()
                finally: cancelled.append(provider)
        worker=Worker(SimpleNamespace(store=Store(tmp_path),config={'providers':['rutracker','kinozal']}))
        task=asyncio.create_task(worker.run())
        try:
            await asyncio.wait_for(both.wait(),2)
        finally:
            task.cancel(); await asyncio.gather(task,return_exceptions=True)
        assert set(cancelled)=={'rutracker','kinozal'}
    asyncio.run(check())


def test_stored_magnet_bypasses_tracker_preparation(tmp_path):
    async def check():
        store=Store(tmp_path)
        with store.connect() as db:
            # Use the real catalog schema without invoking tracker clients.
            columns=[r['name'] for r in db.execute('PRAGMA table_info(releases)')]
            assert 'data' in columns
            db.execute('INSERT INTO releases(id,movie,data,updated) VALUES (?,?,?,?)',
                ('r','m',json.dumps({'magnet':'magnet:?xt=urn:btih:'+'a'*40}),1))
            db.execute("INSERT INTO source_index_jobs(release,due) VALUES ('r',0)")
        called=[]
        async def add(magnet, metadata_only):
            assert metadata_only; called.append(magnet); return 'hash'
        async def forbidden(rid): raise AssertionError('Tracker called')
        manager=SimpleNamespace(add=add,release_metadata=lambda key:None)
        worker=SourceIndex(store,None,manager,forbidden)
        await worker.prepare_known(set())
        with store.connect() as db:
            assert db.execute('SELECT torrent FROM source_prepared').fetchone()[0]=='hash'
        assert len(called)==1
    asyncio.run(check())


def test_large_old_tracker_frontier_does_not_starve_other_provider(tmp_path):
    async def check():
        store=Store(tmp_path)
        with store.connect() as db:
            db.executemany('INSERT INTO source_index_jobs(release,due) VALUES (?,0)',
                           [('rutracker:'+str(n),) for n in range(200)])
            db.execute("INSERT INTO source_index_jobs(release,due) VALUES ('kinozal:1',1)")
        started=[]; both=asyncio.Event()
        async def start(rid):
            started.append(rid)
            if len(started)==2: both.set()
            await asyncio.Event().wait()
        worker=SourceIndex(store,SimpleNamespace(config={'providers':['rutracker','kinozal']}),None,start)
        task=asyncio.create_task(worker.run())
        try:
            await asyncio.wait_for(both.wait(),2)
            assert {rid.split(':')[0] for rid in started}=={'rutracker','kinozal'}
        finally:
            task.cancel(); await asyncio.gather(task,return_exceptions=True)
    asyncio.run(check())
