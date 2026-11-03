import asyncio
from mcore.catalog import Catalog, normalize
from mcore.store import Store


def release(rid, original, year, season='1'):
    return normalize('rutracker', {'Id': str(rid), 'Title': f'Человек-паук / {original} / Сезон: {season} / Серии: 1-26 [ {year}, WEB-DL 720p]'})


def test_translated_title_does_not_merge_remakes_or_live_action(tmp_path):
    async def check():
        c = Catalog(Store(tmp_path), dict(providers=['rutracker'], torapi_url='http://localhost:1'))
        rows = [release(1, 'Spiderman (Toei)', 1978), release(2, "Marvel's Spider-Man", 2017),
                release(3, 'Spider-Man: The Animated Series', 1994), release(4, 'Spider-Man', 1967),
                release(5, 'Spider-Man', 1981)]
        for row in rows:
            c.put(row)
        assert len({c.release(r['id'])['movie'] for r in rows}) == 5
        season2 = release(6, "Marvel's Spider-Man", 2019, '2')
        c.put(season2)
        assert c.release(season2['id'])['movie'] == c.release(rows[1]['id'])['movie']
        await c.close()
    asyncio.run(check())


def test_ambiguous_legacy_alias_never_returns_multiple_works(tmp_path):
    async def check():
        c = Catalog(Store(tmp_path), dict(providers=['rutracker'], torapi_url='http://localhost:1'))
        for row in (release(1, 'Spiderman', 1978), release(2, "Marvel's Spider-Man", 2017)):
            row['movie_aliases'] = ['mixed-old-card']
            c.put(row)
        assert c.movie_releases('mixed-old-card') == []
        await c.close()
    asyncio.run(check())
