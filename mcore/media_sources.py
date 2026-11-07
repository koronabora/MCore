"""Persistent standalone probes and Blu-ray playlists; never infer a film from clip names."""
import asyncio
from contextlib import asynccontextmanager
import hashlib
import json
import math
from pathlib import Path, PurePosixPath
import re
import secrets
import struct
import time
import anyio

from .remux import input_format, verified_source
from . import source_presentation


def candidates(manifest, torrent):
    found=set()
    for file in manifest['files']:
        if file.get('pad') or file['size']<=0:
            continue
        name=file['name'].replace('\\','/')
        match=re.search(r'(?i)(?:^|/)BDMV/PLAYLIST/\d{5}\.mpls$',name)
        if match:
            found.add(('bluray',name[:match.start()].rstrip('/') or '.'))
        else:
            try:
                input_format(name)
            except ValueError:
                continue
            found.add(('remux',name))
    return [dict(kind=kind,root=root,disc=hashlib.sha256((kind+'\0'+torrent+'\0'+root).encode()).hexdigest()[:24])
            for kind,root in sorted(found)]


def schedule(store, release, torrent, manifest):
    with store.connect() as db:
        changed=False
        for source in candidates(manifest,torrent):
            changed |= db.execute('INSERT OR IGNORE INTO media_jobs(release,disc,torrent,root,kind) VALUES (?,?,?,?,?)',
                (release,source['disc'],torrent,source['root'],source['kind'])).rowcount>0
        if changed:
            db.execute('INSERT INTO source_versions VALUES (?,1) ON CONFLICT(release) DO UPDATE SET revision=revision+1',(release,))


def snapshot(store, releases, uid=None):
    result=[]
    with store.connect() as db:
        for release in releases:
            if source_presentation.supplemental(release):
                continue
            manifest=db.execute('SELECT data FROM torrent_manifests WHERE release=? AND torrent=?',
                (release['id'],release.get('torrent_id',''))).fetchone()
            files={f['name'].replace('\\','/'):f for f in json.loads(manifest['data']).get('files',[])} if manifest else {}
            for row in db.execute('''SELECT j.*,c.data FROM media_jobs j LEFT JOIN media_catalog c
                ON c.release=j.release AND c.disc=j.disc AND c.torrent=j.torrent
                WHERE j.release=? AND j.torrent=? ORDER BY j.root''',(release['id'],release.get('torrent_id',''))):
                if source_presentation.supplemental(release,row['root']):
                    continue
                data=json.loads(row['data']) if row['data'] else dict(titles=[])
                data=source_presentation.presented(data,row['kind'])
                if uid:
                    for title in data['titles']:
                        saved=db.execute('SELECT position,completed FROM media_history WHERE user=? AND source=?',(uid,title['source'])).fetchone()
                        title.update(position=saved['position'] if saved else 0,completed=bool(saved['completed']) if saved else False)
                source=dict(data,release=release['id'],disc=row['disc'],torrent=row['torrent'],
                    kind=row['kind'],name=row['root'],pending=not bool(row['completed']),error=row['error'])
                if row['kind']=='remux' and row['root'] in files:
                    source.update(index=files[row['root']]['index'],size=files[row['root']]['size'])
                result.append(source)
    return result


def parse_playlist(raw):
    """Read primary-angle play items and chapter marks. libbluray performs playback."""
    def number(offset,fmt='>I'):
        size=struct.calcsize(fmt)
        if offset<0 or offset+size>len(raw):
            raise ValueError('Truncated MPLS')
        return struct.unpack_from(fmt,raw,offset)[0]
    if len(raw)<20 or raw[:4]!=b'MPLS' or raw[4:8] not in (b'0100',b'0200',b'0300'):
        raise ValueError('Unsupported MPLS header')
    start=number(8); marks=number(12)
    end=start+4+number(start)
    if start<20 or end>len(raw) or end<start+10:
        raise ValueError('Invalid MPLS playlist bounds')
    count=number(start+6,'>H'); subpaths=number(start+8,'>H')
    if not 1<=count<=4096:
        raise ValueError('Invalid MPLS item count')
    offset=start+10; clips=[]; ticks=0
    for _ in range(count):
        size=number(offset,'>H'); pos=offset+2; offset=pos+size
        if size<32 or offset>end:
            raise ValueError('Invalid MPLS play item')
        clip=raw[pos:pos+5].decode('ascii',errors='replace')
        if not re.fullmatch(r'\d{5}',clip) or raw[pos+5:pos+9]!=b'M2TS':
            raise ValueError('Unsupported MPLS clip')
        incoming,outgoing=number(pos+12),number(pos+16)
        if outgoing<=incoming:
            raise ValueError('Invalid MPLS time range')
        clips.append(dict(clip=clip,in_ticks=incoming,out_ticks=outgoing,start_ticks=ticks,
            multi_angle=bool(number(pos+9,'>H') & 0x10)))
        ticks+=outgoing-incoming
    if ticks>604800*45000:
        raise ValueError('MPLS duration exceeds limit')
    chapters=[]
    if marks:
        mark_end=marks+4+number(marks); count=number(marks+4,'>H')
        if mark_end>len(raw) or marks+6+14*count>mark_end:
            raise ValueError('Invalid MPLS marks')
        for i in range(count):
            pos=marks+6+14*i
            item=number(pos+2,'>H'); timestamp=number(pos+4)
            if raw[pos+1]==1 and item<len(clips):
                clip=clips[item]
                if clip['in_ticks']<=timestamp<clip['out_ticks']:
                    chapters.append(round((clip['start_ticks']+timestamp-clip['in_ticks'])/45))
    return dict(duration_ms=round(ticks/45),clips=clips,chapters_ms=sorted(set(chapters)),subpaths=subpaths)


def disc_files(manifest, root):
    files={}
    prefix=root.rstrip('/')+'/' if root!='.' else ''
    for file in manifest['files']:
        name=file['name'].replace('\\','/')
        if file.get('pad') or not name.startswith(prefix):
            continue
        relative=name[len(prefix):]
        match=re.fullmatch(r'(?i)BDMV/(?:(PLAYLIST)/(\d{5})\.mpls|(CLIPINF)/(\d{5})\.clpi|(STREAM)/(\d{5})\.m2ts|(index\.bdmv|MovieObject\.bdmv))',relative)
        if not match:
            continue
        if match[7]:
            canonical='BDMV/'+('index.bdmv' if match[7].lower()=='index.bdmv' else 'MovieObject.bdmv')
        else:
            folder=next(match[n].upper() for n in (1,3,5) if match[n])
            clip=next(match[n] for n in (2,4,6) if match[n])
            canonical=f'BDMV/{folder}/{clip}.'+dict(PLAYLIST='mpls',CLIPINF='clpi',STREAM='m2ts')[folder]
        if canonical in files:
            raise ValueError('Ambiguous Blu-ray file names')
        files[canonical]=dict(index=file['index'],size=file['size'])
    return files


class MediaSources:
    def __init__(self, store, torrents, directory):
        self.store,self.torrents=store,torrents
        self.mappings=Path(directory)/'dvd-views'
        self.mount=Path(directory)/'dvd-fs'
        self.requested=set()

    def seed(self):
        with self.store.connect() as db:
            rows=db.execute('''SELECT release,torrent,data FROM torrent_manifests
                WHERE json_extract(data,'$.summary.needs_conversion')=1
                OR json_extract(data,'$.summary.extensions.".asf"') IS NOT NULL''').fetchall()
        for row in rows:
            schedule(self.store,row['release'],row['torrent'],json.loads(row['data']))

    async def restore(self, job):
        key=await self.torrents.restore_cached(job['torrent'],metadata_only=True)
        if not key:
            raise ValueError('Cached torrent metadata unavailable')
        return key

    def file_index(self, key, job):
        matches=[f['index'] for f in self.torrents.manifest(key)['files']
            if not f.get('pad') and f['name'].replace('\\','/')==job['root']]
        if len(matches)!=1:
            raise ValueError('Standalone file unavailable or ambiguous')
        return matches[0]

    async def inspect(self, job):
        key=await self.restore(job)
        async with self.torrents.selective(key,controls=True):
            if job['kind']=='remux':
                index=self.file_index(key,job)
                async with verified_source(self.torrents,key,index,max_bytes=32*1024*1024) as url:
                    process=await asyncio.create_subprocess_exec('ffprobe','-v','error','-protocol_whitelist','http,tcp',
                        '-probesize','8388608','-analyzeduration','10000000','-f',input_format(job['root']),
                        '-show_format','-show_streams','-of','json',url,
                        stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.DEVNULL)
                    try:
                        raw,_=await asyncio.wait_for(process.communicate(),100)
                        if process.returncode or len(raw)>4*1024*1024:
                            raise ValueError('Media probe unavailable')
                        probe=json.loads(raw)
                    finally:
                        with anyio.CancelScope(shield=True):
                            if process.returncode is None:
                                process.kill(); await process.wait()
                if not any(s.get('codec_type')=='video' for s in probe.get('streams',[])):
                    raise ValueError('No video stream')
                if any(s.get('codec_name') in ('rv10','rv20') for s in probe['streams']):
                    raise ValueError('RealVideo 1/2 cannot be copied to Matroska by this FFmpeg')
                durations=[]
                for entry in [probe.get('format',{}),*probe.get('streams',[])]:
                    try:
                        value=float(entry.get('duration',0))
                        if math.isfinite(value) and 0<value<=604800:
                            durations.append(value)
                    except (TypeError,ValueError):
                        pass
                # Do not persist transient loopback URLs from ffprobe's format.filename.
                title=dict(title=1,source=f"remux:{job['disc']}:1",duration_ms=round(max(durations,default=0)*1000),
                    streams=probe['streams'],file=index,recommended=True)
                data=dict(titles=[title],playlist_errors=[])
            else:
                files=disc_files(self.torrents.manifest(key),job['root'])
                titles=[]; errors=[]; budget=32*1024*1024
                for name,file in sorted(files.items()):
                    if not name.endswith('.mpls'):
                        continue
                    try:
                        if file['size']>1024*1024 or file['size']>budget or file['size']<=0:
                            raise ValueError('MPLS inspection budget exceeded')
                        budget-=file['size']
                        raw=b''.join([chunk async for chunk in self.torrents.stream(key,file['index'],0,file['size']-1)])
                        item=parse_playlist(raw)
                        for clip in item['clips']:
                            for folder,ext in (('STREAM','m2ts'),('CLIPINF','clpi')):
                                if f"BDMV/{folder}/{clip['clip']}.{ext}" not in files:
                                    raise ValueError('Playlist references a missing clip or CLPI')
                        number=int(PurePosixPath(name).stem)
                        titles.append(dict(item,title=number,source=f"bluray:{job['disc']}:{number}"))
                    except (ValueError,OSError,TimeoutError) as error:
                        errors.append(dict(playlist=name,error=str(error) or type(error).__name__))
                if not titles:
                    raise ValueError(errors[0]['error'] if errors else 'No Blu-ray playlists')
                longest=max(t['duration_ms'] for t in titles)
                for title in titles:
                    title['recommended']=title['duration_ms']==longest
                data=dict(titles=titles,playlist_errors=errors)
        with self.store.connect() as db:
            old=db.execute('SELECT data FROM media_catalog WHERE release=? AND disc=?',(job['release'],job['disc'])).fetchone()
            if old and data['playlist_errors']:
                known={t['source']:t for t in json.loads(old['data'])['titles']}
                known.update({t['source']:t for t in data['titles']}); data['titles']=list(known.values())
            source_presentation.classify(data,job['kind'])
            db.execute('INSERT OR REPLACE INTO media_catalog VALUES (?,?,?,?,?)',
                (job['release'],job['disc'],key,json.dumps(data),time.time()))
            partial=bool(data['playlist_errors'])
            db.execute('UPDATE media_jobs SET completed=?,due=?,attempts=0,error=? WHERE release=? AND disc=?',
                (0 if partial else time.time(),time.time()+3600,'Some playlists unavailable' if partial else '',job['release'],job['disc']))
            db.execute('INSERT INTO source_versions VALUES (?,1) ON CONFLICT(release) DO UPDATE SET revision=revision+1',(job['release'],))

    @asynccontextmanager
    async def view(self, job):
        if not self.mount.is_mount():
            raise ValueError('Disc file-view service unavailable')
        key=await self.restore(job)
        async with self.torrents.selective(key):
            files=disc_files(self.torrents.manifest(key),job['root'])
            async with verified_source(self.torrents,key,None,files={f['index'] for f in files.values()}) as url:
                token=secrets.token_hex(16); mapping=self.mappings/(token+'.json')
                temporary=mapping.with_suffix('.tmp')
                temporary.write_text(json.dumps(dict(url=url,files=files,tree=True)))
                temporary.chmod(0o600); temporary.replace(mapping)
                try:
                    yield self.mount/token
                finally:
                    mapping.unlink(missing_ok=True)

    async def run(self):
        await asyncio.to_thread(self.seed)
        while True:
            with self.store.connect() as db:
                rows=db.execute('''SELECT j.* FROM media_jobs j JOIN releases r ON r.id=j.release
                    WHERE j.completed=0 AND j.due<=? AND json_extract(r.data,'$.torrent_id')=j.torrent
                    ORDER BY j.due LIMIT 128''',(time.time(),)).fetchall()
                for rid in self.requested:
                    rows.extend(db.execute('''SELECT j.* FROM media_jobs j JOIN releases r ON r.id=j.release
                        WHERE j.release=? AND j.completed=0 AND j.due<=? AND json_extract(r.data,'$.torrent_id')=j.torrent''',
                        (rid,time.time())).fetchall())
            if not rows:
                await asyncio.sleep(2); continue
            job=dict(min(rows,key=lambda r:(r['release'] not in self.requested,r['due'])))
            try:
                await asyncio.wait_for(self.inspect(job),120)
            except (ValueError,OSError,TimeoutError,KeyError) as error:
                with self.store.connect() as db:
                    db.execute('UPDATE media_jobs SET attempts=attempts+1,due=?,error=? WHERE release=? AND disc=?',
                        (time.time()+min(86400,300*2**min(job['attempts'],8)),(str(error) or type(error).__name__)[:180],job['release'],job['disc']))
                    db.execute('INSERT INTO source_versions VALUES (?,1) ON CONFLICT(release) DO UPDATE SET revision=revision+1',(job['release'],))
            await asyncio.sleep(1)
