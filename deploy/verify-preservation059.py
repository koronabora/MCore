"""Compare original/repaired snapshots, including archived displaced progress."""
import json
import sqlite3
import sys

before = sqlite3.connect('file:'+sys.argv[1]+'?mode=ro',uri=True)
after = sqlite3.connect('file:'+sys.argv[2]+'?mode=ro',uri=True)
before.row_factory = after.row_factory = sqlite3.Row
for table in ('users','torrents','media_info'):
    assert [tuple(r) for r in before.execute('SELECT * FROM '+table)] == [tuple(r) for r in after.execute('SELECT * FROM '+table)], table
for table in ('history','episode_history'):
    original = {json.dumps(dict(r),sort_keys=True) for r in before.execute('SELECT * FROM '+table)}
    current = {json.dumps(dict(r),sort_keys=True) for r in after.execute('SELECT * FROM '+table)}
    archived = {r[0] for r in after.execute('SELECT data FROM identity_history_archive WHERE kind=?',(table,))}
    assert original <= current | archived, table+' lost progress'
    print('PRESERVED',table,len(original),'rows',flush=True)
def files(db):
    return {(r['release'],r['file']):{k:v for k,v in json.loads(r['data']).items() if k not in ('episode','season','number')} for r in db.execute('SELECT * FROM source_files')}
assert files(before) == files(after), 'Manifest bindings changed'
old = {r['id']:json.loads(r['data']) for r in before.execute('SELECT id,data FROM releases')}
new = {r['id']:json.loads(r['data']) for r in after.execute('SELECT id,data FROM releases')}
assert old.keys()==new.keys()
for rid,item in old.items():
    for field in ('torrent_id','magnet','size','description','poster','screenshots'):
        if item.get(field):
            # Fresh tracker replay may enrich descriptions after the repair.
            assert new[rid].get(field), (rid,field,'erased')
            if field in ('torrent_id','magnet','size'):
                assert new[rid][field]==item[field],(rid,field,'changed')
print('PASS: accounts, torrent state, file bindings, release IDs, metadata and all prior watch progress retained',flush=True)
