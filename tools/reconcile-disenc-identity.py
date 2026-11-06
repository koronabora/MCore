"""Reconcile the reported series through normal Catalog.put; retain old card aliases."""
import asyncio
from collections import Counter
import json
from pathlib import Path
import sqlite3
import sys
import time
sys.path.insert(0,'/opt/mcore/app')
from mcore.catalog import Catalog
from mcore.config import load
from mcore.identity import compatible
from mcore.images import ImageCache
from mcore.store import Store

async def main():
    config=load()
    c=Catalog.__new__(Catalog)
    c.config=config
    c.store=Store(config['state_dir'])
    c.images=ImageCache(c.store)
    try:
        backup=Path('/var/backups/mcore')/('duplicate-series-'+str(int(time.time())))
        backup.mkdir(mode=0o700)
        with sqlite3.connect(c.store.path) as source, sqlite3.connect(backup/'mcore.db') as target:
            source.backup(target,pages=1024,sleep=.05)
        with c.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            rows=[json.loads(r['data']) for r in db.execute("SELECT data FROM releases WHERE json_extract(data,'$.title')=? AND json_extract(data,'$.series')=1",('Разочарование',))]
            assert rows and all('disenchantment' in r['release_title'].lower() or r['year']=='2018' for r in rows)
            assert all(compatible(a,b) for i,a in enumerate(rows) for b in rows[i+1:])
            old=Counter(r['movie'] for r in rows)
            canonical=old.most_common(1)[0][0]
            anchor=next(r for r in rows if r['movie']==canonical)
            if len(sys.argv)>1:
                with sqlite3.connect('file:'+sys.argv[1]+'?mode=ro',uri=True) as baseline:
                    originals=[json.loads(r[0]) for r in baseline.execute("SELECT data FROM releases WHERE json_extract(data,'$.title')=? AND json_extract(data,'$.series')=1",('Разочарование',))]
                assert {r['id'] for r in originals}=={r['id'] for r in rows}
                assert all(compatible(a,b) for a in originals for b in rows)
                old=Counter(r['movie'] for r in originals)
                for mid in old:
                    assert not db.execute('SELECT 1 FROM releases WHERE movie=? AND movie<>?',(mid,canonical)).fetchone()
                    assert not db.execute("SELECT 1 FROM releases WHERE movie<>? AND EXISTS (SELECT 1 FROM json_each(releases.data,'$.movie_aliases') WHERE value=?)",(canonical,mid)).fetchone()
                    db.execute('DELETE FROM retired_movie_aliases WHERE alias=?',(mid,))
                anchor['movie_aliases']=list(set(anchor.get('movie_aliases',[]))|set(old))
            files=[tuple(r) for r in db.execute('SELECT * FROM source_files WHERE release IN ('+','.join('?' for _ in rows)+') ORDER BY release,file',[r['id'] for r in rows])]
            c.put(anchor,db)
            after=[json.loads(r['data']) for r in db.execute("SELECT data FROM releases WHERE json_extract(data,'$.title')=? AND json_extract(data,'$.series')=1",('Разочарование',))]
            assert len(after)==len(rows) and {r['movie'] for r in after}=={canonical}
            assert files==[tuple(r) for r in db.execute('SELECT * FROM source_files WHERE release IN ('+','.join('?' for _ in rows)+') ORDER BY release,file',[r['id'] for r in rows])]
        for mid in old:
            assert {r['id'] for r in c.movie_releases(mid)}=={r['id'] for r in rows}
        cards=[m for m in c.movies('Разочарование') if m['title']=='Разочарование' and m['series']]
        assert len(cards)==1 and len(cards[0]['releases'])==len(rows)
        print(json.dumps(dict(before=dict(old),after=canonical,releases=len(rows),file_rows_preserved=len(files),backup=str(backup)),ensure_ascii=False))
    finally: await c.images.close()

asyncio.run(main())
