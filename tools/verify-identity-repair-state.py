"""Read-only post-repair inventory of applied operations, aliases and history."""
import json
import sqlite3
import sys
from collections import defaultdict


db=sqlite3.connect('file:'+sys.argv[1]+'?mode=ro',uri=True)
db.row_factory=sqlite3.Row
operations=[json.loads(r[0]) for r in db.execute('SELECT data FROM identity_repairs')]
owners={}; aliases=defaultdict(set)
for rid,mid,raw in db.execute("SELECT id,movie,json_extract(data,'$.movie_aliases') FROM releases"):
    owners[rid]=mid
    for alias in json.loads(raw or '[]'): aliases[alias].add(mid)
active=set(owners.values())
retired={r[0] for r in db.execute('SELECT alias FROM retired_movie_aliases')}
affected={rid for op in operations for rid in op['expected']}
old_movies={mid for op in operations for mid in op['movies']}
missing=sorted(affected-set(owners))
alias_issues=[]
for op in operations:
    if op['stage']!='merge': continue
    current={owners[rid] for rid in op['expected'] if rid in owners}
    for mid in op['movies']:
        resolved={mid} if mid in active else aliases[mid] if mid not in retired else set()
        if len(resolved)!=1 or resolved!=current:
            alias_issues.append(dict(old=mid,current=sorted(current),resolved=sorted(resolved)))
backup=sqlite3.connect('file:'+sys.argv[2]+'?mode=ro',uri=True)
backup.row_factory=sqlite3.Row
history={}
for table in ('history','episode_history','dvd_history','media_history'):
    retained={json.dumps(dict(r),sort_keys=True) for r in db.execute('SELECT * FROM '+table)}
    for archive in ('identity_history_archive','identity_repair_archive'):
        retained.update(json.dumps(json.loads(r[0]),sort_keys=True) for r in db.execute('SELECT data FROM '+archive+' WHERE kind=?',(table,)))
    original=[dict(r) for r in backup.execute('SELECT * FROM '+table) if r['movie'] in old_movies]
    history[table]=dict(affected_before=len(original),retained_or_archived=sum(json.dumps(r,sort_keys=True) in retained for r in original))
result=dict(operations=len(operations),splits=sum(o['stage']=='split' for o in operations),
    merges=sum(o['stage']=='merge' for o in operations),affected_releases=len(affected),missing_releases=missing,
    split_additional_cards=sum(len(set(o['targets'].values()))-len(o['movies']) for o in operations if o['stage']=='split'),
    merge_removed_cards=sum(len(o['movies'])-1 for o in operations if o['stage']=='merge'),
    merge_alias_issues=alias_issues,history=history,
    source_files=db.execute('SELECT count(*) FROM source_files').fetchone()[0],
    manifests=db.execute('SELECT count(*) FROM torrent_manifests').fetchone()[0])
print(json.dumps(result,ensure_ascii=False,indent=2))
assert not missing
assert not alias_issues
assert all(r['affected_before']==r['retained_or_archived'] for r in history.values())
