"""Read-only supporting evidence for the guest-stack observation."""
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

rows=[json.loads(line) for line in Path(sys.argv[1]).read_text().splitlines()]
minutes=[r for r in rows if r['event']=='minute']
runtime=[r for r in rows if 'worker' in r]
for r in (minutes[0],minutes[-1]):
    print('ENDPOINT',datetime.fromtimestamp(r['time'],timezone.utc).isoformat(),json.dumps({k:r[k] for k in ('source_supply','video_sources')}))
    print('QUEUES',json.dumps({k:r['queues'][k] for k in ('sources','sync','errors')}))
print('USER_WAITER_SAMPLES',sum(bool(r['user_waiters']) for r in runtime))
print('MEMORY_KIB',min(int(r['torrents']['memory'].split()[1]) for r in runtime),max(int(r['torrents']['memory'].split()[1]) for r in runtime))
for r in minutes:
    print('SUPPLY',r['tick'],r['worker']['active'],r['worker']['prepared_ready'],r['torrents']['metadata_with_peers'])
for r in runtime:
    for a in r['admission']:
        if a['reason']: print('BACKOFF',r['tick'],json.dumps(a))
print('LAST_MINUTE_SYNC_SUM',json.dumps({p:{kind:sum(s['successful'] for r in minutes[1:] for s in r['queues']['last_minute_sync'] if s['provider']==p and s['kind']==kind) for kind in ('archive','detail','screenshots','search')} for p in ('rutracker','kinozal')}))
