import asyncio
from contextlib import asynccontextmanager
import json
import os
from pathlib import Path
import subprocess
import time
from types import SimpleNamespace

import pytest

from mcore import dvd
from mcore.remux import Remux
from mcore.store import Store


@pytest.fixture
def authored(tmp_path):
    video=tmp_path/'video.mpg'; directory=tmp_path/'authored'
    subprocess.run(['ffmpeg','-v','error','-nostdin','-f','lavfi','-i','testsrc2=size=720x576:rate=25',
        '-f','lavfi','-i','sine=frequency=440:sample_rate=48000','-t','8','-target','pal-dvd','-threads','1',str(video)],
        check=True,timeout=30,stdout=subprocess.DEVNULL,stderr=subprocess.PIPE)
    subprocess.run(['dvdauthor','-o',str(directory),'-t',str(video)],check=True,timeout=20,stdout=subprocess.DEVNULL,stderr=subprocess.PIPE)
    subprocess.run(['dvdauthor','-o',str(directory),'-T'],env=dict(os.environ,VIDEO_FORMAT='PAL'),check=True,timeout=20,stdout=subprocess.DEVNULL,stderr=subprocess.PIPE)
    return directory


class Torrent:
    def __init__(self, root):
        self.paths=sorted(root.rglob('*.*'))
        self.inventory={'files':[dict(index=i,name=p.relative_to(root).as_posix(),size=p.stat().st_size)
                                 for i,p in enumerate(self.paths)]}
        self.active={}; self.last_used={}; self.reads=[]

    async def restore_cached(self,key,metadata_only=False):
        assert metadata_only
        return key

    @asynccontextmanager
    async def selective(self,key,controls=False):
        yield

    def manifest(self,key):
        return self.inventory

    def file(self,key,index):
        return None,None,self.paths[index],self.paths[index].stat().st_size,0

    async def stream(self,key,index,start,end):
        self.reads.append((self.paths[index].suffix.upper(),start,end))
        with self.paths[index].open('rb') as source:
            source.seek(start)
            while start<=end:
                chunk=source.read(min(65536,end-start+1))
                assert chunk
                start+=len(chunk)
                yield chunk
                await asyncio.sleep(0)


@pytest.fixture
def filesystem(tmp_path):
    mappings=tmp_path/'dvd-views'; mappings.mkdir()
    mount=tmp_path/'dvd-fs'; mount.mkdir()
    process=subprocess.Popen(['/usr/bin/python3',str(Path(dvd.__file__).with_name('dvd_fs.py')),str(mappings),str(mount)],
        stdout=subprocess.DEVNULL,stderr=subprocess.PIPE)
    try:
        until=time.monotonic()+10
        while not mount.is_mount() and process.poll() is None and time.monotonic()<until:
            time.sleep(.05)
        assert mount.is_mount(),process.stderr.read().decode() if process.poll() is not None else 'FUSE mount timeout'
        yield mount
    finally:
        subprocess.run(['fusermount3','-uz',str(mount)],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        if process.poll() is None:
            process.terminate()
        process.wait(timeout=10)
        process.stderr.close()
        assert not mount.is_mount()


def test_native_dvd_metadata_and_seekable_remux_without_full_download(tmp_path,authored,filesystem):
    store=Store(tmp_path); torrent=Torrent(authored)
    worker=dvd.DVDs(store,torrent,tmp_path)
    dvd.schedule(store,'r','t',torrent.inventory)
    with store.connect() as db:
        job=dict(db.execute('SELECT * FROM dvd_jobs').fetchone())
    remux=Remux(torrent)
    async def run():
        await worker.inspect(job)
        assert torrent.reads and all(ext in ('.IFO','.BUP') for ext,_,_ in torrent.reads)
        before=len(torrent.reads)
        session=await remux.dvd(worker.view(job),1,4)
        output=tmp_path/'result.mkv'
        with output.open('wb') as out:
            async for chunk in session.chunks(): out.write(chunk)
        assert any(ext=='.VOB' for ext,_,_ in torrent.reads[before:])
        data=json.loads(subprocess.check_output(['ffprobe','-v','error','-count_frames','-select_streams','v:0',
            '-show_entries','stream=nb_read_frames,codec_name','-of','json',str(output)],timeout=10))
        assert data['streams'][0]['codec_name']=='mpeg2video'
        assert 1<=int(data['streams'][0]['nb_read_frames'])<200
        assert not remux.sessions and torrent.active['t']==0
        assert not list(worker.mappings.glob('*.json'))
    asyncio.run(run())
    result=dvd.snapshot(store,[dict(id='r',torrent_id='t')])[0]
    assert result['titles'][0]['duration_ms']==8000
    assert result['titles'][0]['source']==f"dvd:{job['disc']}:1"
    assert not dvd.snapshot(store,[dict(id='r',torrent_id='changed')])


def test_disc_identity_is_stable_and_backup_can_supply_missing_ifo():
    manifest={'files':[dict(index=2,name='collection/film/VIDEO_TS/VIDEO_TS.BUP',size=12)]}
    first=dvd.discs(manifest,'a')
    assert first==dvd.discs(dict(manifest,name='renamed collection'),'a')
    assert first!=dvd.discs(manifest,'b')


def test_title_history_isolated_and_stale_disc_rejected(tmp_path,monkeypatch):
    from mcore import api
    from fastapi import HTTPException
    store=Store(tmp_path)
    release=dict(id='r',movie='m',torrent_id='t')
    monkeypatch.setattr(api.app.state,'store',store,raising=False)
    monkeypatch.setattr(api.app.state,'catalog',SimpleNamespace(release=lambda rid:release),raising=False)
    with store.connect() as db:
        db.execute("INSERT INTO dvd_jobs(release,disc,torrent,root) VALUES ('r','disc','t','root')")
        db.execute('INSERT INTO dvd_catalog VALUES (?,?,?,?,?)',('r','disc','t',json.dumps(dict(titles=[dict(title=1,source='dvd:disc:1',duration_ms=100000)])),1))
        db.execute("INSERT INTO history(user,movie,position,updated,torrent,file) VALUES ('a','m',99,1,'physical',7)")
    asyncio.run(api.dvd_position('r','disc',1,api.DVDPosition(position=25000),uid='a'))
    assert dvd.snapshot(store,[release],'a')[0]['titles'][0]['position']==25000
    assert dvd.snapshot(store,[release],'b')[0]['titles'][0]['position']==0
    with store.connect() as db:
        assert tuple(db.execute("SELECT position,torrent,file FROM history WHERE user='a'").fetchone())==(99,'physical',7)
    release['torrent_id']='changed'
    with pytest.raises(HTTPException):
        asyncio.run(api.dvd_position('r','disc',1,api.DVDPosition(position=1),uid='a'))
