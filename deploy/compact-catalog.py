"""Resumable, lossless JSON compaction. Run as the service user after rollout."""
import argparse
import json
import time
from pathlib import Path

from mcore.episodes import pack_file, unpack_file
from mcore.store import Store


def compact(store, table, batch=256, delay=0, expand=False):
    assert table in ('releases','source_files','torrent_manifests')
    key = ('expand-v1:' if expand else 'compact-v1:')+table
    with store.connect() as db:
        row = db.execute('SELECT value FROM sync_state WHERE key=?',(key,)).fetchone()
        if row and row[0]=='done':
            return
        last = int(row[0]) if row else 0
        if table=='source_files':
            db.execute('DELETE FROM sync_state WHERE key=?',
                       (('compact-v1:' if expand else 'expand-v1:')+table,))
            db.commit()
        changed = saved = 0
        while True:
            columns = 'rowid,data,release,file' if table=='source_files' else 'rowid,data'
            rows = db.execute(f'SELECT {columns} FROM {table} WHERE rowid>? ORDER BY rowid LIMIT ?',
                              (last,batch)).fetchall()
            updates = []
            for row in rows:
                old = row['data']
                obj = json.loads(old)
                if expand:
                    if obj.get('_row_key')!=1:
                        continue
                    obj = unpack_file(row)
                    new = json.dumps(obj,ensure_ascii=False,separators=(',',':'))
                    check = json.loads(new)
                elif table=='source_files':
                    if obj.get('_row_key')==1:
                        continue
                    if obj.get('release')!=row['release'] or obj.get('index')!=row['file']:
                        continue
                    new = pack_file(obj)
                    check = unpack_file(dict(row,data=new))
                else:
                    new = json.dumps(obj,ensure_ascii=False,separators=(',',':'))
                    check = json.loads(new)
                if check!=obj:
                    raise ValueError(f'Round trip failed: {table} {row["rowid"]}')
                if new!=old:
                    updates.append((new,row['rowid'],old))
            last = rows[-1]['rowid'] if rows else 'done'
            # Compare the original bytes so a simultaneous refresh always wins.
            if updates:
                count = db.executemany(f'UPDATE {table} SET data=? WHERE rowid=? AND data=?',updates).rowcount
                changed += count
                if count==len(updates):
                    saved += sum(len(old.encode())-len(new.encode()) for new,_,old in updates)
            db.execute('INSERT OR REPLACE INTO sync_state VALUES (?,?)',(key,str(last)))
            db.commit()
            if not rows:
                break
            if delay:
                time.sleep(delay)
        print(table,changed,'changed, saved at least',saved,'bytes',flush=True)


if __name__=='__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('directory',type=Path)
    parser.add_argument('--delay',type=float,default=.1,help='seconds between write batches')
    parser.add_argument('--expand',action='store_true',help='restore embedded file keys before a code rollback, with writers stopped')
    args = parser.parse_args()
    if not (args.directory/'mcore.db').is_file():
        parser.error('Existing catalog required')
    start = time.monotonic()
    store = Store(args.directory)
    for table in (('source_files',) if args.expand else ('source_files','torrent_manifests','releases')):
        compact(store,table,delay=args.delay,expand=args.expand)
    with store.connect() as db:
        print('seconds',round(time.monotonic()-start,2),'free pages',db.execute('pragma freelist_count').fetchone()[0])
