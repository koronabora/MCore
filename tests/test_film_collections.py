from mcore import episodes, film_collections
from mcore.store import Store


YEARS=[2001,2002,2004,2005,2007,2009]


def releases():
    a=dict(id='a',movie='m',series=False,title='Гарри Поттер 1,2,3,4,5,6',
        release_title='Гарри Поттер 1,2,3,4,5,6 / Harry Potter [2001, 2002, 2004, 2005, 2007, 2009 гг., BDRip]')
    return a,dict(a,id='b')


def test_two_film_packs_merge_by_unique_year_and_keep_physical_resume(tmp_path):
    store=Store(tmp_path); a,b=releases()
    av=[dict(index=i,name=f'pack/Harry.Potter.{i+1:02}.{year}_[torrents.ru].avi',size=100) for i,year in enumerate(YEARS)]
    mkv=[dict(index=i,name=f'pack/({year}) Гарри Поттер — название.mkv',size=50) for i,year in enumerate(reversed(YEARS))]
    episodes.register(store,a,'ta',av); episodes.register(store,b,'tb',mkv)
    with store.connect() as db:
        db.execute('INSERT INTO episode_history VALUES (?,?,?,?,?,?,?,?,?)',('u','m','file:tb:5',12000,100000,0,'tb',5,1))
    works=episodes.catalog(store,[a,b],['m'],'u')['works']
    assert len(works)==6 and all(len(w['sources'])==2 for w in works)
    first=next(w for w in works if w['number']==1)
    assert first['kind']=='film' and first['year']==2001 and 'Гарри' in first['name']
    assert first['position']==12000
    assert {s['index'] for s in first['sources']}=={0,5}
    with store.connect() as db:
        assert db.execute("SELECT episode FROM episode_files WHERE torrent='tb' AND file=5").fetchone()[0]=='collection:year:2001'


def test_same_year_ambiguity_and_bonus_are_not_invented_films():
    release=releases()[0]
    files=[dict(index=i,name=f'pack/({year}) Film.mkv') for i,year in enumerate(YEARS)]
    bonus=dict(index=6,name='pack/Extras/2001 making of.mkv'); files.append(bonus)
    film_collections.annotate(release,files)
    assert bonus['supplemental'] and 'episode' not in bonus
    assert all(f['work_kind']=='film' for f in files[:-1])
    ambiguous=[dict(index=i,name=f'({year}) Film.mkv') for i,year in enumerate([2001,2001,2004,2005,2007,2009])]
    film_collections.annotate(release,ambiguous)
    assert all('episode' not in f for f in ambiguous)
