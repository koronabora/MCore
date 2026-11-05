import json
import sqlite3
import time
import sys
from pathlib import Path

def snapshot(emit=True):
    now=time.time()
    with sqlite3.connect('file:/var/lib/mcore/mcore.db?mode=ro',uri=True) as db:
        db.row_factory=sqlite3.Row
        result={'time':now,'paused':Path('/etc/mcore/jackett.pause').exists()}
        result['sources']=[dict(r) for r in db.execute('''SELECT substr(j.release,1,instr(j.release,':')-1) provider,
            count(*) total,sum(j.completed>0) completed,sum(j.completed=0 AND j.due<=?) ready,
            sum(j.completed=0 AND j.due>?) waiting,sum(j.completed=0 AND p.release IS NOT NULL) prepared,
            sum(j.completed=0 AND j.attempts>0) retrying FROM source_index_jobs j
            LEFT JOIN source_prepared p ON p.release=j.release GROUP BY provider''',(now,now))]
        result['sync']=[dict(r) for r in db.execute('''SELECT provider,kind,count(*) total,sum(completed>0) visited,
            sum(due<=?) ready,sum(attempts>0) retrying FROM sync_jobs GROUP BY provider,kind''',(now,))]
        result['errors']=[dict(r) for r in db.execute('''SELECT error,count(*) total FROM source_index_jobs
            WHERE completed=0 AND error<>'' GROUP BY error ORDER BY total DESC LIMIT 8''')]
        result['inventory']=[dict(r) for r in db.execute('''SELECT substr(release,1,instr(release,':')-1) provider,count(*) total FROM torrent_manifests GROUP BY provider''')]
        result['last_minute_sync']=[dict(r) for r in db.execute('''SELECT provider,kind,count(*) successful FROM sync_jobs
            WHERE completed>? GROUP BY provider,kind''',(now-60,))]
    telemetry=Path('/var/lib/mcore/torrent-stats.json')
    if telemetry.exists():
        data=json.loads(telemetry.read_text())
        rows=[r for r in data['torrents'] if r['metadata_only']]
        result['live_metadata']={'updated':data['updated'],'handles':len(rows),
            'with_peers':sum(bool(r.get('peers')) for r in rows),'peers':sum(r.get('peers') or 0 for r in rows)}
    source_stats=Path('/var/lib/mcore/source-index-stats.json')
    if source_stats.exists():
        result['source_worker']=json.loads(source_stats.read_text())
    if emit:
        print(json.dumps(result,ensure_ascii=False),flush=True)
    return result

if __name__ == '__main__':
    snapshot()
    if len(sys.argv)>1:
        time.sleep(int(sys.argv[1]))
        snapshot()
