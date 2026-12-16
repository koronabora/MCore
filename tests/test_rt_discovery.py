import asyncio
import json
import time
from types import SimpleNamespace

import pytest

from mcore import archive,rt_sections
from mcore.catalog import Catalog,normalize
from mcore.source_index import SourceIndex
from mcore.store import Store
from mcore.sync import Synchronizer


def test_tree_discovery_without_enabling_entire_mixed_categories(tmp_path):
    store=Store(tmp_path)
    sync=Synchronizer(SimpleNamespace(store=store,metadata=object(),config={'providers':['rutracker']}))
    sync.seed()
    tree={k:{} for k in rt_sections.VIDEO}
    tree.update({'18':{'911':[1574]},'26':{'2238':[3333],'1366':[1394]},'25':{'2157':list(range(5000,6000))}})
    names={str(i):'Book' for i in range(5000,6000)}
    names.update({'911':'Сериалы','1574':'Сериалы Латинской Америки с озвучкой (раздачи папками)',
                  '2238':'Видео HD','3333':'Новый подраздел HD','1366':'Mac','1394':'Обработка видео',
                  '2157':'Кино, театр, ТВ, мультипликация, цирк'})
    raw='<pre>'+json.dumps({'result':{'tree':tree,'f':names}})+'</pre>'
    for _ in range(2):
        rt_sections.update_tree(store,sync.enqueue,raw)
    with pytest.raises(ValueError):
        rt_sections.update_tree(store,sync.enqueue,'<html>unavailable</html>')
    with store.connect() as db:
        paths=[json.loads(r[0])['path'] for r in db.execute("SELECT payload FROM sync_jobs WHERE kind='archive'")]
        assert paths.count('/forum/viewforum.php?f=3333')==1
        assert all('/forum/viewforum.php?f='+fid in paths for fid in rt_sections.ANCHORS)
        assert '/forum/viewforum.php?f=1394' not in paths and '/forum/viewforum.php?f=2157' not in paths
        assert db.execute("SELECT title FROM archive_sections WHERE section='forum:1574'").fetchone()[0]==names['1574']
    html='<div class="forumlink"><a href="viewforum.php?f=1574">'+names['1574']+'</a></div>'
    assert archive.parse('rutracker',html,'/forum/viewforum.php?f=911')[1]==['/forum/viewforum.php?f=1574']


def test_weekly_only_after_success_and_only_while_empty(tmp_path):
    store=Store(tmp_path)
    sync=Synchronizer(SimpleNamespace(store=store))
    now=time.time()
    with store.connect() as db:
        for i in range(4):
            sync.enqueue(db,'archive','rutracker',{'path':f'/forum/viewforum.php?f={i}'},now)
        db.execute('UPDATE sync_jobs SET completed=? WHERE rowid<>1',(now,))
        db.execute('UPDATE sync_jobs SET attempts=3 WHERE rowid=2')
        db.execute("INSERT INTO archive_seen VALUES ('rutracker','forum:2','rutracker:9',1)")
        rt_sections.spread_empty(db)
        rt_sections.spread_empty(db)
        due=[r[0] for r in db.execute('SELECT due FROM sync_jobs ORDER BY rowid')]
        assert due[:3]==[now]*3 and due[-1]>=now+rt_sections.WEEK
        assert rt_sections.slow_section(db,'forum:3')
        db.execute("INSERT INTO archive_seen VALUES ('rutracker','forum:3','rutracker:8',1)")
        assert not rt_sections.slow_section(db,'forum:3')


def test_offtopic_hidden_from_search_but_history_and_video_survive(tmp_path):
    async def run():
        store=Store(tmp_path)
        catalog=Catalog(store,{'providers':['rutracker'],'torapi_url':'http://localhost:1'})
        try:
            item=normalize('rutracker',{'Id':'1','Title':'Тестовый пример (2024)'})
            catalog.put(item)
            with store.connect() as db:
                db.execute("INSERT INTO archive_seen VALUES ('rutracker','forum:1386','rutracker:1',1)")
            assert not catalog.movies('пример') and not catalog.movies()
            assert catalog.release(item['id']) and catalog.movie_releases(item['movie'])
            with store.connect() as db:
                db.execute("INSERT INTO source_files VALUES ('rutracker:1',0,'{}')")
            assert catalog.movies('пример')
        finally:
            await catalog.close()
    asyncio.run(run())


def test_recent_magnets_do_not_skip_retry_deadlines_or_backlog(tmp_path):
    store=Store(tmp_path)
    with store.connect() as db:
        for rid in ('a','b','c','d'):
            db.execute("INSERT INTO releases VALUES (?,'m',?,0)",(rid,json.dumps({'magnet':'magnet:?xt=test'})))
            db.execute("INSERT INTO source_index_jobs(release,due) VALUES (?,?)",(rid,time.time()+900 if rid=='c' else 0))
        db.execute("INSERT INTO source_prepared VALUES ('d','t',1)")
    index=SourceIndex(store,None,None,None)
    _,rows,_=index._known_page('',['b','c','d'])
    assert [r['release'] for r in rows]==['b','a']


def test_partial_archive_replay_keeps_inventory_and_queue_consistent(tmp_path):
    async def run():
        store=Store(tmp_path)
        catalog=Catalog(store,{'providers':['rutracker'],'torapi_url':'http://localhost:1'})
        sync=Synchronizer(catalog)
        rows=[{'Id':str(i),'Title':f'Премьера {i} (2024)'} for i in range(13)]
        original=catalog.put
        def fail(item,db):
            if item['id']=='rutracker:7':
                raise ValueError('interrupted')
            original(item,db)
        try:
            catalog.put=fail
            with pytest.raises(ValueError):
                await sync._store_rows('rutracker','forum:1574',rows)
            with store.connect() as db:
                assert db.execute('SELECT count(*) FROM archive_seen').fetchone()[0]==5
            catalog.put=original
            await sync._store_rows('rutracker','forum:1574',rows)
            with store.connect() as db:
                for table in ('releases','archive_seen','source_index_jobs','sync_jobs'):
                    assert db.execute(f'SELECT count(*) FROM {table}').fetchone()[0]==len(rows)
        finally:
            await catalog.close()
    asyncio.run(run())
