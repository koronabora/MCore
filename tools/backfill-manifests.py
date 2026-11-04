"""Recover complete inventories from validated cached torrents, without HTTP/payload downloads."""
from collections import Counter, defaultdict
import json
from pathlib import Path
import time

import libtorrent as lt
from mcore import manifests, episodes
from mcore.config import load
from mcore.store import Store
from mcore.torrent_identity import validate

config=load()
store=Store(config['state_dir'])
with store.connect() as db:
    rows=db.execute("SELECT id,json_extract(data,'$.torrent_id') torrent FROM releases WHERE json_extract(data,'$.torrent_id') IS NOT NULL").fetchall()
by_torrent=defaultdict(list)
for row in rows:
    if row['torrent']: by_torrent[row['torrent']].append(row['id'])
counts=Counter()
for key,ids in by_torrent.items():
    path=Path(config['state_dir'])/'resume'/(key+'.torrent')
    if not path.is_file():
        counts['cache_missing']+=len(ids)
        continue
    try:
        info=lt.torrent_info(path.read_bytes())
        validate(key,info.info_hashes())
        manifest=manifests.inventory(info)
    except (ValueError,RuntimeError,OSError):
        counts['invalid']+=len(ids)
        continue
    for rid in ids:
        with store.connect() as db:
            row=db.execute('SELECT data FROM releases WHERE id=?',(rid,)).fetchone()
            release=json.loads(row['data']) if row else None
            existing=db.execute('SELECT 1 FROM source_files WHERE release=? LIMIT 1',(rid,)).fetchone()
        if not release or release.get('torrent_id')!=key:
            continue
        manifests.save(store,rid,key,manifest)
        playable=[f for f in manifest['files'] if not f.get('pad') and Path(f['name']).suffix.lower() in manifests.PLAYABLE]
        if playable and not existing:
            episodes.register(store,release,key,playable)
        with store.connect() as db:
            db.execute('UPDATE source_index_jobs SET completed=?,attempts=0,error=? WHERE release=?',(time.time(),'',rid))
        counts['persisted']+=1
    if counts['persisted'] and counts['persisted']%500==0:
        print('PROGRESS',dict(counts),flush=True)
with store.connect() as db:
    counts['known_releases']=db.execute('SELECT count(*) FROM releases').fetchone()[0]
    report=[dict(row) for row in db.execute("SELECT json_extract(data,'$.summary.status') status,count(*) releases,sum(json_extract(data,'$.summary.file_count')) files,sum(json_extract(data,'$.summary.bytes')) bytes FROM torrent_manifests GROUP BY status")]
    kinds=[dict(row) for row in db.execute("SELECT j.value kind,count(*) releases FROM torrent_manifests m,json_each(m.data,'$.summary.kinds') j GROUP BY j.value")]
    potter=db.execute("SELECT data FROM torrent_manifests WHERE release='rutracker:877729'").fetchone()
print(json.dumps(dict(counts=dict(counts),statuses=report,kinds=kinds,potter=json.loads(potter['data'])['summary'] if potter else None),ensure_ascii=False,indent=2),flush=True)
