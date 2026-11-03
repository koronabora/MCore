import json
import pytest

from mcore import episodes
from mcore.store import Store


@pytest.mark.parametrize('suffix', ['720p', '1080p', '2160p'])
def test_resolution_is_not_a_second_episode(suffix):
    assert episodes.identify(f'Disenchantment.S01E01.{suffix}.TVShows.mkv', {'season':'1'}) == ('s001e0001',1,1)


@pytest.mark.parametrize('name', ['S01E01-02.mkv', 'S01E01E02.mkv', 'S01E01.E02.720p.mkv', 'S01E01-02.1080p.mkv'])
def test_combined_episodes_remain_ambiguous(name):
    assert episodes.identify(name, {'season':'1'}) == ('',None,None)


@pytest.mark.parametrize('title, season, count, complete', [
    ('Disenchantment / S1E1-20 of 20', '1', 20, True),
    ('Disenchantment / S01E01–E20 of 20', '1', 20, True),
    ('Disenchantment / S1E1-20 из 20', '1', 20, True),
    ('Disenchantment / S1E1-20 of 20', '1', 19, False),
    ('Disenchantment / S1E1-19 of 20', '1', 19, False),
    ('Disenchantment / S1E1-20', '1', 20, False),
    ('Disenchantment / S2E1-20 of 20', '1', 20, False),
    ('Disenchantment / S1E1-20 of 20', '1-2', 20, False),
])
def test_compact_complete_season_requires_declared_total_and_all_files(tmp_path, title, season, count, complete):
    store = Store(tmp_path)
    release = dict(id='r', movie='m', series=True, season=season, release_title=title, torrent_id='t')
    episodes.register(store, release, 't', [dict(index=n-1, name=f'Disenchantment.S01E{n:02}.720p.TVShows.mkv', size=100) for n in range(1,count+1)])
    result = episodes.catalog(store, [release], ['m'], 'u')
    assert result['complete_seasons']['r'] == ([1] if complete else [])
    assert len(result['works'])==count


def test_duplicate_episode_does_not_fill_a_missing_episode(tmp_path):
    store = Store(tmp_path)
    release = dict(id='r', movie='m', series=True, season='1', release_title='S1E1-20 of 20')
    numbers = list(range(1,20))+[19]
    episodes.register(store,release,'t',[dict(index=i,name=f'cut{i}/S01E{n:02}.720p.mkv',size=1) for i,n in enumerate(numbers)])
    assert episodes.catalog(store,[release],['m'],'u')['complete_seasons']['r']==[]


def test_smaller_release_claim_cannot_override_season_total(tmp_path):
    store = Store(tmp_path)
    full = dict(id='full', movie='m', series=True, season='1', release_title='S1E1-20 of 20')
    pack = dict(full,id='pack',release_title='S1E1-40 of 40')
    files = [dict(index=n-1,name=f'S01E{n:02}.720p.mkv',size=1) for n in range(1,21)]
    episodes.register(store,full,'t',files)
    result = episodes.catalog(store,[full,pack],['m'],'u')
    assert result['season_totals']=={1:40}
    assert result['complete_seasons']=={'full':[]}
    episodes.register(store,pack,'pack-t',files)
    result = episodes.catalog(store,[full,pack],['m'],'u')
    assert result['complete_seasons']=={'full':[],'pack':[]}


def test_ten_of_ten_is_incomplete_when_other_manifest_has_twenty(tmp_path):
    store = Store(tmp_path)
    half = dict(id='half',movie='m',series=True,season='1',release_title='S1E1-10 of 10')
    full = dict(half,id='full',release_title='Season 1')
    with store.connect() as db:
        for r in (half,full):
            db.execute('INSERT INTO releases VALUES (?,?,?,?)',(r['id'],'m',json.dumps(r),1))
    for r,count in ((half,10),(full,20)):
        episodes.register(store,r,r['id'],[dict(index=n-1,name=f'S01E{n:02}.mkv',size=1) for n in range(1,count+1)])
    result = episodes.catalog(store,[half,full],['m'],'u')
    assert result['season_totals']=={1:20}
    assert result['complete_seasons']=={'half':[],'full':[1]}
    # Restart / failed refresh / temporarily missing larger source retain evidence.
    store = Store(tmp_path)
    episodes.register(store,full,'full',[])
    assert episodes.catalog(store,[half],['m'],'u')['complete_seasons']=={'half':[]}
    with store.connect() as db:
        assert db.execute('SELECT total FROM season_metadata WHERE movie=?',('m',)).fetchone()[0]==20


def test_extra_special_does_not_disable_an_otherwise_complete_season(tmp_path):
    store = Store(tmp_path)
    release = dict(id='r',movie='m',series=True,season='1',release_title='S1E1-2 of 2')
    episodes.register(store,release,'t',[dict(index=n-1,name=f'S01E{n:02}.mkv',size=1) for n in (1,2,3)])
    assert episodes.catalog(store,[release],['m'],'u')['complete_seasons']['r']==[1]


def test_external_season_total_overrides_smaller_release_claim(tmp_path):
    store = Store(tmp_path)
    release = dict(id='r',movie='m',series=True,season='1',release_title='S1E1-10 of 10')
    with store.connect() as db:
        db.execute('INSERT INTO season_metadata VALUES (?,?,?,?)',('m',1,20,'imdb:fixture'))
    episodes.register(store,release,'t',[dict(index=n-1,name=f'S01E{n:02}.mkv',size=1) for n in range(1,11)])
    assert episodes.catalog(store,[release],['m'],'u')['complete_seasons']=={'r':[]}


def test_totals_can_be_saved_in_catalog_batch_transaction(tmp_path):
    store = Store(tmp_path)
    release = dict(id='r',movie='m',series=True,season='1',release_title='S1E1-10 of 20')
    with store.connect() as db:
        db.execute('INSERT INTO releases VALUES (?,?,?,?)',('r','m',json.dumps(release),1))
        episodes.refresh_season_totals(store,'m',connection=db)
        assert db.execute('SELECT total FROM season_metadata').fetchone()[0]==20


def test_multiseason_manifest_does_not_apply_pack_total_to_first_season(tmp_path):
    store = Store(tmp_path)
    pack = dict(id='pack',movie='m',series=True,season='1',release_title='S1E1-6 of 6')
    a = dict(pack,id='a',release_title='S1E1-3 of 3')
    b = dict(pack,id='b',season='2',release_title='S2E1-3 of 3')
    episodes.register(store,pack,'t',[dict(index=(s-1)*3+n-1,name=f'S{s:02}E{n:02}.mkv',size=1) for s in (1,2) for n in (1,2,3)])
    result = episodes.catalog(store,[a,b,pack],['m'],'u')
    assert result['season_totals']=={1:3,2:3}
    assert result['complete_seasons']['pack']==[1,2]


@pytest.mark.parametrize('title,season', [('Сезон 1 / E01-20 of 20','1'), ('Сезон 1 / Серии 1-20 (20)','1'), ('Серии: 1-20 из 20',''), ('1 сезон: 1-20 серии из 20','1'), ('S1E1-20 (20)','1')])
def test_other_complete_title_forms_and_manifest_inferred_season(tmp_path,title,season):
    store = Store(tmp_path)
    release = dict(id='r',movie='m',series=True,season=season,release_title=title)
    episodes.register(store,release,'t',[dict(index=n-1,name=f'S01E{n:02}.720p.mkv',size=1) for n in range(1,21)])
    assert episodes.catalog(store,[release],['m'],'u')['complete_seasons']['r']==[1]


def test_old_manifests_reinterpreted_and_catalog_version_invalidates_client_snapshot(tmp_path, monkeypatch):
    store = Store(tmp_path)
    release = dict(id='r', movie='m', series=True, season='1', release_title='S1E1-2 of 2', torrent_id='t')
    episodes.register(store, release, 't', [dict(index=n-1, name=f'S01E{n:02}.720p.mkv', size=1) for n in (1,2)])
    with store.connect() as db:
        for row in db.execute('SELECT * FROM source_files').fetchall():
            data = json.loads(row['data'])
            data.update(episode='file:t:'+str(row['file']), season=None, number=None)
            db.execute('UPDATE source_files SET data=? WHERE release=? AND file=?',(json.dumps(data),row['release'],row['file']))
        db.execute('INSERT INTO episode_history VALUES (?,?,?,?,?,?,?,?,?)', ('u','m','file:t:0',12000,60000,0,'t',0,10))
        saved = list(db.execute('SELECT * FROM episode_history'))
    result = episodes.catalog(store,[release],['m'],'u')
    assert result['complete_seasons']['r']==[1]
    assert [w['id'] for w in result['works']]==['s001e0001','s001e0002']
    assert result['works'][0]['position']==12000 and result['works'][0]['last_watched']
    with store.connect() as db:
        assert list(db.execute('SELECT * FROM episode_history'))==saved
    episodes.register(store, release, 't', [dict(index=n-1, name=f'S01E{n:02}.720p.mkv', size=1) for n in (1,2)])
    refreshed = episodes.catalog(store,[release],['m'],'u')
    assert refreshed['works'][0]['position']==12000 and refreshed['works'][0]['last_watched']
    current = episodes.version(store,[release],['m'],'u')
    monkeypatch.setattr(episodes,'SOURCE_CATALOG_VERSION',1)
    assert current != episodes.version(store,[release],['m'],'u')
