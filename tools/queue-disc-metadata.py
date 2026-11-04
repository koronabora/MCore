"""Prioritize complete metadata for disc candidates without resetting retry penalties."""
import json
import hashlib
import re
import time
from types import SimpleNamespace
from mcore.config import load
from mcore.store import Store
from mcore.sync import Synchronizer

store=Store(load()['state_dir'])
sync=Synchronizer(SimpleNamespace(store=store))
now=time.time()
pattern=re.compile(r'(?i)(?<![a-z0-9])(?:DVD[ -]?(?:5|9|VIDEO|DISK|DISC)|BR[ -]?DISK|BD[ -]?(?:DISK|DISC)|BDMV|BLU[ -]?RAY[ -]?(?:DISC|DISK)|ISO|MDF|NRG)(?![a-z0-9])')
with store.connect() as db:
    confirmed={r[0] for r in db.execute("SELECT release FROM torrent_manifests WHERE json_extract(data,'$.summary.needs_conversion')=1")}
    rows=db.execute('SELECT data FROM releases').fetchall()
count=0
for row in rows:
    item=json.loads(row['data'])
    if item.get('provider') not in ('rutracker','kinozal'):
        continue
    if item['id'] not in confirmed and not pattern.search(item.get('release_title','')):
        continue
    with store.connect() as db:
        db.execute('INSERT OR IGNORE INTO source_index_jobs(release,due) VALUES (?,0)',(item['id'],))
        db.execute('UPDATE source_index_jobs SET due=0 WHERE release=? AND completed=0 AND (attempts=0 OR due<=?)',(item['id'],now))
        for kind in ('detail','screenshots'):
            if kind=='detail' and item.get('description') and item.get('metadata_at',0)>now-86400:
                continue
            if kind=='screenshots' and item.get('screenshots'):
                continue
            payload={'release':item['id']}
            sync.enqueue(db,kind,item['provider'],payload,0)
            key=hashlib.sha256((kind+item['provider']+json.dumps(payload,sort_keys=True)).encode()).hexdigest()
            db.execute('UPDATE sync_jobs SET due=0 WHERE id=? AND (attempts=0 OR due<=?)',
                (key,now))
    count+=1
print('Disc candidates prioritized:',count,flush=True)
