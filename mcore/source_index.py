"""Durable metadata-only indexing. No payload is requested by this worker."""
import asyncio
import json
import logging
import time
from . import episodes, tracker_control, manifests
from .jackett_gate import Deferred
from .priority import user_work, background_work
from .arrivals import DAY


class SourceIndex:
    def __init__(self, store, catalog, torrents, start, concurrency=1024, preparation_concurrency=2):
        self.store, self.catalog, self.torrents, self.start = store, catalog, torrents, start
        self.concurrency = concurrency
        self.preparation_concurrency = min(concurrency,preparation_concurrency)
        self.requested = {}
        self.magnet_cursor = ''
        self.preparation_turns = {}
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

    def _frontier(self, now, requested):
        with self.store.connect() as db:
            row = db.execute("SELECT value FROM sync_state WHERE key='source-provider-backoff'").fetchone()
            backoff = {p:v for p,v in (json.loads(row['value']) if row else {}).items() if v['until']>now}
            # Start with the small prepared set, not every unfinished job.
            prepared = db.execute('''SELECT j.*,p.torrent AS prepared_torrent
                FROM source_prepared p CROSS JOIN source_index_jobs j ON j.release=p.release
                WHERE j.completed=0 AND j.due<=? ORDER BY j.due''',(now,)).fetchall()
            candidates = {r['release']:r for r in prepared[:max(128,self.concurrency+self.preparation_concurrency)]}
            for provider in self.providers or [None]:
                if provider in backoff:
                    continue
                condition = " AND substr(j.release,1,instr(j.release,':')-1)=? AND j.attempts=0" if provider else ''
                index = ' INDEXED BY source_provider_due' if provider else ''
                if provider:
                    for r in db.execute('''SELECT j.*,NULL AS prepared_torrent FROM source_index_jobs j
                            INDEXED BY source_retry_due WHERE j.completed=0 AND j.attempts>0 AND j.due<=?
                            AND substr(j.release,1,instr(j.release,':')-1)=?
                            AND NOT EXISTS (SELECT 1 FROM source_prepared p WHERE p.release=j.release)
                            ORDER BY j.due LIMIT 8''',(now,provider)):
                        candidates[r['release']] = r
                for r in db.execute('SELECT j.*,NULL AS prepared_torrent FROM source_index_jobs j' + index +
                        ' WHERE j.completed=0 AND j.due<=?' + condition + '''
                        AND NOT EXISTS (SELECT 1 FROM source_prepared p WHERE p.release=j.release)
                        ORDER BY j.due LIMIT 128''',(now,provider) if provider else (now,)):
                    candidates[r['release']] = r
                if provider and self.preparation_turns.get(provider,0)%4==1:
                    for r in db.execute('''SELECT j.*,NULL AS prepared_torrent,1 AS fresh FROM
                            (SELECT release FROM fresh_releases WHERE provider=? AND discovered>?
                             ORDER BY discovered DESC LIMIT 256) f
                            CROSS JOIN source_index_jobs j ON j.release=f.release
                            WHERE j.completed=0 AND j.attempts=0 AND j.due<=?
                            AND NOT EXISTS (SELECT 1 FROM source_prepared p WHERE p.release=j.release)
                            LIMIT 8''',(provider,now-DAY,now)):
                        candidates[r['release']] = r
            if requested:
                for r in db.execute('SELECT j.*,p.torrent AS prepared_torrent FROM source_index_jobs j LEFT JOIN source_prepared p ON p.release=j.release WHERE j.completed=0 AND j.due<=? AND j.release IN ('+','.join('?' for _ in requested)+')', (now,*requested)):
                    candidates[r['release']] = r
            return backoff, len(prepared), list(candidates.values())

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
                requested = [rid for rid, value in self.requested.items() if value[0] > now-300]
                source_backoff, prepared_count, rows = await asyncio.to_thread(self._frontier,now,requested)
                if tracker_control.paused():
                    continue
                def priority(row):
                    requested, seeds = self.requested.get(row['release'], (0, 0))
                    provider = row['release'].partition(':')[0]
                    retry = self.preparation_turns.get(provider,0)%4==3
                    other_lane = not row['prepared_torrent'] and bool(row['attempts'])!=retry
                    return (requested <= now-300, -seeds if requested > now-300 else 0, other_lane,
                            'fresh' not in row.keys(), row['due'])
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
                            self.preparation_turns[provider] = self.preparation_turns.get(provider,0)+1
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

    def _known_page(self, cursor, fresh=()):
        with self.store.connect() as db:
            ready = db.execute('''SELECT count(*) FROM source_prepared p CROSS JOIN source_index_jobs j
                ON j.release=p.release WHERE j.completed=0 AND j.due<=?''',(time.time(),)).fetchone()[0]
            capacity = min(32, max(0, self.concurrency-ready))
            if not capacity: return 0, [], cursor
            # Use newly discovered magnets on the next pass, rather than waiting
            # for a full catalog sweep. Always re-read identity and retry deadlines.
            recent = []
            if fresh:
                recent = db.execute('''SELECT j.*,r.data FROM json_each(?) h
                    CROSS JOIN releases r ON r.id=h.value CROSS JOIN source_index_jobs j ON j.release=r.id
                    LEFT JOIN source_prepared p ON p.release=j.release
                    WHERE j.completed=0 AND j.due<=? AND p.release IS NULL
                    AND substr(json_extract(r.data,'$.magnet'),1,7)='magnet:' LIMIT ?''',
                    (json.dumps(fresh),time.time(),capacity//2)).fetchall()
            # Page the partial index itself, even when every magnet is already indexed.
            page = db.execute('''SELECT id FROM releases INDEXED BY releases_magnet_ready
                WHERE id>? AND substr(json_extract(data,'$.magnet'),1,7)='magnet:'
                ORDER BY id LIMIT 512''',(cursor,)).fetchall()
            if not page: return capacity, recent, ''
            rows = db.execute('''SELECT j.*,r.data FROM releases r INDEXED BY releases_magnet_ready
                CROSS JOIN source_index_jobs j ON r.id=j.release LEFT JOIN source_prepared p ON p.release=j.release
                WHERE r.id>? AND r.id<=? AND j.completed=0 AND j.due<=? AND p.release IS NULL
                AND substr(json_extract(r.data,'$.magnet'),1,7)='magnet:' ORDER BY r.id LIMIT ?''',
                (cursor,page[-1][0],time.time(),capacity+self.preparation_concurrency)).fetchall()
            ids={r['release'] for r in recent}
            return capacity, recent+[r for r in rows if r['release'] not in ids], page[-1][0] if len(page)==512 else ''

    async def prepare_known(self, busy):
        """Feed saved magnets directly; slow website lookups cannot hide them."""
        hints=getattr(self.catalog,'fresh_magnets',None)
        fresh=list(dict.fromkeys(hints.popleft() for _ in range(min(16,len(hints))))) if hints else []
        capacity, rows, cursor = await asyncio.to_thread(self._known_page,self.magnet_cursor,fresh)
        self.magnet_cursor = cursor
        count = 0
        for row in rows:
            if tracker_control.paused(): break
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
            if count >= capacity:
                self.magnet_cursor = row['release']
                break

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
