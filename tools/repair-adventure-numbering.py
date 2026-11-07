"""Apply fetched tracker-title evidence; preserve release identity and inventories."""
import json
from pathlib import Path
import sqlite3
import sys
import time
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from mcore.catalog import Catalog, normalize
from mcore.episodes import catalog, refresh_season_totals
from mcore.identity_repair import inventories
from mcore.store import Store

store=Store('/var/lib/mcore')
detail=json.loads(Path('/var/lib/mcore/adventure-detail-evidence.json').read_text())
rid='rutracker:3951909'
parsed=normalize('rutracker',dict(Id='3951909',Title=detail['detail_title'],TitleOrigin='tracker-detail'))
assert parsed['numbering']['seasons']==[1,2,3,4,5,6] and parsed['numbering']['total']==89
backup=Path('/var/backups/mcore')/('adventure-numbering-'+str(int(time.time())))
backup.mkdir(mode=0o700)
with store.connect() as db:
    db.execute('BEGIN IMMEDIATE')
    row=db.execute('SELECT * FROM releases WHERE id=?',(rid,)).fetchone()
    item=json.loads(row['data']); mid=item['movie']
    preserved=inventories(db,[rid])
    history={table:[tuple(r) for r in db.execute('SELECT * FROM '+table)] for table in ('history','episode_history','media_history','dvd_history')}
    (backup/'release.json').write_text(json.dumps(dict(row),ensure_ascii=False))
    (backup/'season-metadata.json').write_text(json.dumps([dict(r) for r in db.execute('SELECT * FROM season_metadata WHERE movie=?',(mid,))]))
    for field in ('title','title_aliases','series','season','release_title','tracker_title','title_origin','numbering'):
        item[field]=parsed[field]
    for field in ('description','director','poster','audio','screenshots','dimensions','external_ids'):
        if detail.get(field): item[field]=detail[field]
    item.update(metadata_at=time.time(),detail_verified=True)
    db.execute('UPDATE releases SET data=? WHERE id=?',(json.dumps(item,ensure_ascii=False),rid))
    db.execute('DELETE FROM release_search WHERE rowid=(SELECT row_id FROM release_search_keys WHERE release=?)',(rid,))
    key=db.execute('INSERT INTO release_search(release,terms) VALUES (?,?)',(rid,Catalog.search_terms(item))).lastrowid
    db.execute('INSERT OR REPLACE INTO release_search_keys VALUES (?,?)',(rid,key))
    db.execute('INSERT INTO source_versions VALUES (?,1) ON CONFLICT(release) DO UPDATE SET revision=revision+1',(rid,))
    refresh_season_totals(store,mid,db)
    assert preserved==inventories(db,[rid])
    assert history=={table:[tuple(r) for r in db.execute('SELECT * FROM '+table)] for table in history}
with store.connect() as db:
    releases=[json.loads(r[0]) for r in db.execute('SELECT data FROM releases WHERE movie=?',(mid,))]
    search=json.loads(Path('/var/lib/mcore/adventure-search-evidence.json').read_text())
    missing=[r['Id'] for r in search if not db.execute('SELECT 1 FROM releases WHERE id=?',('rutracker:'+r['Id'],)).fetchone()]
result=catalog(store,releases,[mid],'')
assert result['season_totals'].get(1)==26,result['season_totals']
media=[s for s in result['media_sources'] if s['release']==rid]
assert len(media)==89
assert sum(s['season']==1 for s in media)==13
print(json.dumps(dict(backup=str(backup),movie=mid,season_totals=result['season_totals'],
    releases=len(releases),rutracker=sum(r['provider']=='rutracker' for r in releases),
    search_results=len(search),search_missing=missing,remux_files=len(media),season1_files=13,
    inventory_and_history_unchanged=True),ensure_ascii=False))
