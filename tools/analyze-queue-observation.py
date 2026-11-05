import json
from pathlib import Path
import statistics
import sys

path=Path(sys.argv[1])
rows=[json.loads(line) for line in path.read_text().splitlines() if line.strip()]
minutes=[r for r in rows if r['event']=='minute']
runtime=[r for r in rows if 'worker' in r]
def totals(row,table,field):
    return sum((r.get(field) or 0) for r in row['queues'][table] if r.get('provider') in ('rutracker','kinozal'))
def archive(row,field):
    return sum(r.get(field) or 0 for r in row['queues']['sync'] if r['kind']=='archive' and r['provider'] in ('rutracker','kinozal'))
def window(first,last):
    duration=(last['time']-first['time'])/60
    known=totals(last,'sources','total'); inventory=totals(last,'inventory','total')
    new=totals(last,'sources','total')-totals(first,'sources','total')
    inv=inventory-totals(first,'inventory','total')
    pages=archive(last,'visited')-archive(first,'visited')
    per_provider={}
    for provider in ('rutracker','kinozal'):
        def count(row,table,field,kind=None):
            return sum(r.get(field) or 0 for r in row['queues'][table]
                       if r.get('provider')==provider and (kind is None or r.get('kind')==kind))
        new_provider=count(last,'sources','total')-count(first,'sources','total')
        inv_provider=count(last,'inventory','total')-count(first,'inventory','total')
        pages_provider=count(last,'sync','visited','archive')-count(first,'sync','visited','archive')
        per_provider[provider]=dict(new_releases=new_provider,new_inventories=inv_provider,new_archive_pages=pages_provider,
            releases_per_min=new_provider/duration,inventories_per_min=inv_provider/duration,pages_per_min=pages_provider/duration,
            inventory_pending=count(last,'sources','total')-count(last,'inventory','total'))
    return dict(minutes=round(duration,3),new_releases=new,new_inventories=inv,new_archive_pages=pages,providers=per_provider,
        releases_per_min=round(new/duration,3),inventories_per_min=round(inv/duration,3),pages_per_min=round(pages/duration,3),
        known_releases=known,stored_inventories=inventory,known_inventory_backlog=known-inventory,
        known_inventory_hours=(known-inventory)/(inv/duration)/60 if inv>0 else None,
        discovered_page_backlog=archive(last,'total')-archive(last,'visited'),
        discovered_page_hours=(archive(last,'total')-archive(last,'visited'))/(pages/duration)/60 if pages>0 else None)
def distribution(values):
    return dict(min=min(values),median=statistics.median(values),mean=round(statistics.mean(values),2),max=max(values)) if values else {}
result={'file':str(path),'full_window':window(minutes[0],minutes[-1]),
    'minute_rates':[window(a,b) for a,b in zip(minutes,minutes[1:])],
    'changes':[r for r in rows if r['event'].startswith('change')],
    'worker_active':distribution([r['worker']['active'] for r in runtime if 'active' in r.get('worker',{})]),
    'metadata_handles':distribution([r['torrents']['metadata'] for r in runtime if 'metadata' in r.get('torrents',{})]),
    'metadata_with_peers':distribution([r['torrents']['metadata_with_peers'] for r in runtime if 'metadata_with_peers' in r.get('torrents',{})]),
    'fds':distribution([r['torrents']['fds'] for r in runtime if 'fds' in r.get('torrents',{})]),
    'stale_worker_samples':sum(r['time']-r.get('worker',{}).get('updated',r['time'])>20 for r in runtime),
    'last':minutes[-1]}
changes=[r for r in rows if r['event']=='change_end']
if changes:
    post=[r for r in minutes if r['time']>changes[-1]['time']]
    pre=[r for r in minutes if r['time']<next(r['time'] for r in rows if r['event']=='change_start')]
    if len(post)>1: result['post_change']=window(post[0],post[-1])
    if len(pre)>1: result['pre_change']=window(pre[0],pre[-1])
result['gates']={}
for provider in ('rutracker','kinozal','rutracker_guest'):
    states=[r['gates'][provider] for r in runtime if provider in r.get('gates',{})]
    result['gates'][provider]=dict(samples=len(states),busy=sum(bool(s.get('busy')) for s in states),
        failure_backoff=sum(bool(s.get('failures')) for s in states),
         max_failures=max((s.get('failures',0) for s in states),default=0))
result['admission']={}
for provider in ('rutracker','kinozal'):
    states=[s for r in runtime for s in r.get('admission',[]) if s['provider']==provider]
    result['admission'][provider]={'samples':len(states),'busy':sum(bool(s['busy']) for s in states),
        'backoff_samples':sum(s['retry_seconds']>0 and bool(s['reason']) for s in states),
        'reasons':sorted({s['reason'] for s in states if s['reason']})}
result['supervisor_failures']={name:max((r.get('supervisors',{}).get(name,{}).get('failures',0) for r in runtime),default=0) for name in ('catalog','source-index')}
result['pid_changes']=len({r['torrents']['pid'] for r in runtime if 'pid' in r.get('torrents',{})})-1
result['checkpoints']={'first':minutes[0].get('resolution_checkpoints'),'last':minutes[-1].get('resolution_checkpoints')}
result['source_stage_deltas']={}
first=minutes[0]['queues'].get('source_worker',{}).get('source_metrics',{})
last=minutes[-1]['queues'].get('source_worker',{}).get('source_metrics',{})
for provider,stages in last.items():
    result['source_stage_deltas'][provider]={stage:{key:value-first.get(provider,{}).get(stage,{}).get(key,0) for key,value in metrics.items()} for stage,metrics in stages.items()}
before={(r['provider'],r['lane']):r['admitted'] for r in minutes[0].get('background_admissions',[])}
result['background_admission_deltas']=[dict(provider=r['provider'],lane=r['lane'],
    admitted=r['admitted']-before.get((r['provider'],r['lane']),0)) for r in minutes[-1].get('background_admissions',[])]
if '--compact' in sys.argv:
    result.pop('last')
    result['minute_rates']=[{k:r[k] for k in ('new_releases','new_inventories','new_archive_pages')} for r in result['minute_rates']]
print(json.dumps(result,ensure_ascii=False,indent=2))
