"""Durable metadata-only indexing. No payload is requested by this worker."""
import asyncio
import json
import logging
import time
from . import episodes, tracker_control, manifests
from .jackett_gate import Deferred
from .priority import user_work, background_work


class SourceIndex:
    def __init__(self, store, catalog, torrents, start, concurrency=1024, preparation_concurrency=2):
        self.store, self.catalog, self.torrents, self.start = store, catalog, torrents, start
        self.concurrency = concurrency
        self.preparation_concurrency = min(concurrency,preparation_concurrency)
        self.requested = {}
        self.providers = getattr(catalog, 'config', {}).get('providers', [])

    def schedule(self, releases):
        now = time.time()
        self.requested = {rid: value for rid, value in self.requested.items() if value[0] > now-300}
        with self.store.connect() as db:
            for release in releases:
                previous = self.requested.get(release['id'], (0, 0))[0]
                self.requested[release['id']] = (now, release.get('seeds', 0) or 0)
                db.execute('INSERT OR IGNORE INTO source_index_jobs(release,due) VALUES (?,?)', (release['id'], now))
                if previous <= now-300:
                    row = db.execute('SELECT * FROM source_index_jobs WHERE release=?', (release['id'],)).fetchone()
                    delay = min(86400, 300*2**min(max(0, row['attempts']-1), 9))
                    if not row['completed'] and row['attempts'] and row['due']-delay <= now-300:
                        db.execute('UPDATE source_index_jobs SET due=min(due,?) WHERE release=?', (now, release['id']))

    async def run(self):
        active, preparing = {}, {}
        local_scan = 0
        reported = 0
        try:
            while True:
                if tracker_control.paused():
                    if active or preparing:
                        for tasks in (active,preparing):
                            for rid,task in list(tasks.items()):
                                if task.done():
                                    del tasks[rid]; task.result()
                    await asyncio.sleep(1)
                    continue
                now = time.time()
                if now-local_scan >= 1 and hasattr(self.torrents, 'add'):
                    await self.prepare_known(set(active)|set(preparing))
                    local_scan = now
                with self.store.connect() as db:
                    backoff_row=db.execute("SELECT value FROM sync_state WHERE key='source-provider-backoff'").fetchone()
                    source_backoff={p:v for p,v in (json.loads(backoff_row['value']) if backoff_row else {}).items() if v['until']>now}
                    prepared_count=db.execute('''SELECT count(*) FROM source_prepared p CROSS JOIN source_index_jobs j
                        ON j.release=p.release WHERE j.completed=0 AND j.due<=?''',(now,)).fetchone()[0]
                    candidates = {}
                    # Separate bounded frontiers prevent a large peer-wait queue
                    # from hiding unprepared releases (and vice versa).
                    for ready in (True,False):
                        for provider in ([None] if ready or not self.providers else self.providers):
                            bounds = ' AND j.release>=? AND j.release<?' if provider else ''
                            params = (now,int(ready),*((provider+':',provider+';') if provider else ()),
                                      max(128,self.concurrency+self.preparation_concurrency) if ready else 128)
                            for r in db.execute('''SELECT j.*,p.torrent AS prepared_torrent FROM source_index_jobs j
                                LEFT JOIN source_prepared p ON p.release=j.release WHERE j.completed=0 AND j.due<=?
                                AND (p.release IS NOT NULL)=?'''+bounds+' ORDER BY j.due LIMIT ?',params):
                                candidates[r['release']]=r
                    requested = [rid for rid, value in self.requested.items() if value[0] > now-300]
                    if requested:
                        for row in db.execute('SELECT j.*,p.torrent AS prepared_torrent FROM source_index_jobs j LEFT JOIN source_prepared p ON p.release=j.release WHERE j.completed=0 AND j.due<=? AND j.release IN ('+','.join('?' for _ in requested)+')', (now,*requested)):
                            candidates[row['release']] = row
                    rows = list(candidates.values())
                def priority(row):
                    requested, seeds = self.requested.get(row['release'], (0, 0))
                    return (requested <= now-300, -seeds if requested > now-300 else 0, row['due'])
                waiting_providers = {row['release'].split(':',1)[0] for row in rows if not row['prepared_torrent']}
                for row in sorted(rows, key=priority):
                    if row['release'] in active or row['release'] in preparing:
                        continue
                    if not row['prepared_torrent']:
                        provider = row['release'].split(':',1)[0]
                        if provider in source_backoff:
                            continue
                        per_provider = max(1, (self.preparation_concurrency+len(waiting_providers)-1)//max(1,len(waiting_providers)))
                        if self.providers and sum(rid.split(':',1)[0]==provider for rid in preparing) >= per_provider:
                            continue
                        if len(preparing)<self.preparation_concurrency and prepared_count+len(preparing)<self.concurrency+self.preparation_concurrency:
                            with user_work(self.requested.get(row['release'], (0, 0))[0] > now-300):
                                preparing[row['release']]=asyncio.create_task(self.prepare(dict(row)))
                        continue
                    foreground = self.requested.get(row['release'], (0, 0))[0] > now-300
                    slots = self.concurrency if foreground else max(1, self.concurrency-1)
                    if len(active) >= slots:
                        continue
                    if row['release'] not in active:
                        active[row['release']] = asyncio.create_task(self.index(dict(row)))
                tasks={**active,**preparing}
                if now-reported >= 5:
                    from .telemetry import write_snapshot
                    write_snapshot(self.store.path.parent/'source-index-stats.json',
                        dict(updated=now,active=len(active),preparing=len(preparing),prepared_ready=prepared_count,
                             limit=self.concurrency, source_metrics=getattr(self.catalog,'source_metrics',{}),
                             source_backoff=source_backoff,
                             preparing_by_provider={p:sum(rid.startswith(p+':') for rid in preparing) for p in self.providers},
                             active_by_provider={p:sum(rid.startswith(p+':') for rid in active) for p in self.providers}))
                    reported = now
                if tasks:
                    # Refill each free slot immediately; one slow peer must not hold a batch.
                    done, _ = await asyncio.wait(tasks.values(), timeout=1, return_when=asyncio.FIRST_COMPLETED)
                    for pool in (active,preparing):
                        for rid, task in list(pool.items()):
                            if task in done:
                                del pool[rid]; task.result()
                else:
                    await asyncio.sleep(1)
        except Exception:
            logging.getLogger(__name__).exception('Source index worker failed')
            raise
        finally:
            for task in (*active.values(),*preparing.values()):
                task.cancel()
            await asyncio.gather(*active.values(),*preparing.values(), return_exceptions=True)

    def failed(self,job,error):
        with self.store.connect() as db:
            if isinstance(error, (tracker_control.TrackerPaused, Deferred)) or tracker_control.paused():
                db.execute('UPDATE source_index_jobs SET due=? WHERE release=?',(time.time()+getattr(error,'seconds',1),job['release']))
            else:
                db.execute('UPDATE source_index_jobs SET attempts=attempts+1,due=?,error=? WHERE release=?',
                    (time.time()+min(86400,300*2**min(job['attempts'],9)),str(error)[:200] or type(error).__name__,job['release']))

    async def prepare_known(self, busy):
        """Feed saved magnets directly; slow website lookups cannot hide them."""
        with self.store.connect() as db:
            ready = db.execute('''SELECT count(*) FROM source_prepared p CROSS JOIN source_index_jobs j
                ON j.release=p.release WHERE j.completed=0 AND j.due<=?''',(time.time(),)).fetchone()[0]
            capacity = min(32, max(0, self.concurrency-ready))
            if not capacity: return
            rows = db.execute('''SELECT j.*,r.data FROM releases r INDEXED BY releases_magnet_ready
                JOIN source_index_jobs j ON r.id=j.release LEFT JOIN source_prepared p ON p.release=j.release
                WHERE j.completed=0 AND j.due<=? AND p.release IS NULL
                AND substr(json_extract(r.data,'$.magnet'),1,7)='magnet:' LIMIT ?''',
                (time.time(),capacity+self.preparation_concurrency)).fetchall()
        count = 0
        for row in rows:
            if row['release'] in busy: continue
            key = None
            try:
                magnet = json.loads(row['data'])['magnet']
                key = await self.torrents.add(magnet, metadata_only=True)
                with self.store.connect() as db:
                    db.execute('INSERT OR REPLACE INTO source_prepared VALUES (?,?,?)',
                               (row['release'],key,time.time()))
            except Exception as error:
                self.failed(dict(row),error)
            finally:
                if key: self.torrents.release_metadata(key)
            count += 1
            if count >= capacity: break

    async def prepare(self,job):
        """Only this stage may use start/Jackett; existing shared gates still apply."""
        key=None
        try:
            with background_work('source'):
                key=await asyncio.wait_for(self.start(job['release']),timeout=90)
            with self.store.connect() as db:
                db.execute('INSERT OR REPLACE INTO source_prepared VALUES (?,?,?)',(job['release'],key,time.time()))
        except Exception as error:
            self.failed(job,error)
        finally:
            if key and hasattr(self.torrents,'release_metadata'):
                self.torrents.release_metadata(key)

    async def index(self, job):
        rid = job['release']
        key = None
        try:
            # Include tracker/download waits in a bounded per-release budget.
            key=job.get('prepared_torrent')
            if not key:
                key = await asyncio.wait_for(self.start(rid), timeout=90)
            elif hasattr(self.torrents,'handles') and key not in self.torrents.handles:
                # Restart/eviction recovery is local-only. Never call Jackett from
                # the peer stage, even if the website is unavailable.
                restored=await self.torrents.restore_cached(key,metadata_only=True)
                if not restored:
                    with self.store.connect() as db:
                        saved=db.execute('SELECT magnet FROM torrents WHERE id=?',(key,)).fetchone()
                    if not saved or not saved['magnet']:
                        with self.store.connect() as db:
                            db.execute('DELETE FROM source_prepared WHERE release=?',(rid,))
                        raise ValueError('Prepared torrent source unavailable')
                    restored=await self.torrents.add(saved['magnet'],metadata_only=True)
                if restored!=key:
                    raise ValueError('Prepared torrent identity changed')
            deadline = time.monotonic()+60
            while time.monotonic() < deadline:
                files = self.torrents.files(key)
                manifest = self.torrents.manifest(key) if hasattr(self.torrents, 'manifest') else None
                if manifest is not None or files:
                    manifests.save(self.store, rid, key, manifest)
                    episodes.register(self.store, self.catalog.release(rid), key, files)
                    with self.store.connect() as db:
                        db.execute('UPDATE source_index_jobs SET completed=?,attempts=0,error=? WHERE release=?', (time.time(), '', rid))
                        db.execute('DELETE FROM source_prepared WHERE release=?',(rid,))
                    return
                await asyncio.sleep(1)
            raise TimeoutError('Метаданные пока недоступны от пиров')
        except Exception as error:
            self.failed(job,error)
        finally:
            if key and hasattr(self.torrents, 'release_metadata'):
                self.torrents.release_metadata(key)
