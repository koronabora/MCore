"""Ten-minute read-only observation, durable minute and ten-second samples."""
import json
from pathlib import Path
import runpy
import sqlite3
import subprocess
import time
import httpx

snapshot=runpy.run_path(str(Path(__file__).with_name('measure-queues.py')))['snapshot']
started=time.time()
output=Path('/var/lib/mcore')/('queue-observation-'+str(int(started))+'.jsonl')

def emit(row):
    line=json.dumps(row,ensure_ascii=False)
    with output.open('a') as stream: stream.write(line+'\n')
    print(line,flush=True)

emit({'event':'start','time':started,'duration_seconds':600,'output':str(output)})
clock=time.monotonic()
with httpx.Client(timeout=3,trust_env=False) as client:
    for tick in range(61):
        remaining=clock+tick*10-time.monotonic()
        if remaining>0: time.sleep(remaining)
        row={'event':'minute' if tick%6==0 else 'runtime','time':time.time(),'tick':tick}
        if tick%6==0:
            row['queues']=snapshot(emit=False)
            with sqlite3.connect('file:/var/lib/mcore/mcore.db?mode=ro',uri=True) as db:
                db.row_factory=sqlite3.Row
                row['source_supply']=[dict(r) for r in db.execute('''SELECT substr(j.release,1,instr(j.release,':')-1) provider,
                    count(*) pending,sum(coalesce(json_extract(r.data,'$.magnet'),'')<>'') with_magnet,
                    sum(coalesce(json_extract(r.data,'$.download'),'')<>'') with_download,
                    sum(j.due<=? AND coalesce(json_extract(r.data,'$.magnet'),'')<>'') magnet_due
                    FROM source_index_jobs j JOIN releases r ON r.id=j.release WHERE j.completed=0 GROUP BY provider''',(time.time(),))]
                row['video_sources']=[dict(r) for r in db.execute('''SELECT substr(release,1,instr(release,':')-1) provider,
                    count(DISTINCT release) releases,count(*) files FROM source_files GROUP BY provider''')]
                row['resolution_checkpoints']=dict(db.execute('''SELECT count(*) total,
                    sum(json_extract(data,'$.searched') IS NOT NULL) searched,
                    sum(json_extract(data,'$.detail_checked')=1) detail_checked,
                    sum(json_array_length(json_extract(data,'$.bad_links'))>0) broken_link_records
                    FROM source_resolution''').fetchone())
        for key,name in (('worker','source-index-stats.json'),('torrents','torrent-stats.json')):
            try:
                data=json.loads((Path('/var/lib/mcore')/name).read_text())
                if key=='torrents':
                    rows=data['torrents']; metadata=[r for r in rows if r.get('metadata_only')]
                    data={'updated':data['updated'],'pid':data['pid'],'total':len(rows),'metadata':len(metadata),
                        'metadata_with_peers':sum(bool(r.get('peers')) for r in metadata),
                        'metadata_peers':sum(r.get('peers') or 0 for r in metadata)}
                    pid=data['pid']
                    data['fds']=len(list(Path(f'/proc/{pid}/fd').iterdir()))
                    data['memory']=next((s for s in Path(f'/proc/{pid}/status').read_text().splitlines() if s.startswith('VmRSS:')),'')
                row[key]=data
            except Exception as error: row[key]={'error':type(error).__name__}
        row['gates']={}
        for provider,port in (('rutracker',8193),('kinozal',8195),('rutracker_guest',8197)):
            try: row['gates'][provider]=client.get(f'http://172.18.0.1:{port}/health').json()
            except Exception as error: row['gates'][provider]={'error':type(error).__name__}
        with sqlite3.connect('file:/var/lib/mcore/jackett-admission.db?mode=ro',uri=True) as db:
            db.row_factory=sqlite3.Row
            row['admission']=[dict(r) for r in db.execute('SELECT provider,failures,reason,max(0,due-?) retry_seconds,lease>? busy FROM admission',(time.time(),time.time()))]
            row['user_waiters']=[dict(r) for r in db.execute('SELECT provider,count(*) pending FROM user_waiters WHERE expires>? GROUP BY provider',(time.time(),))]
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='background_waiters'").fetchone():
                row['background_waiters']=[dict(r) for r in db.execute('SELECT provider,lane,count(*) pending FROM background_waiters WHERE expires>? GROUP BY provider,lane',(time.time(),))]
                row['background_admissions']=[dict(r) for r in db.execute('SELECT * FROM background_admissions')]
            row['access']=[dict(r) for r in db.execute('SELECT provider,status,results,?-checked age_seconds FROM observations',(time.time(),))]
        row['supervisors']={}
        for name in ('catalog','source-index'):
            try: row['supervisors'][name]=json.loads(Path('/var/lib/mcore','worker-'+name+'.json').read_text())
            except Exception as error: row['supervisors'][name]={'error':type(error).__name__}
        emit(row)
emit({'event':'end','time':time.time(),'elapsed':time.time()-started,'output':str(output)})
