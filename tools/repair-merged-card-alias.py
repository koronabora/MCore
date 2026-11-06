"""Restore a journaled full-card merge URL shadowed by an older outside alias."""
import json
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from mcore.store import Store
from mcore.identity_repair import archive, inventories

store=Store(sys.argv[1]); alias=sys.argv[2]
with store.connect() as db:
    db.execute('BEGIN IMMEDIATE')
    assert not db.execute('SELECT 1 FROM releases WHERE movie=?',(alias,)).fetchone()
    assert not db.execute('SELECT 1 FROM retired_movie_aliases WHERE alias=?',(alias,)).fetchone()
    ops=[json.loads(r[0]) for r in db.execute('SELECT data FROM identity_repairs')]
    op=next(o for o in ops if o['stage']=='merge' and alias in o['movies'])
    ids=list(op['expected'])
    owners={r[0] for r in db.execute('SELECT movie FROM releases WHERE id IN ('+','.join('?' for _ in ids)+')',ids)}
    assert len(owners)==1
    target=next(iter(owners))
    rows=db.execute("SELECT * FROM releases WHERE movie<>? AND EXISTS (SELECT 1 FROM json_each(releases.data,'$.movie_aliases') WHERE value=?)",(target,alias)).fetchall()
    for row in rows:
        before=inventories(db,[row['id']])
        archive(db,'releases',row)
        data=json.loads(row['data']); data['movie_aliases']=[a for a in data.get('movie_aliases',[]) if a!=alias]
        db.execute('UPDATE releases SET data=? WHERE id=?',(json.dumps(data,ensure_ascii=False),row['id']))
        db.execute('INSERT INTO source_versions VALUES (?,1) ON CONFLICT(release) DO UPDATE SET revision=revision+1',(row['id'],))
        assert inventories(db,[row['id']])==before
    print(json.dumps(dict(alias=alias,target=target,stale_aliases_removed=len(rows))))
