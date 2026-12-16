"""Offline full-catalog repair/reindex rehearsal. Production requires --apply.

Preserve payloads, manifests, metadata and release IDs. Split only incompatible
groups; do not globally merge separate cards based on uncertain aliases.
"""
import argparse
import asyncio
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import subprocess
import time

from mcore.catalog import Catalog, normalize, title_key
from mcore.identity import compatible, facts
from mcore.relocation import moved
from mcore.store import Store
from mcore.episodes import identify

parser = argparse.ArgumentParser()
parser.add_argument('--state', required=True)
parser.add_argument('--apply', action='store_true')
parser.add_argument('--replay', action='store_true')
args = parser.parse_args()
root = Path(args.state).resolve()
if root == Path('/var/lib/mcore'):
    assert args.apply, 'Production repair requires --apply'
    assert subprocess.run(['systemctl','is-active','--quiet','mcore']).returncode != 0, 'Stop MCore first'
store = Store(root)


def key(item):
    f = facts(item)
    signature = json.dumps({k: sorted(v) if isinstance(v,set) else v for k,v in f.items()},sort_keys=True)+json.dumps(item.get('external_ids') or {},sort_keys=True)
    if not compatible(item,item | {'id':'signature-probe:'+item['id']}):
        signature += item['id']
    return signature


def validate(db):
    groups = defaultdict(dict)
    for row in db.execute('SELECT movie,data FROM releases'):
        item = json.loads(row['data'])
        groups[row['movie']][key(item)] = item
    bad = []
    for mid, unique in groups.items():
        values = list(unique.values())
        if any(not compatible(a,b) for n,a in enumerate(values) for b in values[n+1:]):
            bad.append(mid)
    links = db.execute('SELECT count(*) FROM episode_files e LEFT JOIN releases r ON e.release=r.id WHERE r.id IS NULL OR e.movie<>r.movie OR e.torrent<>json_extract(r.data,\'$.torrent_id\')').fetchone()[0]
    assert not bad, f'Incompatible groups: {bad[:10]}'
    assert not links, f'Broken episode links: {links}'
    assert db.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
    return len(groups)


with store.connect() as db:
    originals = [json.loads(r['data']) for r in db.execute('SELECT data FROM releases ORDER BY id')]
    baseline = {table: [tuple(r) for r in db.execute('SELECT * FROM '+table)] for table in ('users','sessions','torrents','source_files','media_info')}
    groups = defaultdict(list)
    for old in originals:
        item = dict(old)
        parsed = normalize(old['provider'],{'Id':old['source_id'],'Title':old['release_title'],'series':old.get('detail_series',False)})
        if parsed and old['provider'] != 'local':
            item.update({k:parsed[k] for k in ('title','title_aliases','year','series','season','cycle')})
        groups[old['movie']].append(item)
    mapping, corrected, splits = {}, {}, {}
    used = set(groups)
    for mid, rows in groups.items():
        clusters = []
        signatures = defaultdict(list)
        for item in rows:
            signatures[key(item)].append(item)
        for batch in sorted(signatures.values(),key=lambda batch: (-len(batch),batch[0]['id'])):
            matches = [g for g in clusters if all(compatible(batch[0], other[0]) for other in g)]
            if matches:
                max(matches,key=lambda g:sum(len(b) for b in g)).append(batch)
            else:
                clusters.append([batch])
        clusters.sort(key=lambda g:(-sum(len(b) for b in g),g[0][0]['id']))
        if len(clusters)>1:
            splits[mid] = len(clusters)
        for n, cluster in enumerate(clusters):
            target = mid if n==0 else hashlib.sha256(('identity059:'+min(r['id'] for batch in cluster for r in batch)).encode()).hexdigest()[:24]
            if n:
                assert target not in used
                used.add(target)
            for batch in cluster:
                for item in batch:
                    mapping[item['id']] = target
                    corrected[item['id']] = item
    owners = defaultdict(set)
    for old in originals:
        for alias in set(old.get('movie_aliases',[])+[old['movie']]):
            owners[alias].add(mapping[old['id']])
    retired = {alias for alias,targets in owners.items() if len(targets | ({alias} if alias in used else set()))>1}
    db.executemany('INSERT OR IGNORE INTO retired_movie_aliases VALUES (?)',((a,) for a in retired))
    retired |= {r[0] for r in db.execute('SELECT alias FROM retired_movie_aliases')}
    db.execute('DELETE FROM title_links')
    db.execute('DELETE FROM release_search')
    db.execute('DELETE FROM release_search_keys')
    for old in originals:
        item = corrected[old['id']]
        target = mapping[item['id']]
        item['movie'] = target
        item['identity_version'] = 3
        if old['movie'] in splits and item['provider'] != 'local':
            # A persistent real-tracker follow-up, distinct from offline replay.
            item['metadata_at'] = 0
            requested = time.time()
            db.execute('INSERT OR IGNORE INTO identity_rechecks(release,requested) VALUES (?,?)',(item['id'],requested))
            payload = json.dumps({'release':item['id']},sort_keys=True)
            job = hashlib.sha256(('detail'+item['provider']+payload).encode()).hexdigest()
            db.execute("INSERT INTO sync_jobs(id,kind,provider,payload,due) VALUES (?,'detail',?,?,0) ON CONFLICT(id) DO UPDATE SET due=0,completed=0,attempts=0,error=''",(job,item['provider'],payload))
        item['movie_aliases'] = sorted(a for a in set(old.get('movie_aliases',[])+[old['movie']]) if a not in retired)
        db.execute('UPDATE releases SET movie=?,data=? WHERE id=?',(target,json.dumps(item,ensure_ascii=False),item['id']))
        kind = 'anime' if re.search(r'(?i)\[TV\]|\bаниме\b|сёнэн',item['release_title']) else 'series' if item.get('series') else 'film'
        year = item.get('year','') if kind=='film' else ''
        for alias in {title_key(a) for a in item.get('title_aliases',[])+[item['title']] if a}:
            db.execute('INSERT OR IGNORE INTO title_links VALUES (?,?,?,?)',(alias,kind,year,target))
        for source,value in (item.get('external_ids') or {}).items():
            if source in ('imdb','kinopoisk') and value:
                db.execute('INSERT OR IGNORE INTO title_links VALUES (?,?,?,?)',(source+':'+value,kind,'',target))
        rowid = db.execute('INSERT INTO release_search(release,terms) VALUES (?,?)',(item['id'],Catalog.search_terms(item))).lastrowid
        db.execute('INSERT INTO release_search_keys VALUES (?,?)',(item['id'],rowid))
    for old in originals:
        target = mapping[old['id']]
        item = corrected[old['id']]
        if any(old.get(k) != item.get(k) for k in ('series','season')):
            from mcore.episodes import unpack_file, pack_file
            files = db.execute('SELECT release,file,data FROM source_files WHERE release=?',(old['id'],)).fetchall()
            for row in files:
                file = unpack_file(row)
                episode, season, number = identify(file['name'],item)
                episode = episode or ('movie' if not item.get('series') and len(files)==1 else f"file:{file['torrent']}:{file['index']}")
                file.update(episode=episode,season=season,number=number)
                db.execute('UPDATE source_files SET data=? WHERE release=? AND file=?',(pack_file(file),old['id'],row['file']))
                db.execute('UPDATE episode_files SET episode=?,season=?,number=? WHERE release=? AND file=?',(episode,season,number,old['id'],row['file']))
        if old['movie'] != target:
            moved(db,old['id'],old['movie'],target)
    # Also repair stale links created by earlier online merges.
    for row in db.execute('SELECT e.release,e.movie,r.movie target FROM episode_files e JOIN releases r ON r.id=e.release WHERE e.movie<>r.movie GROUP BY e.release,e.movie').fetchall():
        moved(db,row['release'],row['movie'],row['target'])
    for mid in splits:
        # Unbound season data cannot be assigned to one child confidently.
        # Archive it before removal; source manifests remain authoritative.
        for table in ('season_metadata','external_episodes'):
            for row in db.execute(f'SELECT * FROM {table} WHERE movie=?',(mid,)).fetchall():
                db.execute('INSERT OR IGNORE INTO identity_history_archive VALUES (?,?)',(table,json.dumps(dict(row),sort_keys=True)))
            db.execute(f'DELETE FROM {table} WHERE movie=?',(mid,))
    for row in db.execute('SELECT h.*,e.episode corrected FROM episode_history h JOIN episode_files e ON e.torrent=h.torrent AND e.file=h.file AND e.movie=h.movie WHERE h.episode<>e.episode').fetchall():
        data = {k:row[k] for k in row.keys() if k!='corrected'}
        db.execute('INSERT OR IGNORE INTO identity_history_archive VALUES (?,?)',('episode_history',json.dumps(data,sort_keys=True)))
        previous = data['episode']; data['episode'] = row['corrected']
        existing = db.execute('SELECT * FROM episode_history WHERE user=? AND movie=? AND episode=?',(data['user'],data['movie'],data['episode'])).fetchone()
        if existing:
            db.execute('INSERT OR IGNORE INTO identity_history_archive VALUES (?,?)',('episode_history',json.dumps(dict(existing),sort_keys=True)))
        if not existing or existing['updated'] < data['updated']:
            db.execute(f'INSERT OR REPLACE INTO episode_history ({",".join(data)}) VALUES ({",".join("?" for _ in data)})',tuple(data.values()))
        db.execute('DELETE FROM episode_history WHERE user=? AND movie=? AND episode=?',(data['user'],data['movie'],previous))
    cards = validate(db)
    for table, rows in baseline.items():
        after = [tuple(r) for r in db.execute('SELECT * FROM '+table)]
        if table == 'source_files':
            def bindings(rows):
                return [(r[0],r[1],{k:v for k,v in json.loads(r[2]).items() if k not in ('episode','season','number')}) for r in rows]
            assert bindings(rows) == bindings(after), 'File bindings changed'
        else:
            assert rows == after, table+' changed'
    report = dict(releases=len(originals),cards_before=len(groups),cards_after=cards,split_cards=len(splits),
                  moved_releases=sum(old['movie']!=mapping[old['id']] for old in originals),retired_aliases=len(retired),splits=splits)
    (root/'repair059-plan.json').write_text(json.dumps(report,ensure_ascii=False,indent=2))
print('REPAIR',json.dumps({k:v for k,v in report.items() if k!='splits'}),flush=True)


async def replay():
    catalog = Catalog(store,dict(providers=['rutracker','kinozal'],torapi_url='http://127.0.0.1:1'))
    try:
        for pass_number, rows in enumerate((originals, list(reversed(originals))),1):
            skipped = 0
            with store.connect() as db:
                for n,old in enumerate(rows):
                    item = normalize(old['provider'],{'Id':old['source_id'],'Title':old['release_title'],'series':old.get('detail_series',False)})
                    if not item:
                        skipped += 1
                        continue  # Non-video records rejected by the actual indexer.
                    catalog.put(item,db)
                    assert item['movie'] == mapping[old['id']], (pass_number,old['id'],mapping[old['id']],item['movie'])
                    if n%10000==0:
                        print('REINDEX',pass_number,n,flush=True)
                validate(db)
                for row in db.execute('SELECT data FROM releases'):
                    current = json.loads(row['data']); before = corrected[current['id']]
                    for field in ('description','poster','screenshots','torrent_id','magnet','size'):
                        if before.get(field):
                            assert current.get(field) == before[field], (pass_number,current['id'],'lost metadata',field)
            print('PASS: full raw-title reindex',pass_number,len(rows)-skipped,'video releases;',skipped,'non-video rejected; stable identities and episode links',flush=True)
    finally:
        await catalog.close()
if args.replay:
    asyncio.run(replay())
