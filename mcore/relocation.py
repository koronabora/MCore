"""Keep dependent indexes and torrent-bound progress consistent with card moves."""
import json


def moved(db, release, previous, target):
    db.execute('UPDATE episode_files SET movie=? WHERE release=?', (target, release))
    db.execute('INSERT INTO source_versions VALUES (?,1) ON CONFLICT(release) DO UPDATE SET revision=revision+1', (release,))
    if previous == target:
        return
    row = db.execute('SELECT data FROM releases WHERE id=?', (release,)).fetchone()
    torrent = json.loads(row['data']).get('torrent_id') if row else None
    if not torrent:
        return
    owners = {r['movie'] for r in db.execute("SELECT movie FROM releases WHERE json_extract(data,'$.torrent_id')=?", (torrent,))}
    if owners != {target}:
        return
    for table, keys in (('history', ('user','movie')), ('episode_history', ('user','movie','episode'))):
        for row in db.execute(f'SELECT * FROM {table} WHERE movie=? AND torrent=?', (previous,torrent)).fetchall():
            data = dict(row)
            data['movie'] = target
            if table == 'episode_history':
                file = db.execute('SELECT episode FROM episode_files WHERE torrent=? AND file=?',(torrent,row['file'])).fetchone()
                if file:
                    data['episode'] = file['episode']
            where = ' AND '.join(k+'=?' for k in keys)
            prior = db.execute(f'SELECT * FROM {table} WHERE '+where, tuple(data[k] for k in keys)).fetchone()
            if prior:
                db.execute('INSERT OR IGNORE INTO identity_history_archive VALUES (?,?)', (table,json.dumps(dict(prior),sort_keys=True)))
            db.execute('INSERT OR IGNORE INTO identity_history_archive VALUES (?,?)', (table,json.dumps(dict(row),sort_keys=True)))
            if not prior or prior['updated'] < data['updated']:
                db.execute(f'INSERT OR REPLACE INTO {table} ({",".join(data)}) VALUES ({",".join("?" for _ in data)})',tuple(data.values()))
            db.execute(f'DELETE FROM {table} WHERE '+where,tuple(row[k] for k in keys))
