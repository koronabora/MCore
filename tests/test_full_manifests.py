import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

from mcore import api, manifests
from mcore.source_index import SourceIndex
from mcore.store import Store


def dvd():
    return dict(name='collection',bytes=101,private=False,piece_length=16384,files=[
        dict(index=0,name='Film 1/VIDEO_TS/VIDEO_TS.IFO',size=1,pad=False),
        dict(index=1,name='Film 1/VIDEO_TS/VTS_01_1.VOB',size=100,pad=False)])


def test_dvd_metadata_completes_without_playable_files(tmp_path):
    store=Store(tmp_path)
    release=dict(id='r',movie='m',torrent_id='t')
    with store.connect() as db:
        db.execute("INSERT INTO source_index_jobs(release,due,attempts,error) VALUES ('r',0,5,'metadata timeout')")
    released=[]
    manager=SimpleNamespace(files=lambda key:[],manifest=lambda key:dvd(),release_metadata=released.append)
    worker=SourceIndex(store,SimpleNamespace(release=lambda rid:release),manager,AsyncMock(return_value='t'))
    asyncio.run(worker.index(dict(release='r',attempts=5)))
    with store.connect() as db:
        row=db.execute('SELECT * FROM source_index_jobs').fetchone()
        assert row['completed']>0 and row['attempts']==0 and row['error']==''
        data=json.loads(db.execute('SELECT data FROM torrent_manifests').fetchone()[0])
        assert data['files']==dvd()['files']
        assert data['summary']['status']=='needs_conversion'
        assert data['summary']['disc_groups']==[dict(kind='dvd',root='Film 1',files=2,bytes=101)]
        assert db.execute('SELECT count(*) FROM source_files').fetchone()[0]==0
    assert released==['t']


def test_missing_metadata_preserves_inventory_and_identical_refresh_is_stable(tmp_path):
    store=Store(tmp_path)
    manifests.save(store,'r','t',dvd())
    with store.connect() as db:
        revision=db.execute('SELECT revision FROM source_versions').fetchone()[0]
    manifests.save(store,'r','t',None)
    manifests.save(store,'r','t',dvd())
    with store.connect() as db:
        assert db.execute('SELECT revision FROM source_versions').fetchone()[0]==revision
        assert json.loads(db.execute('SELECT data FROM torrent_manifests').fetchone()[0])['files']==dvd()['files']


def test_mixed_and_nonvideo_inventories():
    data=dvd()
    data['files'] += [dict(index=2,name='movie.mkv',size=9),dict(index=3,name='padding.mp4',size=999,pad=True)]
    summary=manifests.describe(data)
    assert summary['status']=='playable' and summary['playable_files']==1
    assert summary['needs_conversion'] and summary['bytes']==110
    assert manifests.describe({'files':[dict(name='README.txt',size=1)]})['status']=='no_video'
    assert manifests.describe({'files':[dict(name='film.iso',size=1)]})['status']=='needs_conversion'
    assert manifests.describe({'files':[dict(name='BDMV/STREAM/00001.m2ts',size=1)]})['kinds']==['bluray']


def test_stored_manifest_api_paginates_without_tracker_and_rejects_stale_identity(tmp_path,monkeypatch):
    store=Store(tmp_path)
    manifests.save(store,'r','t',dvd())
    release=dict(id='r',torrent_id='t')
    monkeypatch.setattr(api.app.state,'store',store,raising=False)
    monkeypatch.setattr(api.app.state,'catalog',SimpleNamespace(release=lambda rid:release),raising=False)
    data=asyncio.run(api.release_manifest('r',offset=1,limit=1,uid='u'))
    assert data['metadata_ready'] and data['total_files']==2
    assert data['files']==dvd()['files'][1:]
    release['torrent_id']='different'
    assert not asyncio.run(api.release_manifest('r',offset=0,limit=1,uid='u'))['metadata_ready']
