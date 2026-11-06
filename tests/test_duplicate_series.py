import asyncio
import json
from mcore.catalog import Catalog, normalize
from mcore.identity import compatible
from mcore.store import Store


def test_existing_series_groups_reconcile_without_losing_release_aliases(tmp_path):
    async def check():
        c=Catalog(Store(tmp_path),dict(providers=['kinozal'],torapi_url='http://localhost:1'))
        titles=[
            'Разочарование (1-2 сезоны: 1-20 серии) / Disenchantment / 2018 / WEB-DL',
            'Разочарование (3 сезон: 1-10 серии) / Disenchantment / 2021 / WEB-DL',
            'Разочарование (1-2 сезоны: 1-20 серии) / 2018-2019 / WEB-DL',
            'Разочарование (1-2, 5 сезоны: 1-30 серии) / Disenchantment / 2018-2023 / WEB-DLRip']
        try:
            rows=[normalize('kinozal',{'Id':str(i+1),'Title':title}) for i,title in enumerate(titles)]
            with c.store.connect() as db:
                for i,r in enumerate(rows):
                    mid='main' if i<2 else 'duplicate'+str(i)
                    r.update(movie=mid,identity_version=3)
                    db.execute('INSERT INTO releases VALUES (?,?,?,?)',(r['id'],mid,json.dumps(r),1))
                    rowid=db.execute('INSERT INTO release_search(release,terms) VALUES (?,?)',(r['id'],c.search_terms(r))).lastrowid
                    db.execute('INSERT INTO release_search_keys VALUES (?,?)',(r['id'],rowid))
                    db.execute('INSERT OR IGNORE INTO title_links VALUES (?,?,?,?)',('разочарование','series','',mid))
                db.execute("INSERT INTO retired_movie_aliases VALUES ('duplicate3')")
            c.put(dict(rows[0]))
            cards=c.movies('Разочарование')
            assert len(cards)==1 and len(cards[0]['releases'])==4
            for r in rows:
                saved=c.release(r['id'])
                assert saved['movie']=='main'
                if r['movie']!='main': assert r['movie'] in saved['movie_aliases']
                assert len(c.movie_releases(r['movie']))==4
            # Repeated archive/indexer updates must not split the card again.
            for i,title in enumerate(titles): c.put(normalize('kinozal',{'Id':str(i+1),'Title':title}))
            assert len(c.movies('Разочарование'))==1
        finally: await c.close()
    asyncio.run(check())


def test_missing_original_does_not_bridge_conflicting_series(tmp_path):
    async def check():
        c=Catalog(Store(tmp_path),dict(providers=['kinozal'],torapi_url='http://localhost:1'))
        try:
            a=normalize('kinozal',{'Id':'1','Title':'Название / First Original / Сезон: 2 [2021, WEB-DL]'})
            b=normalize('kinozal',{'Id':'2','Title':'Название / Other Original / Сезон: 2 [2021, WEB-DL]'})
            unknown=normalize('kinozal',{'Id':'3','Title':'Название / Сезон: 1 [2020, WEB-DL]'})
            c.put(a); c.put(b); c.put(unknown)
            assert len(c.movies('Название'))==3
            remake=normalize('kinozal',{'Id':'4','Title':'Название / Сезон: 1 [2025, WEB-DL]'})
            assert not compatible(unknown,remake)
        finally: await c.close()
    asyncio.run(check())
