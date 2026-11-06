"""Offline identity audit. Reads a SQLite snapshot; never modifies the catalog."""
import itertools
import json
from collections import Counter, defaultdict
from pathlib import Path
import sqlite3
import sys
import time

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from mcore.catalog import title_key
from mcore.identity import compatible, facts


def audit(path):
    started=time.monotonic()
    groups=defaultdict(list)
    counts=Counter()
    mismatches=[]
    with sqlite3.connect('file:'+str(path)+'?mode=ro',uri=True) as db:
        integrity=[r[0] for r in db.execute('PRAGMA quick_check')]
        for rid,mid,raw in db.execute('SELECT id,movie,data FROM releases'):
            data=json.loads(raw)
            if data.get('movie')!=mid or data.get('id')!=rid: mismatches.append(rid)
            item={k:data[k] for k in ('id','provider','source_id','title','release_title','series','year','external_ids') if k in data}
            item['external_ids']=item.get('external_ids') or {}
            groups[mid].append(item)
            counts[item['provider']]+=1
    reps={}
    indices=defaultdict(set)
    internal=[]
    details={}
    for mid,items in groups.items():
        unique={}
        names=set()
        ids=defaultdict(set)
        for item in items:
            f=facts(item)
            signature=(f['series'],f['year'],f['season'],tuple(sorted(f['aliases'])),tuple(sorted(f['foreign'])),f['event'],tuple(sorted(item['external_ids'].items())))
            unique.setdefault(signature,item)
            kind='series' if f['series'] else 'film'
            for name in f['aliases']|{title_key(item['title'])}:
                if name: indices[(kind,f['year'] if kind=='film' else '',name)].add(mid)
            for source,value in item['external_ids'].items():
                if value:
                    ids[source].add(value)
                    if source in ('imdb','kinopoisk'): indices[(kind,'id',source+':'+str(value))].add(mid)
            names.add(item['title'])
        reps[mid]=list(unique.values())
        bad=next(((a,b) for a,b in itertools.combinations(reps[mid],2) if not compatible(a,b)),None)
        conflicting_ids={k:sorted(v) for k,v in ids.items() if len(v)>1}
        if bad or conflicting_ids:
            internal.append(dict(movie=mid,titles=sorted(names),releases=len(items),
                incompatible_example=[a['id'] for a in bad] if bad else [],external_conflicts=conflicting_ids))
        details[mid]=dict(titles=sorted(names),releases=len(items))
    print('INDEXED',sum(counts.values()),'releases',len(groups),'cards',flush=True)
    pairs=set()
    for mids in indices.values():
        pairs.update(itertools.combinations(sorted(mids),2))
    del indices
    print('CANDIDATE_PAIRS',len(pairs),flush=True)
    duplicates=[]
    rejected=Counter()
    invalid={r['movie'] for r in internal}
    for left,right in sorted(pairs):
        if left in invalid or right in invalid:
            rejected['internally_conflicting_card']+=1
            continue
        a,b=reps[left],reps[right]
        identifiers=defaultdict(set)
        for item in a+b:
            for k,v in item['external_ids'].items():
                if v: identifiers[k].add(v)
        if any(len(v)>1 for v in identifiers.values()):
            rejected['external_id_conflict']+=1
            continue
        if not all(compatible(x,y) for x in a for y in b):
            rejected['title_year_season_conflict']+=1
            continue
        originals=set.intersection(*(facts(r)['foreign'] for r in a+b))
        shared_ids=set.intersection(*(set((k,str(v)) for k,v in r['external_ids'].items() if v and k in ('imdb','kinopoisk')) for r in a+b))
        duplicates.append(dict(left=left,right=right,originals=sorted(originals),shared_ids=sorted(shared_ids),
            evidence='shared_original_or_id' if originals or shared_ids else 'compatible_but_incomplete_identity'))
    adjacency=defaultdict(set)
    for pair in duplicates:
        a,b=pair['left'],pair['right']; adjacency[a].add(b); adjacency[b].add(a)
    components=[]
    visited=set()
    for root in sorted(adjacency):
        if root in visited: continue
        stack=[root]; members=set()
        while stack:
            mid=stack.pop()
            if mid in members: continue
            members.add(mid); stack.extend(adjacency[mid]-members)
        visited.update(members)
        clique=all(len(adjacency[mid]&members)==len(members)-1 for mid in members)
        related=[p for p in duplicates if p['left'] in members and p['right'] in members]
        components.append(dict(movies=sorted(members),complete_pairwise_compatibility=clique,
            strong_evidence=all(p['evidence']=='shared_original_or_id' for p in related),
            cards=[dict(id=mid,**details[mid]) for mid in sorted(members)]))
    return dict(snapshot=str(path),elapsed_seconds=round(time.monotonic()-started,2),integrity=integrity,
        releases=sum(counts.values()),providers=dict(counts),cards=len(groups),identity_column_mismatches=mismatches,
        candidate_pairs=len(pairs),rejected_pairs=dict(rejected),internal_conflicts=internal,
        compatible_duplicate_pairs=duplicates,duplicate_components=components,
        note='All release rows and candidate pairs checked. Candidates use exact normalized title aliases/year/type or external IDs; unrelated aliases and fuzzy-only duplicates require separate evidence.')


if __name__=='__main__':
    result=audit(Path(sys.argv[1]))
    Path(sys.argv[2]).write_text(json.dumps(result,ensure_ascii=False,indent=2))
    print(json.dumps({k:v for k,v in result.items() if k not in ('internal_conflicts','compatible_duplicate_pairs','duplicate_components')},ensure_ascii=False))
    print('INTERNAL_CONFLICTS',len(result['internal_conflicts']),'DUPLICATE_PAIRS',len(result['compatible_duplicate_pairs']),
          'COMPONENTS',len(result['duplicate_components']),'STRONG_CLIQUES',sum(c['strong_evidence'] and c['complete_pairwise_compatibility'] for c in result['duplicate_components']),flush=True)
