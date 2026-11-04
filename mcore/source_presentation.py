"""Rebuildable presentation metadata; inventories and stable source IDs stay intact."""
import re
import json

VERSION = 1
EXTRA_PATH = re.compile(r'(?i)(?:^|[/ ._\-])(samples?|trailers?|extras?|bonus|featurettes?|making[ ._-]+of|сэмпл|трейлер|доп(?:олнител[а-я]*)?|бонус[а-я]*)(?:$|[/ ._\-])')
EXTRA_RELEASE = re.compile(r'(?i)(?:дополнительные\s+материалы|bonus[ ._-]+(?:disc|materials)|\bextras\b)')


def supplemental(release, name=''):
    return bool(EXTRA_RELEASE.search(release.get('release_title','')) or EXTRA_PATH.search(name.replace('\\','/')))


def ranges_size(ranges):
    end=-1; size=0
    for first,last in sorted(set(ranges)):
        if last<first or first<0:
            continue
        size+=max(0,last-max(first,end+1)+1); end=max(end,last)
    return size


def classify(data, kind):
    titles=data.get('titles',[])
    eligible=[]; seen=set()
    for t in titles:
        t.update(hidden=False,hidden_reason='',recommended=False)
        if kind=='dvd':
            cells=[(int(c['first_sector']),int(c['last_sector'])) for c in t.get('cell',[]) if 'first_sector' in c and 'last_sector' in c]
            t['size_bytes']=ranges_size(cells)*2048
            signature=(t.get('vts'),tuple(cells)) if cells else ('title',t['title'])
        elif kind=='bluray':
            clips=[(c['clip'],c['in_ticks'],c['out_ticks']) for c in t.get('clips',[])]
            signature=tuple(clips) or ('title',t['title'])
            unique=sum(b-a for _,a,b in set(clips))
            total=sum(b-a for _,a,b in clips)
            if len(clips)>=10 and unique*4<total:
                t.update(hidden=True,hidden_reason='repeated-clip-loop')
        else:
            signature=('title',t['title'])
        if signature in seen:
            t.update(hidden=True,hidden_reason='duplicate-title')
        seen.add(signature)
        if not t['hidden']:
            eligible.append(t)
    if eligible and kind in ('dvd','bluray'):
        metric='size_bytes' if kind=='dvd' and all(t.get('size_bytes',0)>0 for t in eligible) else 'duration_ms'
        largest=max(t.get(metric,0) for t in eligible)
        for t in eligible:
            if t.get(metric,0)*10<largest*7:
                t.update(hidden=True,hidden_reason='smaller-title')
        if kind=='bluray':
            # A single raw feature clip is not another film beside its complete playlist.
            for t in eligible:
                clips={(c['clip'],c['in_ticks'],c['out_ticks']) for c in t.get('clips',[])}
                if not t['hidden'] and clips and any(not other['hidden'] and clips < {(c['clip'],c['in_ticks'],c['out_ticks']) for c in other.get('clips',[])} for other in eligible):
                    t.update(hidden=True,hidden_reason='partial-playlist')
        visible=[t for t in eligible if not t['hidden']]
        if visible:
            max(visible,key=lambda t:t.get(metric,0))['recommended']=True
    data['presentation_version']=VERSION
    return data


def presented(data,kind):
    classify(data,kind)
    return dict(data,titles=[t for t in data.get('titles',[]) if not t.get('hidden')])


def rebuild(store):
    """Idempotent persisted backfill, bounded transactions, no tracker requests."""
    counts={}
    for table in ('dvd_catalog','media_catalog','source_files'):
        last=0; changed=0
        while True:
            with store.connect() as db:
                rows=db.execute(f'''SELECT c.rowid AS row_id,c.*,r.data AS release_data FROM {table} c
                    JOIN releases r ON r.id=c.release WHERE c.rowid>? ORDER BY c.rowid LIMIT 250''',(last,)).fetchall()
                if not rows:
                    break
                for row in rows:
                    last=row['row_id']; data=json.loads(row['data']); release=json.loads(row['release_data'])
                    if table=='source_files':
                        data['supplemental']=supplemental(release,data['name'])
                    else:
                        job=db.execute(f"SELECT * FROM {'dvd_jobs' if table=='dvd_catalog' else 'media_jobs'} WHERE release=? AND disc=?",(row['release'],row['disc'])).fetchone()
                        kind='dvd' if table=='dvd_catalog' else job['kind'] if job else 'bluray'
                        classify(data,kind)
                        data['supplemental']=supplemental(release,job['root'] if job else '')
                    if data!=json.loads(row['data']):
                        db.execute(f'UPDATE {table} SET data=? WHERE rowid=?',(json.dumps(data),last))
                        db.execute('INSERT INTO source_versions VALUES (?,1) ON CONFLICT(release) DO UPDATE SET revision=revision+1',(row['release'],))
                        changed+=1
            # Each batch commits before reading another; ingestion can continue.
        counts[table]=changed
    return counts
