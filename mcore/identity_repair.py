"""Snapshot-planned, transactionally revalidated card repairs; no tracker access."""
from collections import defaultdict
import hashlib
import itertools
import json
import re
import time
from .catalog import Catalog, normalize, title_key
from .identity import compatible, facts, identity_name
from .relocation import moved


def fingerprint(item):
    fields=('id','movie','provider','source_id','title','release_title','year','series',
            'external_ids','title_aliases','movie_aliases','identity_version')
    return hashlib.sha256(json.dumps({k:item.get(k) for k in fields},sort_keys=True).encode()).hexdigest()


def coherent(rows, strong=False):
    if not rows or not all(compatible(a,b) for a,b in itertools.combinations(rows,2)):
        return False
    ids=defaultdict(set)
    for row in rows:
        for k,v in (row.get('external_ids') or {}).items():
            if v: ids[k].add(v)
    if any(len(v)>1 for v in ids.values()): return False
    if strong:
        names=set.intersection(*(facts(r)['foreign'] for r in rows))
        shared=set.intersection(*(set((k,str(v)) for k,v in (r.get('external_ids') or {}).items()
            if v and k in ('imdb','kinopoisk')) for r in rows))
        return bool(names or shared)
    return True


def plan(db, report, stage):
    operations=[]
    for entry in report['internal_conflicts'] if stage=='split' else report['duplicate_components']:
        if stage=='split':
            if not entry['incompatible_example']: continue
            mids=[entry['movie']]
        else:
            if not entry['strong_evidence'] or not entry['complete_pairwise_compatibility']: continue
            mids=entry['movies']
        rows=[json.loads(r['data']) for r in db.execute('SELECT data FROM releases WHERE movie IN ('+
            ','.join('?' for _ in mids)+') ORDER BY id',mids)]
        if not rows: continue
        if stage=='split':
            parts=[]
            # Complete-link clustering: a bilingual bridge cannot join incompatible works.
            for row in rows:
                matches=[part for part in parts if coherent(part+[row])]
                if len(matches)==1: matches[0].append(row)
                else: parts.append([row])
            if len(parts)<2: continue
            targets={r['id']:hashlib.sha256(('repair-split-v1:'+mids[0]+':'+part[0]['id']).encode()).hexdigest()[:24]
                     for part in parts for r in part}
        else:
            if not coherent(rows,strong=True): continue
            sizes={mid:sum(r['movie']==mid for r in rows) for mid in mids}
            target=min(mids,key=lambda mid:(-sizes[mid],mid))
            targets={r['id']:target for r in rows}
        op=dict(stage=stage,movies=sorted(mids),expected={r['id']:fingerprint(r) for r in rows},targets=targets)
        op['key']=hashlib.sha256(json.dumps(op,sort_keys=True).encode()).hexdigest()
        operations.append(op)
    return operations


def initialize(db):
    db.execute('''CREATE TABLE IF NOT EXISTS identity_repairs (
        key TEXT PRIMARY KEY, applied REAL NOT NULL, data TEXT NOT NULL)''')
    db.execute('''CREATE TABLE IF NOT EXISTS identity_repair_archive (
        kind TEXT NOT NULL, data TEXT NOT NULL, PRIMARY KEY(kind,data))''')


def archive(db, table, row):
    db.execute('INSERT OR IGNORE INTO identity_repair_archive VALUES (?,?)',
               (table,json.dumps(dict(row),sort_keys=True)))


def inventories(db, ids):
    result={}
    marks=','.join('?' for _ in ids)
    for table in ('source_files','torrent_manifests','source_prepared','source_index_jobs','dvd_catalog','media_catalog'):
        rows=sorted(tuple(r) for r in db.execute(f'SELECT * FROM {table} WHERE release IN ({marks})',ids))
        result[table]=hashlib.sha256(json.dumps(rows,sort_keys=True).encode()).hexdigest()
    return result


def apply(db, op):
    """Caller owns one IMMEDIATE transaction. A stale plan never overwrites new identity."""
    if db.execute('SELECT 1 FROM identity_repairs WHERE key=?',(op['key'],)).fetchone(): return 'already_applied'
    mids=op['movies']; marks=','.join('?' for _ in mids)
    rows=[json.loads(r['data']) for r in db.execute(f'SELECT data FROM releases WHERE movie IN ({marks}) ORDER BY id',mids)]
    if {r['id']:fingerprint(r) for r in rows}!=op['expected']: return 'stale'
    target_groups=defaultdict(list)
    for row in rows: target_groups[op['targets'][row['id']]].append(row)
    if any(not coherent(part,strong=op['stage']=='merge') for part in target_groups.values()): return 'incompatible'
    if op['stage']=='split':
        if any(db.execute('SELECT 1 FROM releases WHERE movie=?',(mid,)).fetchone() for mid in target_groups):
            return 'target_occupied'
    ids=[r['id'] for r in rows]
    previous={r['id']:r['movie'] for r in rows}
    protected=inventories(db,ids)
    for table in ('history','episode_history','dvd_history','media_history','season_metadata','external_episodes'):
        for row in db.execute(f'SELECT * FROM {table} WHERE movie IN ({marks})',mids).fetchall(): archive(db,table,row)
    retired={r[0] for r in db.execute('SELECT alias FROM retired_movie_aliases')}
    if op['stage']=='split':
        aliases=defaultdict(set)
        for row in rows:
            for alias in row.get('movie_aliases',[]): aliases[alias].add(op['targets'][row['id']])
        retired.update(mids)
        retired.update(a for a,targets in aliases.items() if len(targets)>1)
        for alias in retired:
            if alias in mids or len(aliases.get(alias,()))>1:
                db.execute('INSERT OR IGNORE INTO retired_movie_aliases VALUES (?)',(alias,))
    else:
        for mid in mids:
            outside=db.execute(f"SELECT * FROM releases WHERE movie NOT IN ({marks}) AND EXISTS "
                "(SELECT 1 FROM json_each(releases.data,'$.movie_aliases') WHERE value=?)",(*mids,mid)).fetchall()
            if mid in retired:
                if outside: return 'ambiguous_alias'
                retired.remove(mid)
                db.execute('DELETE FROM retired_movie_aliases WHERE alias=?',(mid,))
            # A currently owned card ID takes precedence over historical aliases.
            # Preserve that meaning when it becomes a redirect after the merge.
            for outside_row in outside:
                archive(db,'releases',outside_row)
                data=json.loads(outside_row['data'])
                data['movie_aliases']=[a for a in data.get('movie_aliases',[]) if a!=mid]
                db.execute('UPDATE releases SET data=? WHERE id=?',(json.dumps(data,ensure_ascii=False),data['id']))
                db.execute('INSERT INTO source_versions VALUES (?,1) ON CONFLICT(release) DO UPDATE SET revision=revision+1',(data['id'],))
    for row in rows:
        target=op['targets'][row['id']]
        archive(db,'releases',dict(id=row['id'],movie=row['movie'],data=json.dumps(row,ensure_ascii=False)))
        row['movie']=target
        parsed=normalize(row['provider'],{'Id':row['source_id'],'Title':row['release_title'],'series':row.get('series')})
        row['title_aliases']=list(dict.fromkeys(a for a in
            (parsed.get('title_aliases',[]) if parsed else [])+row.get('title_aliases',[]) if identity_name(a)))
        row['movie_aliases']=sorted((set(row.get('movie_aliases',[]))|(set(mids) if op['stage']=='merge' else set()))-retired-{target})
        row['identity_version']=3
        db.execute('UPDATE releases SET movie=?,data=? WHERE id=?',(target,json.dumps(row,ensure_ascii=False),row['id']))
        db.execute('DELETE FROM release_search WHERE rowid=(SELECT row_id FROM release_search_keys WHERE release=?)',(row['id'],))
        key=db.execute('INSERT INTO release_search(release,terms) VALUES (?,?)',(row['id'],Catalog.search_terms(row))).lastrowid
        db.execute('INSERT OR REPLACE INTO release_search_keys VALUES (?,?)',(row['id'],key))
    for rid in ids:
        moved(db,rid,previous[rid],op['targets'][rid])
    db.execute(f'DELETE FROM title_links WHERE movie IN ({marks})',mids)
    for row in rows:
        kind='anime' if re.search(r'(?i)\[TV\]|\bаниме\b|сёнэн',row['release_title']) else 'series' if row.get('series') else 'film'
        year=row.get('year','') if kind=='film' else ''
        for alias in row.get('title_aliases',[])+[row['title']]:
            if identity_name(alias): db.execute('INSERT OR IGNORE INTO title_links VALUES (?,?,?,?)',(title_key(alias),kind,year,row['movie']))
        for source,value in (row.get('external_ids') or {}).items():
            if source in ('imdb','kinopoisk') and value:
                db.execute('INSERT OR IGNORE INTO title_links VALUES (?,?,?,?)',(source+':'+str(value),kind,'',row['movie']))
    for table,catalog_table in (('dvd_history','dvd_catalog'),('media_history','media_catalog')):
        sources=defaultdict(set)
        for row in db.execute(f'SELECT release,data FROM {catalog_table} WHERE release IN ('+','.join('?' for _ in ids)+')',ids):
            for title in json.loads(row['data']).get('titles',[]):
                if title.get('source'): sources[title['source']].add(op['targets'][row['release']])
        for source,targets in sources.items():
            if len(targets)==1:
                db.execute(f'UPDATE {table} SET movie=? WHERE source=? AND movie IN ({marks})',(next(iter(targets)),source,*mids))
    if op['stage']=='merge':
        target=next(iter(target_groups))
        for table in ('season_metadata','external_episodes'):
            for row in db.execute(f'SELECT * FROM {table} WHERE movie IN ({marks}) AND movie<>?',(*mids,target)).fetchall():
                data=dict(row); data['movie']=target
                db.execute(f'INSERT OR IGNORE INTO {table} ({",".join(data)}) VALUES ({",".join("?" for _ in data)})',tuple(data.values()))
            db.execute(f'DELETE FROM {table} WHERE movie IN ({marks}) AND movie<>?',(*mids,target))
        # Pure merges can move history without a known torrent; splits cannot.
        for table,keys in (('history',('user','movie')),('episode_history',('user','movie','episode'))):
            for row in db.execute(f'SELECT * FROM {table} WHERE movie IN ({marks}) AND movie<>?',(*mids,target)).fetchall():
                data=dict(row); data['movie']=target
                where=' AND '.join(k+'=?' for k in keys)
                prior=db.execute(f'SELECT * FROM {table} WHERE '+where,tuple(data[k] for k in keys)).fetchone()
                if not prior or prior['updated']<data['updated']:
                    if prior: archive(db,table,prior)
                    db.execute(f'INSERT OR REPLACE INTO {table} ({",".join(data)}) VALUES ({",".join("?" for _ in data)})',tuple(data.values()))
                db.execute(f'DELETE FROM {table} WHERE '+where,tuple(row[k] for k in keys))
    assert inventories(db,ids)==protected, 'Inventory/source state changed during identity repair'
    db.execute('INSERT INTO identity_repairs VALUES (?,?,?)',(op['key'],time.time(),json.dumps(op,sort_keys=True)))
    return 'applied'
