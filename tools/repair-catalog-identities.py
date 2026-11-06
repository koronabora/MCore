"""Prepare on a snapshot, then apply the identical plan in small live transactions."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import runpy
import shutil
import sqlite3
import sys
import time

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from mcore.identity_repair import plan, apply, initialize
from mcore.store import Store


def apply_operations(store,operations,pace=0):
    with store.connect() as db: initialize(db)
    counts=Counter()
    for i,op in enumerate(operations):
        began=time.monotonic()
        with store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            result=apply(db,op)
            if result!='applied': db.rollback()
        counts[result]+=1
        if (i+1)%100==0: print('PROGRESS',i+1,len(operations),dict(counts),flush=True)
        if pace: time.sleep(max(pace,(time.monotonic()-began)*2))
    return dict(counts)


def preserved(path):
    result={}
    with sqlite3.connect('file:'+str(path)+'?mode=ro',uri=True) as db:
        for table in ('source_files','torrent_manifests','source_index_jobs','source_prepared','dvd_catalog','media_catalog','torrents','users','sessions'):
            digest=hashlib.sha256()
            for row in db.execute(f'SELECT * FROM {table} ORDER BY 1,2'):
                digest.update(json.dumps(row,sort_keys=True).encode())
            result[table]=digest.hexdigest()
        digest=hashlib.sha256()
        for rid,raw in db.execute('SELECT id,data FROM releases ORDER BY id'):
            data=json.loads(raw)
            for k in ('movie','movie_aliases','title_aliases','identity_version'): data.pop(k,None)
            digest.update(json.dumps([rid,data],sort_keys=True).encode())
        result['release_payloads']=digest.hexdigest()
    return result


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('mode',choices=['prepare','apply'])
    parser.add_argument('directory',type=Path)
    parser.add_argument('--snapshot',type=Path)
    parser.add_argument('--report',type=Path)
    parser.add_argument('--live-directory',type=Path)
    args=parser.parse_args()
    root=args.directory
    if args.mode=='prepare':
        root.mkdir(mode=0o700)
        shutil.copy2(args.snapshot,root/'mcore.db')
        store=Store(root)
        before=preserved(store.path)
        audit=runpy.run_path(str(Path(__file__).with_name('audit-catalog-identities.py')))['audit']
        with store.connect() as db: splits=plan(db,json.loads(args.report.read_text()),'split')
        print('SPLIT_PLAN',len(splits),flush=True)
        split_result=apply_operations(store,splits)
        after_split=audit(store.path)
        (root/'after-split-audit.json').write_text(json.dumps(after_split,ensure_ascii=False))
        with store.connect() as db: merges=plan(db,after_split,'merge')
        print('MERGE_PLAN',len(merges),flush=True)
        merge_result=apply_operations(store,merges)
        after=audit(store.path)
        (root/'after-audit.json').write_text(json.dumps(after,ensure_ascii=False))
        assert before==preserved(store.path),'Protected data changed'
        result=dict(snapshot=str(args.snapshot),splits=splits,merges=merges,
                    validation=dict(split_result=split_result,merge_result=merge_result,preserved=before,
                    releases=after['releases'],cards=after['cards'],remaining_internal=len(after['internal_conflicts']),
                    remaining_candidates=len(after['duplicate_components'])))
        (root/'plan.json').write_text(json.dumps(result,ensure_ascii=False))
        print('VALIDATED',json.dumps(result['validation']),flush=True)
    else:
        prepared=json.loads((root/'plan.json').read_text())
        store=Store(args.live_directory)
        backup=root/('live-before-'+str(int(time.time()))+'.db')
        with sqlite3.connect(store.path) as source,sqlite3.connect(backup) as target:
            source.backup(target,pages=512,sleep=.05)
        print('LIVE_BACKUP',backup,flush=True)
        result={stage:apply_operations(store,prepared[stage],pace=.05) for stage in ('splits','merges')}
        (root/'live-result.json').write_text(json.dumps(result))
        print('LIVE_RESULT',json.dumps(result),flush=True)


if __name__=='__main__': main()
