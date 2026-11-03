import asyncio
import json
from mcore.catalog import Catalog, normalize
from mcore.identity import compatible
from mcore.store import Store


def test_shared_external_id_cannot_bridge_unrelated_titles():
    a = normalize('rutracker', {'Id':'1', 'Title':'Футурама / Futurama / Сезон: 1 [1999, HDTV]'})
    b = normalize('rutracker', {'Id':'2', 'Title':'Симпсоны / The Simpsons / Сезон: 1 [1999, HDTV]'})
    a['external_ids'] = b['external_ids'] = {'imdb':'tt1234567'}
    assert not compatible(a,b)


def test_sports_matches_are_not_championship_aliases():
    a = normalize('rutracker', {'Id':'1', 'Title':'Чемпионат Мира 2026 / США - Бельгия [06.07.2026, Футбол, HDTV]'})
    b = normalize('rutracker', {'Id':'2', 'Title':'Чемпионат Мира 2026 / Франция - Германия [07.07.2026, Футбол, HDTV]'})
    assert not compatible(a,b)
    assert a['movie'] != b['movie']


def test_hiatus_and_original_after_season_are_preserved():
    a = normalize('rutracker',{'Id':'1','Title':'Футурама / Futurama / Сезон: 7 [2013, HDTV]'})
    b = normalize('rutracker',{'Id':'2','Title':'Футурама / Futurama / Сезон: 8 [2023, HDTV]'})
    assert compatible(a,b)
    a = normalize('rutracker',{'Id':'3','Title':'Инженерные идеи с Ричардом Хаммондом. Сезон 1, 2 и 3 / Engineering Connections with Richard Hammond. Series 1 & 2 & 3 [SATRip]'})
    b = normalize('rutracker',{'Id':'4','Title':'Инженерные идеи с Ричардом Хаммондом. Сезон 1, 2 и 3 / Engineering Connections with Richard Hammond. Series 1 & 2 & 3 [HDTVRip]'})
    assert compatible(a,b)


def test_relocation_updates_episode_links_and_preserves_progress(tmp_path):
    async def check():
        c = Catalog(Store(tmp_path),dict(providers=['rutracker'],torapi_url='http://localhost:1'))
        try:
            a = normalize('rutracker',{'Id':'1','Title':'Фильм / Film [2000, HDTV]'})
            a['torrent_id'] = 'torrent'
            c.put(a)
            companion = normalize('rutracker',{'Id':'2','Title':'Фильм / Film [2000, HDTV]'})
            c.put(companion)
            old = a['movie']
            with c.store.connect() as db:
                db.execute('INSERT INTO episode_files VALUES (?,?,?,?,?,?,?,?)',(a['id'],'torrent',0,old,'movie',None,None,'Film.mkv'))
                db.execute('INSERT INTO history VALUES (?,?,?,?,?,?)',('user',old,1234,1,'torrent',0))
            # A verified identity correction, not an ordinary re-index.
            with c.store.connect() as db:
                data = c.release(a['id']); data['identity_version'] = 0
                db.execute('UPDATE releases SET data=? WHERE id=?',(json.dumps(data),a['id']))
            a.update(normalize('rutracker',{'Id':'1','Title':'Фильм / Film [2001, HDTV]'}))
            a['movie'] = 'corrected'
            c.put(a)
            assert a['movie'] != old
            with c.store.connect() as db:
                assert db.execute('SELECT movie FROM episode_files').fetchone()[0] == a['movie']
                assert db.execute('SELECT movie,position FROM history').fetchone()[:] == (a['movie'],1234)
            fresh = normalize('rutracker',{'Id':'1','Title':'Фильм / Film [2001, HDTV]'})
            c.put(fresh)
            assert fresh['movie'] == a['movie']
        finally:
            await c.close()
    asyncio.run(check())


def test_bridge_checks_every_member_not_only_representatives(tmp_path):
    async def check():
        c = Catalog(Store(tmp_path),dict(providers=['rutracker'],torapi_url='http://localhost:1'))
        try:
            with c.store.connect() as db:
                for rid,year,mid in (('1',1995,'left'),('2',1994,'left'),('3',1995,'right'),('4',1996,'right')):
                    r = normalize('rutracker',{'Id':rid,'Title':f'Название / Original / Сезон: 1 [{year}, HDTV]'})
                    r['movie'] = mid
                    db.execute('INSERT INTO releases VALUES (?,?,?,?)',(r['id'],mid,json.dumps(r),1))
                    db.execute('INSERT OR IGNORE INTO title_links VALUES (?,?,?,?)',('original','series','',mid))
            bridge = normalize('rutracker',{'Id':'5','Title':'Название / Original / Сезон: 1 [1995, HDTV]'})
            c.put(bridge)
            assert c.release('rutracker:2')['movie'] != c.release('rutracker:4')['movie']
        finally:
            await c.close()
    asyncio.run(check())


def test_real_recheck_does_not_count_stale_cached_metadata(tmp_path):
    import time
    from types import SimpleNamespace
    from mcore.sync import Synchronizer
    async def check():
        store = Store(tmp_path)
        requested = time.time()
        item = dict(id='rutracker:1',movie='m',metadata_at=0,detail_verified=True)
        async def detail(rid):
            return item
        c = SimpleNamespace(store=store,config=dict(providers=['rutracker'],sync_seconds=60),jackett=True,detail=detail)
        sync = Synchronizer(c)
        with store.connect() as db:
            db.execute('INSERT INTO identity_rechecks(release,requested) VALUES (?,?)',(item['id'],requested))
            sync.enqueue(db,'detail','rutracker',{'release':item['id']},0)
        await sync.step()
        with store.connect() as db:
            row = db.execute('SELECT * FROM identity_rechecks').fetchone()
            assert row['checked']==0 and row['error']
            db.execute('UPDATE sync_jobs SET due=0')
        item['metadata_at']=time.time()
        await sync.step()
        assert sync.progress()['identity_rechecks']['completed']==1
        with store.connect() as db:
            assert db.execute('SELECT error FROM identity_rechecks').fetchone()[0]==''
    asyncio.run(check())
