import asyncio
from contextlib import asynccontextmanager
import hashlib
import json
from pathlib import Path
import subprocess
from types import SimpleNamespace

import httpx
import anyio
import pytest

from mcore.remux import Remux, Busy, input_format, verified_source


class Files:
    def __init__(self, path):
        self.path = path
        self.active = {}
        self.last_used = {}
        self.activated = []
        self.reads = []

    def file(self, key, index):
        assert key == 'torrent' and index == 0
        info = SimpleNamespace(files=lambda: SimpleNamespace(file_path=lambda i: self.path.name))
        return None, info, self.path, self.path.stat().st_size, 0

    def activate(self, key):
        self.activated.append(key)

    @asynccontextmanager
    async def selective(self, key, controls=False):
        yield

    async def stream(self, key, index, start, end):
        self.reads.append((start,end))
        with self.path.open('rb') as source:
            source.seek(start)
            while start <= end:
                chunk = source.read(min(65536,end-start+1))
                assert chunk
                start += len(chunk)
                yield chunk
                await asyncio.sleep(0)


def generate(path, muxer, duration='2'):
    asf = muxer == 'asf'
    codecs={'flv':('flv','libmp3lame'),'mov':('mpeg4','aac'),'rm':('rv20','ac3'),
            'ogg':('libtheora','libvorbis'),'3gp':('mpeg4','aac'),'avi':('mpeg4','libmp3lame'),
            'mxf':('mpeg2video','pcm_s16le')}
    video,audio=codecs.get(muxer,('wmv2','wmav2') if asf else ('mpeg2video','mp2'))
    size='720x576' if muxer=='mxf' else '160x120'
    subprocess.run(['ffmpeg','-v','error','-nostdin','-f','lavfi','-i',f'testsrc2=size={size}:rate=25',
        '-f','lavfi','-i','sine=frequency=440:sample_rate=48000','-t',duration,
        '-c:v',video,'-threads','1','-c:a',audio,'-f',muxer,str(path)],check=True,timeout=20)


def video_hash(path):
    raw = subprocess.check_output(['ffmpeg','-v','error','-i',str(path),'-map','0:v:0',
        '-fps_mode','passthrough','-f','rawvideo','-pix_fmt','yuv420p','-threads','1','pipe:1'],timeout=20)
    return hashlib.sha256(raw).hexdigest()


@pytest.mark.parametrize('extension,muxer',[('vob','mpeg'),('mpg','mpeg'),('m2ts','mpegts'),('wmv','asf'),('asf','asf'),
    ('flv','flv'),('f4v','mov'),('ogv','ogg'),('3gp','3gp'),('divx','avi'),('mxf','mxf')])
def test_real_remux_preserves_video_and_audio(tmp_path,extension,muxer):
    source = tmp_path/('input.'+extension)
    generate(source,muxer)
    manager = Files(source)
    remux = Remux(manager)
    output = tmp_path/'output.mkv'
    async def run():
        session = await remux.open('torrent',0)
        with pytest.raises(Busy):
            await remux.open('torrent',0)
        with output.open('wb') as dest:
            async for chunk in session.chunks():
                dest.write(chunk)
        assert session.process.returncode == 0
        assert not remux.sessions and manager.active['torrent'] == 0
    asyncio.run(run())
    assert video_hash(source) == video_hash(output)
    def codecs(path):
        data=json.loads(subprocess.check_output(['ffprobe','-v','error','-show_entries','stream=codec_name,codec_type',
            '-of','json',str(path)],timeout=20))
        return sorted((s['codec_type'],s['codec_name']) for s in data['streams'])
    assert codecs(source) == codecs(output)
    assert manager.reads


def test_incompatible_realvideo_is_rejected_and_session_released(tmp_path):
    source=tmp_path/'input.rm'; generate(source,'rm')
    manager=Files(source); remux=Remux(manager)
    async def run():
        with pytest.raises(ValueError,match='rv20'):
            await remux.open('torrent',0)
        assert not remux.sessions and manager.active['torrent']==0
    asyncio.run(run())


def test_loopback_ranges_and_access(tmp_path):
    path=tmp_path/'input.mpg'; path.write_bytes(bytes(range(256))*100)
    manager=Files(path)
    async def run():
        async with verified_source(manager,'torrent',0) as url:
            async with httpx.AsyncClient(trust_env=False) as client:
                response=await client.get(url,headers={'Range':'bytes=100-199'})
                assert response.status_code==206 and response.content==path.read_bytes()[100:200]
                assert response.headers['content-range']=='bytes 100-199/25600'
                assert (await client.get(url,headers={'Range':'bytes=999999-'})).status_code==416
                assert (await client.get(url+'wrong')).status_code==403
                reads=len(manager.reads)
                assert (await client.head(url)).status_code==200
                assert len(manager.reads)==reads
        assert manager.active['torrent']==0
    asyncio.run(run())


def test_shutdown_and_disconnect_reap_processes(tmp_path):
    path=tmp_path/'input.mpg'; generate(path,'mpeg',duration='30')
    manager=Files(path); remux=Remux(manager)
    async def run():
        session=await remux.open('torrent',0)
        chunks=session.chunks()
        assert await anext(chunks)
        await chunks.aclose()
        assert session.process.returncode is not None
        assert not remux.sessions and manager.active['torrent']==0
        session=await remux.open('torrent',0)
        with anyio.CancelScope() as scope:
            scope.cancel()
            await remux.close()
        assert session.process.returncode is not None
        assert not remux.sessions and manager.active['torrent']==0
    asyncio.run(run())


def test_disc_inputs_require_navigation():
    for name in ['x/VIDEO_TS/VTS_01_1.VOB','VTS_01_1.VOB','x/BDMV/STREAM/00001.m2ts','x\\video_ts\\movie.vob']:
        with pytest.raises(ValueError,match='selection'):
            input_format(name)
    assert input_format('standalone.VOB')=='mpeg'
    assert input_format('standalone.MPEG')=='mpeg'
    with pytest.raises(ValueError):
        input_format('movie.iso')


def test_authenticated_http_endpoint_and_time_seek(tmp_path,monkeypatch):
    from mcore import api
    path=tmp_path/'input.mpg'; generate(path,'mpeg',duration='4')
    manager=Files(path); remux=Remux(manager)
    monkeypatch.setattr(api.app.state,'remux',remux,raising=False)
    monkeypatch.setattr(api.app.state,'store',SimpleNamespace(authenticate=lambda key:'user' if key=='test' else None),raising=False)
    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api.app),base_url='http://test') as client:
            url='/v1/torrents/torrent/files/0/remux.mkv'
            assert (await client.get(url)).status_code==401
            client.headers['Authorization']='Bearer test'
            assert (await client.get(url,headers={'Range':'bytes=0-'})).status_code==416
            response=await client.get(url,params={'position':2})
            assert response.status_code==200
            assert response.headers['content-type']=='video/x-matroska'
            output=tmp_path/'seek.mkv'; output.write_bytes(response.content)
            frames=json.loads(subprocess.check_output(['ffprobe','-v','error','-count_frames','-select_streams','v:0',
                '-show_entries','stream=nb_read_frames','-of','json',str(output)],timeout=20))
            assert 1 <= int(frames['streams'][0]['nb_read_frames']) < 100
            assert not remux.sessions and manager.active['torrent']==0
    asyncio.run(run())
