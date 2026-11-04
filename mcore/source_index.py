"""Durable metadata-only indexing. No payload is requested by this worker."""
import asyncio
import time
from . import episodes, tracker_control, manifests
from .jackett_gate import Deferred


class SourceIndex:
    def __init__(self, store, catalog, torrents, start, concurrency=8):
        self.store, self.catalog, self.torrents, self.start = store, catalog, torrents, start
        self.concurrency = concurrency
        self.requested = {}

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
        active = {}
        try:
            while True:
                if tracker_control.paused():
                    if active:
                        done={rid:task for rid,task in active.items() if task.done()}
                        for rid,task in done.items():
                            del active[rid]
                            task.result()
                    await asyncio.sleep(1)
                    continue
                now = time.time()
                with self.store.connect() as db:
                    candidates = {r['release']: r for r in db.execute('SELECT * FROM source_index_jobs WHERE completed=0 AND due<=? ORDER BY due LIMIT 128', (now,))}
                    requested = [rid for rid, value in self.requested.items() if value[0] > now-300]
                    if requested:
                        for row in db.execute('SELECT * FROM source_index_jobs WHERE completed=0 AND due<=? AND release IN ('+','.join('?' for _ in requested)+')', (now,*requested)):
                            candidates[row['release']] = row
                    rows = list(candidates.values())
                def priority(row):
                    requested, seeds = self.requested.get(row['release'], (0, 0))
                    return (requested <= now-300, -seeds if requested > now-300 else 0, row['due'])
                for row in sorted(rows, key=priority):
                    foreground = self.requested.get(row['release'], (0, 0))[0] > now-300
                    slots = self.concurrency if foreground else max(1, self.concurrency-1)
                    if len(active) >= slots:
                        break
                    if row['release'] not in active:
                        active[row['release']] = asyncio.create_task(self.index(dict(row)))
                if active:
                    # Refill each free slot immediately; one slow peer must not hold a batch.
                    done, _ = await asyncio.wait(active.values(), timeout=1, return_when=asyncio.FIRST_COMPLETED)
                    for rid, task in list(active.items()):
                        if task in done:
                            del active[rid]
                            task.result()
                else:
                    await asyncio.sleep(1)
        finally:
            for task in active.values():
                task.cancel()
            await asyncio.gather(*active.values(), return_exceptions=True)

    async def index(self, job):
        rid = job['release']
        key = None
        try:
            # Include tracker/download waits in a bounded per-release budget.
            key = await asyncio.wait_for(self.start(rid), timeout=90)
            deadline = time.monotonic()+60
            while time.monotonic() < deadline:
                files = self.torrents.files(key)
                manifest = self.torrents.manifest(key) if hasattr(self.torrents, 'manifest') else None
                if manifest is not None or files:
                    manifests.save(self.store, rid, key, manifest)
                    episodes.register(self.store, self.catalog.release(rid), key, files)
                    with self.store.connect() as db:
                        db.execute('UPDATE source_index_jobs SET completed=?,attempts=0,error=? WHERE release=?', (time.time(), '', rid))
                    return
                await asyncio.sleep(1)
            raise TimeoutError('Метаданные пока недоступны от пиров')
        except Exception as error:
            if isinstance(error, (tracker_control.TrackerPaused, Deferred)) or tracker_control.paused():
                with self.store.connect() as db:
                    db.execute('UPDATE source_index_jobs SET due=? WHERE release=?',(time.time()+getattr(error,'seconds',1),rid))
                return
            with self.store.connect() as db:
                db.execute('UPDATE source_index_jobs SET attempts=attempts+1,due=?,error=? WHERE release=?',
                           (time.time()+min(86400, 300*2**min(job['attempts'],9)), str(error)[:200] or type(error).__name__, rid))
        finally:
            if key and hasattr(self.torrents, 'release_metadata'):
                self.torrents.release_metadata(key)
