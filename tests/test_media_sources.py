import asyncio
import json
from pathlib import Path
import struct
import subprocess
from types import SimpleNamespace

import pytest

from mcore import media_sources as media
from mcore.remux import Remux
from mcore.store import Store
from test_dvd import Torrent, filesystem
from test_remux import generate


def author_bluray(directory, duration=8):
    directory.mkdir(parents=True,exist_ok=True)
    video=directory/'input.ts'; disc=directory/'disc'
    subprocess.run(['ffmpeg','-v','error','-nostdin','-f','lavfi','-i','testsrc2=size=1280x720:rate=25',
        '-f','lavfi','-i','sine=frequency=440:sample_rate=48000','-t',str(duration),'-c:v','libx264',
        '-preset','ultrafast','-pix_fmt','yuv420p','-g','25','-threads','1','-c:a','ac3','-f','mpegts',str(video)],check=True,timeout=60)
    meta=directory/'disc.meta'
    meta.write_text(f'MUXOPT --blu-ray --vbr --new-audio-pes --auto-chapters=1\nV_MPEG4/ISO/AVC, "{video}", track=256\nA_AC3, "{video}", track=257\n')
    subprocess.run([str(Path.home()/'.local/bin/tsMuxeR'),str(meta),str(disc)],check=True,timeout=60,capture_output=True)
    return disc


def test_bluray_native_playlist_seek_and_control_only_inspection(tmp_path,filesystem):
    disc=author_bluray(tmp_path/'author')
    # A second playlist repeats the clip. Native navigation must preserve both
    # play items; a list/deduplication of physical M2TS files is not a movie.
    original=(disc/'BDMV/PLAYLIST/00000.mpls').read_bytes()
    start,marks=struct.unpack_from('>II',original,8)
    length=struct.unpack_from('>H',original,start+10)[0]
    item=original[start+10:start+12+length]
    body=bytes(2)+struct.pack('>HH',2,0)+item+item
    header=bytearray(original[:start]); struct.pack_into('>I',header,12,start+4+len(body)); struct.pack_into('>I',header,16,0)
    (disc/'BDMV/PLAYLIST/00001.mpls').write_bytes(header+struct.pack('>I',len(body))+body+original[marks:])
    torrent=Torrent(disc); store=Store(tmp_path); worker=media.MediaSources(store,torrent,tmp_path)
    media.schedule(store,'r','t',torrent.inventory)
    with store.connect() as db:
        job=dict(db.execute('SELECT * FROM media_jobs').fetchone())
    async def run():
        await worker.inspect(job)
        assert torrent.reads and all(ext=='.MPLS' for ext,_,_ in torrent.reads)
        assert [t['title'] for t in media.snapshot(store,[dict(id='r',torrent_id='t')])[0]['titles']]==[1]
        with store.connect() as db:
            title=json.loads(db.execute('SELECT data FROM media_catalog').fetchone()['data'])['titles'][0]
        assert 7900<=title['duration_ms']<=8100
        assert title['clips'] and title['source'].startswith('bluray:')
        remux=Remux(torrent)
        session=await remux.bluray(worker.view(job),title['title'],4)
        output=tmp_path/'out.mkv'
        with output.open('wb') as dest:
            async for chunk in session.chunks(): dest.write(chunk)
        probe=json.loads(subprocess.check_output(['ffprobe','-v','error','-count_frames','-show_streams','-of','json',str(output)],timeout=15))
        video=next(s for s in probe['streams'] if s['codec_type']=='video')
        assert video['codec_name']=='h264' and 1<int(video['nb_read_frames'])<200
        assert any(s['codec_name']=='ac3' for s in probe['streams'])
        assert any(ext=='.M2TS' for ext,_,_ in torrent.reads)
        assert not remux.sessions and not list(worker.mappings.glob('*.json'))
        repeated=next(t for t in media.snapshot(store,[dict(id='r',torrent_id='t')])[0]['titles'] if t['title']==1)
        assert len(repeated['clips'])==2 and 15800<=repeated['duration_ms']<=16200
        session=await remux.bluray(worker.view(job),1,0)
        with output.open('wb') as dest:
            async for chunk in session.chunks(): dest.write(chunk)
        timeline=json.loads(subprocess.check_output(['ffprobe','-v','error','-show_packets','-select_streams','v:0',
            '-show_entries','packet=pts_time','-of','json',str(output)],timeout=15))
        assert len(timeline['packets'])==400
        assert float(timeline['packets'][-1]['pts_time'])>=15
        session=await remux.bluray(worker.view(job),1,10)
        with output.open('wb') as dest:
            async for chunk in session.chunks(): dest.write(chunk)
        frames=json.loads(subprocess.check_output(['ffprobe','-v','error','-count_frames','-select_streams','v:0',
            '-show_entries','stream=nb_read_frames','-of','json',str(output)],timeout=15))
        assert 1<int(frames['streams'][0]['nb_read_frames'])<200
    asyncio.run(run())


def test_standalone_probe_persisted_snapshot_and_user_history(tmp_path,monkeypatch):
    from mcore import api
    from fastapi import HTTPException
    directory=tmp_path/'files'; directory.mkdir(); generate(directory/'film.asf','asf')
    torrent=Torrent(directory); store=Store(tmp_path); worker=media.MediaSources(store,torrent,tmp_path)
    media.schedule(store,'r','t',torrent.inventory)
    with store.connect() as db:
        job=dict(db.execute('SELECT * FROM media_jobs').fetchone())
    asyncio.run(worker.inspect(job))
    release=dict(id='r',movie='m',torrent_id='t')
    snapshot=media.snapshot(store,[release])[0]
    assert snapshot['titles'][0]['duration_ms']>=1900
    assert snapshot['titles'][0]['streams'][0]['codec_name']=='wmv2'
    assert not snapshot['pending']
    monkeypatch.setattr(api.app.state,'store',store,raising=False)
    monkeypatch.setattr(api.app.state,'catalog',SimpleNamespace(release=lambda rid:release),raising=False)
    asyncio.run(api.media_position('r',job['disc'],1,api.DVDPosition(position=1000),uid='a'))
    assert media.snapshot(store,[release],'a')[0]['titles'][0]['position']==1000
    assert media.snapshot(store,[release],'b')[0]['titles'][0]['position']==0
    release['torrent_id']='changed'
    assert not media.snapshot(store,[release])
    with pytest.raises(HTTPException):
        asyncio.run(api.media_position('r',job['disc'],1,api.DVDPosition(position=1000),uid='a'))


def test_images_archives_and_disc_segments_are_not_standalone_candidates():
    files=[dict(index=i,name=n,size=1024) for i,n in enumerate([
        'movie.iso','movie.mdf','movie.nrg','movie.zip','movie.rar','BDMV/STREAM/00000.m2ts',
        'VIDEO_TS/VTS_01_1.VOB','VTS_01_1.VOB','movie.MTS','movie.ASF'])]
    assert {c['root'] for c in media.candidates(dict(files=files),'t')}=={'movie.MTS','movie.ASF'}


def test_mpls_rejects_truncated_bounds_and_preserves_item_order():
    def item(clip,start,end):
        payload=clip.encode()+b'M2TS'+bytes(3)+struct.pack('>II',start,end)+bytes(12)
        return struct.pack('>H',len(payload))+payload
    body=bytes(2)+struct.pack('>HH',2,0)+item('00009',45000,135000)+item('00002',90000,225000)
    raw=b'MPLS0200'+struct.pack('>III',20,0,0)+struct.pack('>I',len(body))+body
    result=media.parse_playlist(raw)
    assert result['duration_ms']==5000
    assert [c['clip'] for c in result['clips']]==['00009','00002']
    for bad in (raw[:15],raw[:-1],b'xxxx'+raw[4:]):
        with pytest.raises(ValueError): media.parse_playlist(bad)
