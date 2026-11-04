import json
from mcore import source_presentation as p
from mcore import episodes
from mcore.store import Store


def test_dvd_uses_whole_title_sectors_and_preserves_inventory():
    def title(n,size,vts=1):
        return dict(title=n,vts=vts,duration_ms=1000,cell=[dict(first_sector=0,last_sector=size-1)])
    data=dict(titles=[title(1,100),title(2,10000),title(3,8000,2),title(4,10000)])
    visible=p.presented(data,'dvd')['titles']
    assert [t['title'] for t in visible]==[2,3]
    assert len(data['titles'])==4 and visible[0]['size_bytes']==20480000
    assert data['titles'][3]['hidden_reason']=='duplicate-title'


def test_bluray_loop_cannot_outrank_feature_and_partial_is_hidden():
    def clip(name,seconds): return dict(clip=name,in_ticks=0,out_ticks=seconds*45000)
    feature=clip('00602',8100); credits=clip('00600',140)
    data=dict(titles=[dict(title=0,duration_ms=9000000,clips=[clip('00002',30)]*300),
        dict(title=602,duration_ms=8100000,clips=[feature]),
        dict(title=800,duration_ms=8240000,clips=[feature,credits]),
        dict(title=801,duration_ms=8240000,clips=[feature,credits])])
    assert [t['title'] for t in p.presented(data,'bluray')['titles']]==[800]
    assert len(data['titles'])==4


def test_existing_sources_backfill_is_idempotent_and_hides_bonus(tmp_path):
    store=Store(tmp_path)
    release=dict(id='bonus',movie='m',title='Film',release_title='Film [2015] дополнительные материалы',torrent_id='t')
    with store.connect() as db:
        db.execute('INSERT INTO releases(id,movie,data) VALUES (?,?,?)',('bonus','m',json.dumps(release)))
    episodes.register(store,release,'t',[dict(index=0,name='interview.mkv',size=100)])
    with store.connect() as db:
        row=db.execute('SELECT data FROM source_files').fetchone(); old=json.loads(row['data']); old.pop('supplemental',None)
        db.execute('UPDATE source_files SET data=?',(json.dumps(old),))
    assert p.rebuild(store)['source_files']==1
    assert all(n==0 for n in p.rebuild(store).values())
    assert episodes.catalog(store,[release],['m'],'u')['works']==[]
    with store.connect() as db:
        assert db.execute('SELECT count(*) FROM source_files').fetchone()[0]==1
    assert p.supplemental({},'DISC/THE_FORCE_AWAKENS_BONUS_DISC_HDCLUB')
