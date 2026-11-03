"""Read-only audit by default. --apply repairs the confirmed mixed card transactionally.

Run with MCore stopped for --apply; all payload files and accounts are untouched.
"""
import argparse
from collections import defaultdict
import hashlib
import json
import re
from pathlib import Path
import sqlite3
import subprocess
import time

from mcore.catalog import normalize, title_key, Catalog
from mcore.episodes import identify
from mcore.identity import compatible, facts
from mcore.torrent_identity import keys

parser = argparse.ArgumentParser()
parser.add_argument('--db', default='/var/lib/mcore/mcore.db')
parser.add_argument('--apply', action='store_true')
parser.add_argument('--offline-copy', action='store_true', help='Allow applying to a private database copy')
parser.add_argument('--backup-dir', default='/var/backups/mcore')
args = parser.parse_args()
mid = '5f32dc62bac8e938e258a79e'
db = sqlite3.connect('file:'+args.db+'?mode='+('rw' if args.apply else 'ro'), uri=True)
db.row_factory = sqlite3.Row
items = [json.loads(r[0]) for r in db.execute('SELECT data FROM releases WHERE movie=?', (mid,))]
assert items, 'Confirmed mixed group not found'
groups = []
for item in sorted(items, key=lambda i: (facts(i)['year'], facts(i)['season'], i['id'])):
    targets = [g for g in groups if all(compatible(item, other) for other in g)]
    if len(targets) == 1:
        targets[0].append(item)
    else:
        groups.append([item])
if len(groups) == 1:
    print('No conflicting works remain in the target group; no changes made.', flush=True)
    raise SystemExit(0)
largest = max(groups, key=len)
mapping, corrected = {}, {}
alias_owners = defaultdict(set)
for group in groups:
    first = group[0]
    normalized = normalize(first['provider'], {'Id': first['source_id'], 'Title': first['release_title']})
    target = mid if group is largest else hashlib.sha256((normalized['movie']+':split:'+str(facts(first)['year'])).encode()).hexdigest()[:24] if normalized['series'] else normalized['movie']
    existing = [json.loads(r[0]) for r in db.execute('SELECT data FROM releases WHERE movie=?', (target,)) if json.loads(r[0])['id'] not in {x['id'] for x in items}]
    assert all(compatible(a | {'series': normalize(a['provider'], {'Id': a['source_id'], 'Title': a['release_title']})['series']}, b)
               for a in group for b in existing), 'New target has conflicting releases'
    print(json.dumps(dict(movie=target, releases=[dict(id=i['id'],year=i.get('year'),title=i['release_title']) for i in group]), ensure_ascii=False), flush=True)
    for item in group:
        mapping[item['id']] = target
        parsed = normalize(item['provider'], {'Id': item['source_id'], 'Title': item['release_title']})
        corrected[item['id']] = item | {k: parsed[k] for k in ('title','title_aliases','year','series','season')}
        for alias in set(item.get('movie_aliases', [])+[mid]):
            alias_owners[alias].add(target)

# Audit every cached manifest against its release and the stored torrent metadata.
import libtorrent as lt
bad, checked, missing = [], 0, 0
metadata = {}
for row in db.execute('SELECT s.release,s.file,s.data,r.data release_data FROM source_files s JOIN releases r ON r.id=s.release'):
    file, release = json.loads(row['data']), json.loads(row['release_data'])
    key = file.get('torrent', '')
    reason = ''
    if file.get('release') != row['release'] or file.get('index') != row['file'] or release.get('torrent_id') != key:
        reason = 'manifest identity mismatch'
    if key not in metadata:
        path = Path(args.db).parent/'resume'/(key+'.torrent')
        metadata[key] = lt.torrent_info(path.read_bytes()) if path.exists() else None
    info = metadata[key]
    if info:
        index = row['file']; files = info.files()
        if key not in keys(info.info_hashes()) or not 0 <= index < files.num_files():
            reason = 'torrent hash/index mismatch'
        elif files.file_path(index) != file['name'] or files.file_size(index) != file['size']:
            reason = 'torrent file name/size mismatch'
        checked += 1
    else:
        missing += 1
    if reason:
        bad.append(dict(release=row['release'], file=row['file'], reason=reason, expected=key,
                        actual=str(info.info_hashes().get_best()) if info else None,
                        name=file.get('name')))
print('MANIFEST AUDIT', json.dumps(dict(checked=checked, metadata_missing=missing, mismatches=bad[:40], mismatch_count=len(bad))), flush=True)
if not args.apply:
    raise SystemExit(0)
if args.offline_copy:
    assert Path(args.db).resolve() != Path('/var/lib/mcore/mcore.db').resolve(), 'Expected private database copy'
else:
    assert subprocess.run(['systemctl','is-active','--quiet','mcore']).returncode != 0, 'Stop MCore before repair'
backup = Path(args.backup_dir)/('identity058-'+str(time.time_ns()))
backup.mkdir(parents=True, mode=0o700)
with sqlite3.connect(backup/'mcore.db') as out:
    db.backup(out)
(backup/'plan.json').write_text(json.dumps(mapping, indent=2))
with db:
    db.execute('DELETE FROM title_links WHERE movie=?', (mid,))
    episode_ids = {}
    for rid, item in corrected.items():
        target = mapping[rid]
        item['movie'] = target
        item['movie_aliases'] = [a for a in item.get('movie_aliases', []) if alias_owners[a] == {target} and a != mid]
        db.execute('UPDATE releases SET movie=?,data=? WHERE id=?', (target,json.dumps(item,ensure_ascii=False),rid))
        db.execute('UPDATE episode_files SET movie=? WHERE release=?', (target,rid))
        files = db.execute('SELECT file,data FROM source_files WHERE release=?', (rid,)).fetchall()
        for row in files:
            file = json.loads(row['data'])
            episode, season, number = identify(file['name'], item)
            episode = episode or ('movie' if not item['series'] and len(files) == 1 else f"file:{file['torrent']}:{file['index']}")
            file.update(episode=episode, season=season, number=number)
            episode_ids[(file['torrent'],file['index'])] = episode
            db.execute('UPDATE source_files SET data=? WHERE release=? AND file=?', (json.dumps(file),rid,row['file']))
            db.execute('UPDATE episode_files SET episode=?,season=?,number=? WHERE release=? AND file=?', (episode,season,number,rid,row['file']))
        db.execute('INSERT INTO source_versions VALUES (?,1) ON CONFLICT(release) DO UPDATE SET revision=revision+1', (rid,))
        kind = 'anime' if re.search(r'(?i)\[TV\]|\bаниме\b|сёнэн', item['release_title']) else 'series' if item['series'] else 'film'
        year = item['year'] if kind == 'film' else ''
        for alias in {title_key(a) for a in item['title_aliases']+[item['title']]}:
            db.execute('INSERT OR IGNORE INTO title_links VALUES (?,?,?,?)', (alias,kind,year,target))
        for source, value in (item.get('external_ids') or {}).items():
            if source in ('imdb','kinopoisk') and value:
                db.execute('INSERT OR IGNORE INTO title_links VALUES (?,?,?,?)', (source+':'+value,kind,'',target))
        db.execute('DELETE FROM release_search WHERE rowid=(SELECT row_id FROM release_search_keys WHERE release=?)', (rid,))
        rowid = db.execute('INSERT INTO release_search(release,terms) VALUES (?,?)', (rid,Catalog.search_terms(item))).lastrowid
        db.execute('INSERT OR REPLACE INTO release_search_keys VALUES (?,?)', (rid,rowid))
    # Keep all old progress rows; copy unambiguous torrent-bound progress to its
    # actual work, preferring a newer existing row. Unbound progress stays put.
    torrents = defaultdict(set)
    for item in corrected.values():
        if item.get('torrent_id'):
            torrents[item['torrent_id']].add(item['movie'])
    for table, key in [('history', ('user','movie')), ('episode_history', ('user','movie','episode'))]:
        for row in db.execute(f'SELECT * FROM {table} WHERE movie=?', (mid,)).fetchall():
            targets = torrents.get(row['torrent'], set())
            if len(targets) != 1:
                continue
            data = dict(row); data['movie'] = next(iter(targets))
            if table == 'episode_history':
                data['episode'] = episode_ids.get((row['torrent'],row['file']), row['episode'])
            columns = list(data)
            where = ' AND '.join(k+'=?' for k in key)
            old = db.execute(f'SELECT updated FROM {table} WHERE '+where, tuple(data[k] for k in key)).fetchone()
            if not old or old['updated'] < data['updated']:
                db.execute(f'INSERT OR REPLACE INTO {table} ({",".join(columns)}) VALUES ({",".join("?" for _ in columns)})', tuple(data.values()))
            if data['movie'] != mid or table == 'episode_history' and data['episode'] != row['episode']:
                db.execute(f'DELETE FROM {table} WHERE '+where, tuple(row[k] for k in key))
print('APPLIED; backup:', backup, flush=True)
