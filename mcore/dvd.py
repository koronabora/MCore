"""Persistent DVD titles and native DVD navigation over selective torrent reads."""
import asyncio
from contextlib import asynccontextmanager
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import secrets
import time
import anyio

from .remux import verified_source
from . import source_presentation


def discs(manifest, torrent):
    roots = set()
    for file in manifest['files']:
        path = PurePosixPath(file['name'].replace('\\','/'))
        if path.name.upper() in ('VIDEO_TS.IFO','VIDEO_TS.BUP') and not file.get('pad'):
            roots.add(str(path.parent))
    return [dict(disc=hashlib.sha256((torrent+'\0'+root).encode()).hexdigest()[:24], root=root)
            for root in sorted(roots)]


def schedule(store, release, torrent, manifest):
    with store.connect() as db:
        changed=False
        for disc in discs(manifest,torrent):
            changed|=db.execute('INSERT OR IGNORE INTO dvd_jobs(release,disc,torrent,root) VALUES (?,?,?,?)',
                       (release,disc['disc'],torrent,disc['root'])).rowcount>0
        if changed:
            db.execute('INSERT INTO source_versions VALUES (?,1) ON CONFLICT(release) DO UPDATE SET revision=revision+1',(release,))


def snapshot(store, releases, uid=None):
    result=[]
    with store.connect() as db:
        for release in releases:
            if source_presentation.supplemental(release):
                continue
            rows=db.execute('''SELECT j.*,c.data FROM dvd_jobs j LEFT JOIN dvd_catalog c
                ON c.release=j.release AND c.disc=j.disc WHERE j.release=? AND j.torrent=?''',
                (release['id'],release.get('torrent_id',''))).fetchall()
            for row in rows:
                if source_presentation.supplemental(release,row['root']):
                    continue
                data=json.loads(row['data']) if row['data'] else dict(titles=[])
                data=source_presentation.presented(data,'dvd')
                if uid:
                    for title in data['titles']:
                        saved=db.execute('SELECT position,completed FROM dvd_history WHERE user=? AND source=?',(uid,title['source'])).fetchone()
                        title.update(position=saved['position'] if saved else 0,completed=bool(saved['completed']) if saved else False)
                result.append(dict(data,release=release['id'],disc=row['disc'],torrent=row['torrent'],
                    name=row['root'],pending=not bool(row['completed']),error=row['error']))
    return result


def parse_titles(raw, disc):
    data=json.loads(raw)
    titles=[]
    for track in data.get('track',[]):
        number=int(track['ix']); duration=round(float(track['length'])*1000)
        if not 1<=number<=99 or not 0<duration<=604800000:
            continue
        titles.append(dict(track,source=f'dvd:{disc}:{number}',title=number,duration_ms=duration,
            recommended=number==data.get('longest_track')))
    if not titles:
        raise ValueError('DVD titles unavailable')
    return source_presentation.classify(dict(titles=titles),'dvd')


class DVDs:
    def __init__(self, store, torrents, directory):
        self.store,self.torrents=store,torrents
        self.mappings=Path(directory)/'dvd-views'; self.mappings.mkdir(exist_ok=True)
        for stale in self.mappings.glob('*.json'):
            stale.unlink()
        self.mount=Path(directory)/'dvd-fs'
        self.requested=set()

    def seed(self):
        with self.store.connect() as db:
            rows=db.execute("SELECT release,torrent,data FROM torrent_manifests WHERE json_extract(data,'$.summary.kinds') LIKE '%dvd%'").fetchall()
        for row in rows:
            schedule(self.store,row['release'],row['torrent'],json.loads(row['data']))

    @asynccontextmanager
    async def view(self, job, controls=False):
        if not self.mount.is_mount():
            raise ValueError('DVD file-view service unavailable')
        key=job['torrent']
        key=await self.torrents.restore_cached(key,metadata_only=True)
        if not key:
            raise ValueError('Cached torrent metadata unavailable')
        async with self.torrents.selective(key,controls=controls):
            manifest=self.torrents.manifest(key)
            files={}
            for file in manifest['files']:
                path=PurePosixPath(file['name'].replace('\\','/'))
                if str(path.parent)!=job['root'] or file.get('pad'):
                    continue
                name=path.name.upper()
                if not re.fullmatch(r'(?:VIDEO_TS|VTS_\d\d_\d)\.(?:IFO|BUP|VOB)',name):
                    continue
                if name in files:
                    raise ValueError('Ambiguous DVD file names')
                files[name]=dict(index=file['index'],size=file['size'])
            # Recover absent IFOs from their exact BUP counterparts.
            for name,file in list(files.items()):
                if name.endswith('.BUP'):
                    files.setdefault(name[:-4]+'.IFO',file)
            selected={f['index'] for name,f in files.items() if not controls or name.endswith(('.IFO','.BUP'))}
            async with verified_source(self.torrents,key,None,files=selected,max_bytes=32*1024*1024 if controls else None) as url:
                token=secrets.token_hex(16)
                mapping=self.mappings/(token+'.json')
                temp=mapping.with_suffix('.tmp')
                temp.write_text(json.dumps(dict(url=url,files=files)))
                temp.chmod(0o600); temp.replace(mapping)
                try:
                    yield self.mount/token
                finally:
                    mapping.unlink(missing_ok=True)

    async def inspect(self, job):
        async with self.view(job,controls=True) as path:
            process=await asyncio.create_subprocess_exec('lsdvd','-Oj','-x',str(path),
                stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.DEVNULL)
            try:
                raw,_=await asyncio.wait_for(process.communicate(),120)
                if process.returncode or len(raw)>4*1024*1024:
                    raise ValueError('DVD navigation metadata unavailable')
                data=parse_titles(raw,job['disc'])
            finally:
                with anyio.CancelScope(shield=True):
                    if process.returncode is None:
                        process.kill(); await process.wait()
        with self.store.connect() as db:
            db.execute('INSERT OR REPLACE INTO dvd_catalog VALUES (?,?,?,?,?)',
                (job['release'],job['disc'],job['torrent'],json.dumps(data),time.time()))
            db.execute("UPDATE dvd_jobs SET completed=?,error='',attempts=0 WHERE release=? AND disc=?",
                (time.time(),job['release'],job['disc']))
            db.execute('INSERT INTO source_versions VALUES (?,1) ON CONFLICT(release) DO UPDATE SET revision=revision+1',(job['release'],))

    async def run(self):
        await asyncio.to_thread(self.seed)
        while True:
            with self.store.connect() as db:
                rows=db.execute('''SELECT j.* FROM dvd_jobs j JOIN releases r ON r.id=j.release
                    WHERE j.completed=0 AND j.due<=? AND json_extract(r.data,'$.torrent_id')=j.torrent
                    ORDER BY j.due LIMIT 128''',(time.time(),)).fetchall()
                for rid in self.requested:
                    rows.extend(db.execute('''SELECT j.* FROM dvd_jobs j JOIN releases r ON r.id=j.release
                        WHERE j.release=? AND j.completed=0 AND j.due<=? AND json_extract(r.data,'$.torrent_id')=j.torrent''',
                        (rid,time.time())).fetchall())
            if not rows:
                await asyncio.sleep(2); continue
            job=dict(min(rows,key=lambda r:(r['release'] not in self.requested,r['due'])))
            try:
                await self.inspect(job)
            except (ValueError,OSError,TimeoutError,KeyError) as error:
                with self.store.connect() as db:
                    db.execute('UPDATE dvd_jobs SET attempts=attempts+1,due=?,error=? WHERE release=? AND disc=?',
                        (time.time()+min(86400,300*2**min(job['attempts'],8)),(str(error) or type(error).__name__)[:180],job['release'],job['disc']))
                    db.execute('INSERT INTO source_versions VALUES (?,1) ON CONFLICT(release) DO UPDATE SET revision=revision+1',(job['release'],))
            await asyncio.sleep(1)
