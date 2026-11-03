import json
import pytest
from mcore import episodes, series_numbering as numbering
from mcore.catalog import Catalog, normalize
from mcore.metadata import parse_detail
from mcore.store import Store


@pytest.mark.parametrize('title,seasons,parts,span,total', [
    ('Сезон: 2 / Часть: 4 / Серии: 11-20 из 20',[2],[4],list(range(11,21)),20),
    ('S01E01–E10 of 20',[1],[],list(range(1,11)),20),
    ('Сезоны: 1, 2, 5-7 / Серии: 1-13 (13)',[1,2,5,6,7],[],list(range(1,14)),13),
    ('3 сезон: 1-31, 33-77 серии из 78',[3],[],list(range(1,32))+list(range(33,78)),78),
    ('[02x01-08 из 10]',[2],[],list(range(1,9)),10),
    ('Season 3 Part 2 [E10 of 10]',[3],[2],[10],10),
    ('S5E1-6 of ? (205-210)',[5],[],list(range(1,7)),None),
    ('Сезон 2026 / 1080p',[],[],[],None),
])
def test_title_forms(title,seasons,parts,span,total):
    result=numbering.parse(title)
    assert (result['seasons'],result['parts'],result['episodes'],result['total'])==(seasons,parts,span,total)


def release(part,season,first,last,total):
    title=f'Show / Сезон: {season} / Часть: {part} / Серии: {first}-{last} из {total}'
    return dict(id=f'r{part}',movie='m',series=True,season=str(season),release_title=title,tracker_title=title)


def files(season,count=10):
    return [dict(index=n-1,name=f'S{season:02}E{n:02}.1080p.mkv',size=100) for n in range(1,count+1)]


def test_parts_are_parent_season_episodes_and_history_follows_physical_file(tmp_path):
    store=Store(tmp_path)
    a,b,c=release(3,2,1,10,20),release(4,2,11,20,20),release(5,3,1,10,10)
    for r,part in ((a,3),(b,4),(c,5)):
        episodes.register(store,r,r['id'],files(part))
    with store.connect() as db:
        db.execute('INSERT INTO episode_history VALUES (?,?,?,?,?,?,?,?,?)',('u','m','s004e0001',12000,60000,0,'r4',0,100))
    result=episodes.catalog(store,[a,b,c],['m'],'u')
    works={w['id']:w for w in result['works']}
    assert len(works)==30
    assert works['s002e0011']['sources'][0]['release']=='r4'
    assert works['s003e0001']['sources'][0]['release']=='r5'
    assert works['s002e0011']['position']==12000
    assert works['s002e0011']['last_watched']
    assert works['s003e0001']['position']==0
    assert result['complete_seasons']=={'r3':[],'r4':[],'r5':[3]}
    with store.connect() as db:
        assert db.execute('SELECT episode FROM episode_history').fetchone()[0]=='s004e0001'


@pytest.mark.parametrize('span',['E10 of 10','E1-10 of 10'])
def test_unproven_anime_part_is_not_merged_into_other_part(tmp_path,span):
    store=Store(tmp_path)
    r=dict(id='r',movie='m',series=True,season='3',release_title=f'Season 3 Part 2 [{span}]')
    episodes.register(store,r,'t',files(3))
    result=episodes.catalog(store,[r],['m'],'u')
    assert all(w['id'].startswith('file:') and w['season'] is None for w in result['works'])
    assert result['complete_seasons']['r']==[]
    assert result['season_totals']=={}


def test_incomplete_manifest_does_not_guess_offset(tmp_path):
    store=Store(tmp_path); r=release(4,2,11,20,20)
    episodes.register(store,r,'t',files(4,9))
    result=episodes.catalog(store,[r],['m'],'u')
    assert all(w['season'] is None for w in result['works'])
    assert result['complete_seasons'][r['id']]==[]


def test_complete_parent_season_with_multiple_parts_keeps_canonical_files(tmp_path):
    store=Store(tmp_path)
    r=release('1-2',1,1,20,20)
    episodes.register(store,r,'t',files(1,20))
    result=episodes.catalog(store,[r],['m'],'u')
    assert len(result['works'])==20
    assert result['complete_seasons'][r['id']]==[1]


def test_first_anime_part_does_not_claim_whole_season(tmp_path):
    store=Store(tmp_path); r=release(1,3,1,12,12)
    episodes.register(store,r,'t',files(3,12))
    result=episodes.catalog(store,[r],['m'],'u')
    assert result['works'][0]['id']=='s003e0001'
    assert result['complete_seasons'][r['id']]==[]


def test_raw_tracker_title_and_parts_survive_indexer_refresh(tmp_path):
    store=Store(tmp_path)
    config=dict(torapi_url='http://localhost',providers=['rutracker'])
    catalog=Catalog(store,config)
    raw='Show / Сезон: 2 / Часть: 4 / Серии: 11-20 из 20 [2022]'
    parsed=parse_detail('rutracker','<a id="topic-title">'+raw.replace('Show','Sh<wbr>ow')+'</a><div class="post_body">Описание: Test</div>','https://rutracker.org/')
    assert parsed['detail_title']==raw
    item=normalize('rutracker',dict(Id='1',Title=raw,TitleOrigin='tracker-detail'))
    item['detail_verified']=True
    catalog.put(item)
    catalog.put(normalize('rutracker',dict(Id='1',Title='Show / S2E11-20 of 20 [2022]',Seeds=15)))
    result=catalog.release('rutracker:1')
    assert result['release_title']==raw and result['tracker_title']==raw
    assert result['numbering']['parts']==[4]
    assert result['seeds']==15


def test_recalculation_replaces_old_derived_total_but_keeps_external(tmp_path):
    store=Store(tmp_path); r=release(5,3,1,10,10)
    with store.connect() as db:
        db.execute('INSERT INTO releases VALUES (?,?,?,?)',(r['id'],'m',json.dumps(r),1))
        db.execute('INSERT INTO season_metadata VALUES (?,?,?,?)',('m',5,10,'catalog:season-wide-v3'))
        db.execute('INSERT INTO season_metadata VALUES (?,?,?,?)',('m',1,20,'imdb:fixture'))
    episodes.register(store,r,r['id'],files(5))
    with store.connect() as db:
        assert {r['season']:r['total'] for r in db.execute('SELECT * FROM season_metadata')}=={1:20,3:10}


@pytest.mark.parametrize('name,expected',[
    ('Show_S02E11_1080p.mkv',('s002e0011',2,11)),
    ('Show_2x11.mkv',('s002e0011',2,11)),
    ('Show.2x11-12.mkv',('',None,None)),
    ('Show.S02E11-12.mkv',('',None,None)),
])
def test_filename_boundaries_and_combined_episodes(name,expected):
    assert episodes.identify(name,{'season':'2'})==expected


def test_discover_series_sections_and_subcategories():
    from mcore import archive
    html='<div id="c-18"><div class="forumlink"><a href="viewforum.php?f=9">Зарубежные сериалы</a></div><div class="subforums"><a href="viewforum.php?f=10">HD</a></div></div>'
    assert all(s['series'] for s in archive.sections('rutracker',html,'/forum/index.php'))
    assert len(archive.sections('rutracker',html,'/forum/index.php'))==2
    html='<select name="c"><option value="45">Сериал - Русский</option><option value="46">Сериал - Буржуйский</option><option value="32">Программы</option></select>'
    assert len(archive.sections('kinozal',html,'/browse.php?c=1001&page=0'))==2
    html='<div id="c-9"><div class="forumlink"><a href="viewforum.php?f=1016">Программы для работы с мультимедиа и 3D</a></div></div>'
    assert not archive.sections('rutracker',html,'/forum/index.php')[0]['series']
