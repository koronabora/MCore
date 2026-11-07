import json
import pytest
from mcore import episodes, manifests, series_numbering
from mcore.store import Store


@pytest.mark.parametrize('name,expected',[
    ('Show/Season 6/S 06 ep 07 Ocarina.mpg',('s006e0007',6,7)),
    ('Show/Сезон 2/Эпизод 03.mpg',('s002e0003',2,3)),
    ('Show/Season 2/ep_03_Title.mpg',('s002e0003',2,3)),
    ('Show/Season 6/S 06 ep 07 Ocarina - Thanks for the Crabapples.mpg',('',None,None)),
    ('Show/Season 5/S 05 ep 18B Box Prince.mpg',('',None,None)),
    ('Show/Season 1/S02E03.mpg',('',None,None)),
    ('Show.S01E01-E02.mpg',('',None,None)),
])
def test_path_evidence_and_ambiguous_story_numbering(name,expected):
    assert episodes.identify(name,dict(season='1'))==expected


def test_original_list_of_seasons_is_not_single_season_total():
    title='Время приключений / Adventure Time / Сезон: 1, 2, 3, 4, 5, 6 / Серии: 1-89 из 89 [2010-2015, DVB]'
    result=series_numbering.parse(title)
    assert result['seasons']==[1,2,3,4,5,6] and result['total']==89


def test_remux_files_are_work_scoped_and_do_not_inflate_first_season(tmp_path):
    store=Store(tmp_path)
    release=dict(id='r',movie='m',torrent_id='t',series=True,season='1',release_title='Show / S1E1-89 of 89')
    names=['Show/Season 1/S 01 ep 01 Story A - Story B.mpg',
           'Show/Season 1/S 01 ep 02 Story C - Story D.mpg',
           'Show/Season 6/S 06 ep 07 Ocarina.mpg']
    manifest=dict(files=[dict(index=i,name=name,size=1000) for i,name in enumerate(names)])
    manifests.save(store,'r','t',manifest)
    with store.connect() as db:
        db.execute('INSERT INTO season_metadata VALUES (?,?,?,?)',('m',1,89,'catalog:season-wide-v4'))
    other=dict(id='other',movie='m',series=True,season='1',release_title='Show / S1E1-26 of 26')
    result=episodes.catalog(store,[release,other],['m'],'u')
    assert result['season_totals']=={1:26}
    works={w['id']:w for w in result['works']}
    assert set(works)=={'release:r:season:1','s006e0007'}
    assert len(works['release:r:season:1']['sources'])==2
    assert works['s006e0007']['sources'][0]['index']==2
    assert all(s.get('episode') for s in result['media_sources'])
    assert result['complete_seasons']['r']==[]
    with store.connect() as db:
        assert json.loads(db.execute('SELECT data FROM torrent_manifests').fetchone()[0])['files']==manifest['files']


def test_cached_combined_file_does_not_keep_obsolete_episode_identity(tmp_path):
    store=Store(tmp_path)
    release=dict(id='r',movie='m',series=True,season='1',release_title='Show S1E1-26 of 26')
    old=dict(index=0,name='Show.S01E01 Story A - Story B.mkv',size=1000,torrent='t',release='r',
             episode='s001e0001',season=1,number=1)
    with store.connect() as db:
        db.execute('INSERT INTO source_files VALUES (?,?,?)',('r',0,json.dumps(old)))
        db.execute('INSERT INTO episode_history VALUES (?,?,?,?,?,?,?,?,?)',('u','m','s001e0001',123,1000,0,'t',0,10))
    result=episodes.catalog(store,[release],['m'],'u')
    assert result['works'][0]['id']=='file:t:0'
    assert result['works'][0]['position']==123
    with store.connect() as db:
        assert json.loads(db.execute('SELECT data FROM source_files').fetchone()[0])==old
