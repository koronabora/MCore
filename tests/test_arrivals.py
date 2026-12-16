import asyncio
import json
import time
from types import SimpleNamespace

from mcore import arrivals,archive
from mcore.catalog import Catalog
from mcore.source_index import SourceIndex
from mcore.store import Store
from mcore.sync import Synchronizer


def test_existing_fronts_get_a_turn_without_resetting_failures_or_deep_work(tmp_path):
    store=Store(tmp_path)
    sync=Synchronizer(SimpleNamespace(store=store,config={'providers':['rutracker']}))
    with store.connect() as db:
        for key,path,due,attempts in [
                ('old','/forum/viewforum.php?f=7&start=50',1,0),
                ('normal','/forum/viewforum.php?f=555',2,0),
                ('popular','/forum/viewforum.php?f=313',3,0),
                ('failed','/forum/viewforum.php?f=312',time.time()+900,2),
                ('root','/forum/index.php',4,0)]:
            db.execute("INSERT INTO sync_jobs VALUES (?,'archive','rutracker',?,?,?,'',1)",
                       (key,json.dumps({'path':path}),due,attempts))
        arrivals.seed(db,'rutracker',21600)
        arrivals.seed(db,'rutracker',21600)
        assert db.execute('SELECT count(*) FROM archive_watch').fetchone()[0]==3
        assert arrivals.next_page(db,'rutracker',1)['id']=='normal'
        assert arrivals.next_page(db,'kinozal',0) is None
    assert sync._next_job('rutracker',0)[0]['id']=='popular'
    assert sync._next_job('rutracker',0)[0]['id']=='old'
    with Store(tmp_path).connect() as db:
        assert db.execute("SELECT due FROM sync_jobs WHERE id='failed'").fetchone()[0]>time.time()
        assert arrivals.next_page(db,'rutracker',0)['id']=='popular'


def test_new_releases_are_durable_and_a_full_front_schedules_overflow(tmp_path,monkeypatch):
    async def run():
        store=Store(tmp_path)
        config=dict(providers=['kinozal'],torapi_url='http://localhost:1',sync_seconds=21600)
        catalog=Catalog(store,config)
        sync=Synchronizer(catalog)
        front='/browse.php?c=1002&page=0'
        second='/browse.php?c=1002&page=1'
        async def page(*args,**kwargs):
            return [dict(Id='11',Title='Пример (2026)')],[second],[]
        monkeypatch.setattr(archive,'page',page)
        try:
            with store.connect() as db:
                first=sync.enqueue(db,'archive','kinozal',{'path':front},0)
                deep=sync.enqueue(db,'archive','kinozal',{'path':second},0)
                db.execute('UPDATE sync_jobs SET completed=10,due=21610 WHERE id=?',(deep,))
                sync.enqueue(db,'detail','kinozal',{'release':'kinozal:older'},1)
            assert await sync.step('kinozal')
            with store.connect() as db:
                assert db.execute('SELECT depth FROM archive_watch WHERE job=?',(deep,)).fetchone()[0]==1
                assert db.execute('SELECT due FROM sync_jobs WHERE id=?',(first,)).fetchone()[0]>=time.time()+590
                assert db.execute('SELECT release FROM fresh_releases').fetchone()[0]=='kinozal:11'
                assert db.execute('SELECT count(*) FROM source_index_jobs').fetchone()[0]==1
                assert arrivals.follow(db,'kinozal','category:1002',[{'Id':'11'}],[second],0) is None
                db.execute('UPDATE sync_jobs SET due=0 WHERE id=?',(first,))
            assert await Synchronizer(catalog).step('kinozal')
            assert sync.progress()['arrivals'][0]['new_24h']==1
            sync.lane_turns['kinozal','detail']=1
            assert json.loads(sync._next_job('kinozal',1)[0]['payload'])['release']=='kinozal:11'
            index=SourceIndex(store,catalog,None,None)
            index.preparation_turns['kinozal']=1
            assert index._frontier(time.time(),[])[2][0]['fresh']==1
            with store.connect() as db:
                db.execute('UPDATE source_index_jobs SET due=?',(time.time()+3600,))
            assert not index._frontier(time.time(),[])[2]
        finally:
            await catalog.close()
    asyncio.run(run())


def test_follow_only_adjacent_pages_within_budget(tmp_path):
    with Store(tmp_path).connect() as db:
        rows=[dict(Id='23')]
        path='/forum/viewforum.php?f=313&start='
        assert arrivals.follow(db,'rutracker','forum:313',rows,[path+'50'],0)==path+'50'
        assert arrivals.follow(db,'rutracker','forum:313',rows,[path+'500'],0) is None
        assert arrivals.follow(db,'rutracker','forum:313',rows,[path+'200'],3) is None
