"""Durable fair work queue: page cursors, retry deadlines and progress survive restart."""
import asyncio
import hashlib
import json
import time
import httpx
from . import archive, arrivals, tracker_control, rt_sections
from .jackett_gate import Deferred
from .priority import background_work


class Synchronizer:
    def __init__(self, catalog):
        self.catalog = catalog
        self.store = catalog.store
        self.turn = 0
        self.provider_turns = {}
        self.lane_turns = {}
        self.watch_turns = {}
        self.progress_at = 0

    def enqueue(self, db, kind, provider, payload, due=None):
        raw = json.dumps(payload, sort_keys=True)
        key = hashlib.sha256((kind+provider+raw).encode()).hexdigest()
        db.execute('INSERT OR IGNORE INTO sync_jobs(id,kind,provider,payload,due) VALUES (?,?,?,?,?)',
                   (key, kind, provider, raw, time.time() if due is None else due))
        if kind=='archive':
            arrivals.register(db,key,provider,payload.get('path',''))
        return key

    def seed(self):
        with self.store.connect() as db:
            queries = [r['query'] for r in db.execute('SELECT DISTINCT query FROM queries')]
            existing = {(r['provider'],r['payload']) for r in db.execute("SELECT provider,payload FROM sync_jobs WHERE kind='search'")}
            for provider in self.catalog.config['providers']:
                for query in ['', *queries]:
                    if (provider,json.dumps({'query':query})) not in existing:
                        self.enqueue(db, 'search', provider, {'query': query})
                if self.catalog.metadata and self.catalog.config.get('archive_enabled', True):
                    paths = [f'/browse.php?c={c}&page=0' for c in (1001, 1002, 1003, 1006, 1)] if provider == 'kinozal' else ['/forum/index.php']
                    for path in paths:
                        self.enqueue(db, 'archive', provider, {'path': path})
                    if provider=='rutracker':
                        self.enqueue(db,'tree',provider,{})
                        for fid in sorted(rt_sections.ANCHORS):
                            self.enqueue(db,'archive',provider,{'path':'/forum/viewforum.php?f='+fid})
                        rt_sections.spread_empty(db)
                    arrivals.seed(db,provider,self.catalog.config.get('sync_seconds',21600))
            db.execute('DELETE FROM fresh_releases WHERE discovered<?',(time.time()-arrivals.DAY,))
            db.commit()
            since = db.execute("SELECT value FROM sync_state WHERE key='seed-updated-051'").fetchone()
            timestamp = time.time()
            cursor = (float(since['value']) if since else 0, 9223372036854775807)
            while True:
                changed = db.execute('''SELECT rowid,updated,data FROM releases
                    WHERE (updated,rowid)>(?,?) AND updated<=?
                    ORDER BY updated,rowid LIMIT 128''', (*cursor,timestamp)).fetchall()
                if not changed:
                    break
                for row in changed:
                    item = json.loads(row['data'])
                    if item['provider'] in self.catalog.config['providers'] and self.catalog.enabled(item):
                        self.enqueue(db, 'detail', item['provider'], {'release': item['id']})
                db.commit()
                cursor = changed[-1]['updated'],changed[-1]['rowid']
            db.execute("INSERT OR REPLACE INTO sync_state VALUES ('seed-updated-051',?)", (str(timestamp),))
            if not db.execute("SELECT 1 FROM sync_state WHERE key='video-roots-051'").fetchone():
                db.execute("UPDATE sync_jobs SET completed=0,due=0 WHERE kind='archive' AND json_extract(payload,'$.path')='/forum/index.php'")
                db.execute("INSERT INTO sync_state VALUES ('video-roots-051','done')")

    def progress(self):
        with self.store.connect() as db:
            db.execute('BEGIN')
            rows = db.execute("""SELECT kind,total,completed visited,retrying,
                (SELECT min(due) FROM sync_jobs WHERE kind=q.kind AND completed=0) next_due
                FROM queue_totals q WHERE queue='sync_jobs' AND total>0 ORDER BY kind""").fetchall()
            known = db.execute('SELECT count(*) FROM releases').fetchone()[0]
            last = max((db.execute('SELECT max(completed) FROM sync_jobs WHERE kind=?',(r['kind'],)).fetchone()[0] for r in rows),default=None)
            files = db.execute('SELECT files,releases FROM file_totals').fetchone()
            def totals(queue):
                return dict(db.execute('''SELECT coalesce(sum(total),0) total,coalesce(sum(completed),0) completed,
                    coalesce(sum(retrying),0) retrying FROM queue_totals WHERE queue=?''',(queue,)).fetchone())
            images = totals('image_jobs')
            sources = totals('source_index_jobs')
            sources['waiting'] = db.execute('SELECT count(*) FROM source_index_jobs WHERE completed=0 AND due>?',(time.time(),)).fetchone()[0]
            sources['ready'] = sources['total']-sources['completed']-sources['waiting']
            sources['prepared']=db.execute('SELECT count(*) FROM source_prepared p CROSS JOIN source_index_jobs j ON j.release=p.release WHERE j.completed=0').fetchone()[0]
            sources['needs_source']=sources['total']-(sources['completed'] or 0)-sources['prepared']
            rechecks = dict(db.execute("SELECT count(*) total,sum(checked>=requested) completed,sum(error<>'') retrying FROM identity_rechecks").fetchone())
            series_rechecks = dict(db.execute("SELECT count(*) total,coalesce(sum(checked>=requested),0) completed,coalesce(sum(error<>''),0) retrying FROM series_rechecks").fetchone())
            section_names = {(r['provider'],r['section']):dict(r) for r in db.execute('SELECT * FROM archive_sections')}
            tree = db.execute("SELECT value FROM sync_state WHERE key='rt-tree'").fetchone()
            watches = arrivals.progress(db)
            providers = [dict(r) for r in db.execute("SELECT provider,releases FROM provider_totals WHERE releases>0 ORDER BY provider")]
            pages = db.execute("SELECT provider,payload,completed,attempts,error,due FROM sync_jobs WHERE kind='archive'").fetchall()
            seen = {(r['provider'],r['section']):r['total'] for r in db.execute('SELECT provider,section,count(*) total FROM archive_seen GROUP BY provider,section')}
        sections = {}
        for page in pages:
            section = archive.section(page['provider'],json.loads(page['payload'])['path'])
            entry = sections.setdefault((page['provider'],section), dict(provider=page['provider'],section=section,pages_discovered=0,pages_visited=0,retrying=0,last_success=0,last_error='',releases_seen=seen.get((page['provider'],section),0)))
            entry['pages_discovered'] += 1
            entry['pages_visited'] += int(page['completed']>0)
            entry['retrying'] += int(page['attempts']>0)
            entry['last_success'] = max(entry['last_success'],page['completed'])
            if page['attempts']:
                entry['last_error'] = page['error']
        for entry in sections.values():
            info=section_names.get((entry['provider'],entry['section']),{})
            entry['title']=info.get('title','')
            entry['series']=bool(info.get('series'))
            entry['pending_first_pass'] = entry['pages_discovered']-entry['pages_visited']
            entry['discovered_pages_visited'] = entry['pending_first_pass']==0 and entry['retrying']==0
        return {'known_releases': known, 'last_success': last, 'jobs': [dict(r) for r in rows], 'interval_seconds': self.catalog.config['sync_seconds'],
                'file_index': dict(files), 'image_cache': images, 'source_jobs': sources, 'identity_rechecks': rechecks, 'series_rechecks': series_rechecks, 'providers': providers, 'sections': list(sections.values()),
                'rutracker_tree': json.loads(tree[0]) if tree else None,
                'arrivals': watches,
                'coverage_note': 'Counts cover discovered pages, not a claim that every tracker release is indexed.'}

    async def step(self, only_provider=None):
        with background_work('catalog'):
            return await self._step(only_provider)

    async def _store_rows(self, provider, section, rows, watch=False):
        """Yield between short transactions. A partial page is safe to replay."""
        from .catalog import normalize
        items = await asyncio.to_thread(lambda: [normalize(provider,row) for row in rows])
        found=0
        for offset in range(0,len(items),5):
            with self.store.connect() as db:
                for item in items[offset:offset+5]:
                    if item:
                        new=watch and not db.execute('SELECT 1 FROM releases WHERE id=?',(item['id'],)).fetchone()
                        self.catalog.put(item,db)
                        db.execute('INSERT OR REPLACE INTO archive_seen VALUES (?,?,?,?)',
                                   (provider,section,item['id'],time.time()))
                        detail=self.enqueue(db,'detail',provider,{'release':item['id']})
                        if new:
                            db.execute('INSERT OR IGNORE INTO fresh_releases VALUES (?,?,?,?)',
                                       (item['id'],provider,detail,time.time()))
                            found+=1
            # Never keep the SQLite write lock across a scheduling point.
            await asyncio.sleep(0)
        return found

    def _next_job(self, only_provider, turn):
        kinds = ('archive', 'detail', 'screenshots', 'search')
        cooling = getattr(getattr(self.catalog,'metadata',None),'cooling_down',None)
        if only_provider and cooling and cooling(only_provider):
            # Keep the HTML queue intact during a solver outage. Account
            # searches use a separate transport but still share admission.
            if only_provider in self.catalog.config.get('public_catalog_providers', []):
                return None, turn
            kinds = ('search',)
        job = None
        with self.store.connect() as db:
            if only_provider=='rutracker' and len(kinds)>1 and self.catalog.config.get('archive_enabled',True):
                tree=db.execute("SELECT * FROM sync_jobs WHERE kind='tree' AND provider='rutracker' AND due<=? LIMIT 1",
                                (time.time(),)).fetchone()
                if tree:
                    return tree,turn
            if only_provider and len(kinds)>1 and self.catalog.config.get('archive_enabled',True):
                tick=self.watch_turns.get(only_provider,0)
                self.watch_turns[only_provider]=tick+1
                if tick%3==0:
                    job=arrivals.next_page(db,only_provider,tick//3)
                    if job:
                        return job,turn
            first_pass = db.execute("SELECT 1 FROM sync_jobs WHERE kind='archive' AND completed=0 AND due<=?"+
                (' AND provider=?' if only_provider else '')+' LIMIT 1',
                (time.time(),only_provider) if only_provider else (time.time(),)).fetchone()
            if only_provider=='rutracker' and len(kinds)>1:
                # Detail responses feed both cached descriptions and the local
                # magnet indexer. Keep source admission independent and fair.
                kinds = (('archive','detail','archive','detail','archive','search','screenshots') if first_pass
                         else ('archive','detail','detail','search','detail','screenshots'))
            elif first_pass and len(kinds)>1:
                kinds = ('archive', 'archive', 'detail', 'archive', 'archive', 'screenshots', 'archive', 'search')
            for i in range(len(kinds)):
                kind = kinds[(turn+i)%len(kinds)]
                guest = self.catalog.config.get('public_catalog_providers', []) if kind == 'search' else []
                if only_provider:
                    if only_provider in guest:
                        continue
                    # Preserve a first-pass majority without starving due retries
                    # or refreshes behind a million as-yet-unvisited releases.
                    lanes = ('first','first','retry','first','refresh')
                    conditions = {'first':'completed=0 AND attempts=0',
                                  'retry':'completed=0 AND attempts>0','refresh':'completed>0'}
                    key = (only_provider,kind)
                    slot = self.lane_turns.get(key,0)
                    if kind=='detail' and slot==1:
                        job=db.execute('''SELECT j.* FROM
                            (SELECT detail FROM fresh_releases WHERE provider=? AND discovered>?
                             ORDER BY discovered DESC LIMIT 256) f
                            CROSS JOIN sync_jobs j ON j.id=f.detail
                            WHERE j.completed=0 AND j.attempts=0 AND j.due<=? LIMIT 1''',
                            (only_provider,time.time()-arrivals.DAY,time.time())).fetchone()
                        if job:
                            self.lane_turns[key]=slot+1
                            return job,(turn+i+1)%len(kinds)
                    for lane in dict.fromkeys(lanes[slot:]+lanes[:slot]):
                        job = db.execute(f'''SELECT * FROM sync_jobs INDEXED BY sync_{lane}_lane
                            WHERE provider=? AND kind=? AND {conditions[lane]} AND due<=?
                            ORDER BY due LIMIT 1''',(only_provider,kind,time.time())).fetchone()
                        if job:
                            self.lane_turns[key] = (slot+1)%len(lanes)
                            return job, turn if len(kinds)==1 else (turn+i+1)%len(kinds)
                    continue
                guest_filter = ' AND provider NOT IN ('+','.join('?' for _ in guest)+')' if guest else ''
                job = db.execute('SELECT * FROM sync_jobs WHERE kind=? AND due<=?'+
                    guest_filter+' ORDER BY (completed>0),due LIMIT 1',
                    (kind,time.time(),*guest)).fetchone()
                if job:
                    return job, turn if len(kinds)==1 else (turn+i+1)%len(kinds)
        return None, turn

    async def _step(self, only_provider=None):
        if tracker_control.paused():
            return False
        turn = self.provider_turns.get(only_provider, 0) if only_provider else self.turn
        job, next_turn = await asyncio.to_thread(self._next_job,only_provider,turn)
        if not job or tracker_control.paused():
            return False
        if only_provider:
            self.provider_turns[only_provider] = next_turn
        else:
            self.turn = next_turn
        provider, payload = job['provider'], json.loads(job['payload'])
        if provider not in self.catalog.config['providers']:
            with self.store.connect() as db:
                db.execute('DELETE FROM sync_jobs WHERE id=?', (job['id'],))
            return True
        try:
            interval=self.catalog.config['sync_seconds']
            if job['kind']=='tree':
                raw=await self.catalog.metadata.forum_tree()
                await asyncio.to_thread(rt_sections.update_tree,self.store,self.enqueue,raw)
                interval=max(interval,86400)
            elif job['kind'] == 'search':
                error = await self.catalog.provider_search(provider, payload['query'])
                if error:
                    raise ValueError('Provider unavailable')
            elif job['kind'] == 'detail':
                interval=max(86400,interval)
                item = await self.catalog.detail(payload['release'])
                if item and item.get('metadata_at', 0) < time.time()-86400+901 and self.catalog.jackett:
                    raise ValueError('Detail temporarily unavailable')
                if item and item.get('detail_verified'):
                    with self.store.connect() as db:
                        db.execute("UPDATE identity_rechecks SET checked=?,movie=?,error='' WHERE release=? AND requested<=?", (time.time(),item['movie'],item['id'],item.get('metadata_at',0)))
                        if item.get('title_origin') == 'tracker-detail':
                            db.execute("UPDATE series_rechecks SET checked=?,error='' WHERE release=? AND requested<=?", (time.time(),item['id'],item.get('metadata_at',0)))
                if item and provider == 'kinozal' and not item.get('screenshots'):
                    with self.store.connect() as db:
                        self.enqueue(db, 'screenshots', provider, {'release': item['id']})
            elif job['kind'] == 'screenshots':
                await self.catalog.refresh_screenshots(payload['release'])
            else:
                rows, links, sections = await archive.page(self.catalog.metadata, provider, payload['path'], include_sections=True)
                section=archive.section(provider,payload['path'])
                with self.store.connect() as db:
                    watch=db.execute('SELECT depth FROM archive_watch WHERE job=?',(job['id'],)).fetchone()
                    depth=watch[0] if watch else 0
                    following=arrivals.follow(db,provider,section,rows,links,depth) if watch else None
                found=await self._store_rows(provider,section,rows,watch is not None)
                fingerprint = hashlib.sha256(json.dumps([r['Id'] for r in rows]).encode()).hexdigest()
                with self.store.connect() as db:
                    parent=db.execute('SELECT series FROM archive_sections WHERE provider=? AND section=?',(provider,section)).fetchone()
                    for entry in sections:
                        serial=bool(entry['series'] or parent and parent['series'])
                        db.execute('''INSERT INTO archive_sections VALUES (?,?,?,?,?,?) ON CONFLICT(provider,section)
                            DO UPDATE SET title=excluded.title,series=max(archive_sections.series,excluded.series),updated=excluded.updated''',
                            (provider,archive.section(provider,entry['path']),entry['path'],entry['title'],int(serial),time.time()))
                        if serial:
                            self.enqueue(db,'archive',provider,{'path':entry['path']})
                    if rows:
                        db.execute('INSERT OR IGNORE INTO sync_state VALUES (?,?)', ('fingerprint:'+provider+fingerprint, payload['path']))
                    db.execute('INSERT OR REPLACE INTO sync_state VALUES (?,?)', ('page:'+provider+payload['path'], fingerprint))
                    delay=self.catalog.config.get('sync_request_delay',3)
                    next_id=None
                    for path in links:
                        key=self.enqueue(db,'archive',provider,{'path':path},time.time()+delay)
                        if path==following:
                            next_id=key
                    slow=provider=='rutracker' and rt_sections.slow_section(db,section)
                    interval=arrivals.finish(db,job,payload['path'],depth,found,next_id,interval,delay,slow)
                    db.execute("UPDATE sync_jobs SET completed=?,due=?,attempts=0,error='' WHERE id=?",
                               (time.time(),time.time()+interval,job['id']))
                return True
            with self.store.connect() as db:
                db.execute("UPDATE sync_jobs SET completed=?,due=?,attempts=0,error='' WHERE id=?", (time.time(), time.time()+interval, job['id']))
        except (ValueError, OSError, TimeoutError, KeyError, RuntimeError, httpx.HTTPError) as error:
            if isinstance(error, (tracker_control.TrackerPaused, Deferred)) or tracker_control.paused():
                with self.store.connect() as db:
                    db.execute('UPDATE sync_jobs SET due=? WHERE id=?',(time.time()+getattr(error,'seconds',1),job['id']))
                return True
            with self.store.connect() as db:
                delay = min(86400, 300*2**min(job['attempts'], 9))
                db.execute('UPDATE sync_jobs SET attempts=attempts+1,error=?,due=? WHERE id=?', (type(error).__name__, time.time()+delay, job['id']))
                if job['kind'] == 'detail':
                    db.execute('UPDATE identity_rechecks SET error=? WHERE release=?', (type(error).__name__,payload['release']))
                    db.execute('UPDATE series_rechecks SET error=? WHERE release=?', (type(error).__name__,payload['release']))
        return True

    async def run(self):
        async def worker(provider):
            while True:
                worked = await self.step(provider)
                await asyncio.sleep(.1 if worked else 1)
        await asyncio.to_thread(self.seed)
        tasks = [asyncio.create_task(worker(p)) for p in self.catalog.config['providers']]
        try:
            seeded = time.monotonic()
            while True:
                for task in tasks:
                    if task.done(): task.result()
                if time.monotonic()-seeded > 300:
                    await asyncio.to_thread(self.seed); seeded = time.monotonic()
                if not self.progress_at or time.monotonic()-self.progress_at >= 60:
                    self.catalog.sync_status = await asyncio.to_thread(self.progress)
                    self.progress_at = time.monotonic()
                await asyncio.sleep(1)
        finally:
            for task in tasks: task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
