"""Shared admission/backoff for searches, torrent downloads and monitoring."""
from contextlib import contextmanager
import math
from pathlib import Path
import sqlite3
import time
import uuid
import asyncio
from .priority import interactive, admission_ticket, background_lane


class Deferred(ValueError):
    def __init__(self, seconds, reason='busy'):
        self.seconds = max(1, math.ceil(seconds))
        self.reason = reason
        super().__init__(f'Jackett {reason}; retry in {self.seconds}s')


class AuthRequired(ValueError):
    pass


def is_auth(text):
    return any(word in str(text).lower() for word in
               ('captcha', 'капч', 'код подтверждения', 'login', 'password',
                'authentication', 'unconfigured', 'not configured', 'login-form'))


class Gate:
    def __init__(self, directory=None, interval=3, clock=time.time):
        self.clock, self.interval = clock, interval
        self.path = str(Path(directory)/'jackett-admission.db') if directory else ':memory:'
        self.memory = sqlite3.connect(':memory:') if directory is None else None
        with self.db() as db:
            db.execute('''CREATE TABLE IF NOT EXISTS admission (
                provider TEXT PRIMARY KEY, due REAL NOT NULL DEFAULT 0,
                failures INTEGER NOT NULL DEFAULT 0, reason TEXT NOT NULL DEFAULT '',
                owner TEXT NOT NULL DEFAULT '', lease REAL NOT NULL DEFAULT 0)''')
            db.execute('''CREATE TABLE IF NOT EXISTS observations (
                provider TEXT PRIMARY KEY, checked REAL NOT NULL, status TEXT NOT NULL,
                results INTEGER)''')
            db.execute('''CREATE TABLE IF NOT EXISTS user_waiters (
                token TEXT PRIMARY KEY, provider TEXT NOT NULL, created REAL NOT NULL, expires REAL NOT NULL)''')
            db.execute('CREATE INDEX IF NOT EXISTS user_waiters_provider ON user_waiters(provider,created)')
            db.execute('''CREATE TABLE IF NOT EXISTS background_waiters (
                token TEXT PRIMARY KEY, provider TEXT NOT NULL, lane TEXT NOT NULL,
                created REAL NOT NULL, expires REAL NOT NULL)''')
            db.execute('CREATE INDEX IF NOT EXISTS background_waiters_provider ON background_waiters(provider,created)')
            db.execute('CREATE TABLE IF NOT EXISTS background_turn (provider TEXT PRIMARY KEY, lane TEXT NOT NULL)')
            db.execute('''CREATE TABLE IF NOT EXISTS background_admissions (
                provider TEXT NOT NULL, lane TEXT NOT NULL, admitted INTEGER NOT NULL,
                PRIMARY KEY(provider,lane))''')

    async def background(self, provider, operation):
        """Wait without a provider lease; only admitted operations consume a turn."""
        identity = uuid.uuid4().hex
        with self.db() as db:
            now = self.clock()
            db.execute('INSERT INTO background_waiters VALUES (?,?,?,?,?)',
                       (identity,provider,background_lane.get(),now,now+185))
        context = admission_ticket.set((provider,identity))
        try:
            deadline = time.monotonic()+60
            while True:
                admitted = False
                try:
                    with self.request(provider):
                        admitted = True
                        return await operation()
                except Deferred as error:
                    if admitted or error.reason in ('auth','unavailable') or time.monotonic()>=deadline:
                        raise
                    await asyncio.sleep(min(error.seconds,1))
        finally:
            admission_ticket.reset(context)
            with self.db() as db:
                db.execute('DELETE FROM background_waiters WHERE token=?',(identity,))

    async def run(self, provider, operation):
        """Foreground first; background lanes alternate under shared admission."""
        if not interactive.get():
            if background_lane.get():
                return await self.background(provider, operation)
            with self.request(provider):
                return await operation()
        identity = uuid.uuid4().hex
        with self.db() as db:
            now = self.clock()
            db.execute('INSERT INTO user_waiters VALUES (?,?,?,?)', (identity,provider,now,now+185))
        context = admission_ticket.set((provider, identity))
        try:
            async with asyncio.timeout(180):
                while True:
                    try:
                        with self.request(provider):
                            return await operation()
                    except Deferred as error:
                        if error.reason in ('auth', 'unavailable') or error.seconds > 10:
                            raise
                        await asyncio.sleep(min(error.seconds, 1))
        finally:
            admission_ticket.reset(context)
            with self.db() as db:
                db.execute('DELETE FROM user_waiters WHERE token=?', (identity,))

    def observe(self, provider, status, results=None):
        with self.db() as db:
            db.execute('''INSERT INTO observations VALUES (?,?,?,?) ON CONFLICT(provider)
                DO UPDATE SET checked=excluded.checked,status=excluded.status,results=excluded.results
                WHERE excluded.checked>=observations.checked''', (provider,self.clock(),status,results))

    def observations(self):
        with self.db() as db:
            return {provider:dict(checked=checked,status=status,results=results)
                    for provider,checked,status,results in db.execute('SELECT * FROM observations')}

    @contextmanager
    def db(self):
        db = self.memory if self.memory is not None else sqlite3.connect(self.path, timeout=5)
        try:
            with db:
                yield db
        finally:
            if self.memory is None:
                db.close()

    @contextmanager
    def request(self, provider):
        now, owner = self.clock(), uuid.uuid4().hex
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('DELETE FROM user_waiters WHERE expires<=?', (now,))
            first = db.execute('SELECT token FROM user_waiters WHERE provider=? ORDER BY created,rowid LIMIT 1', (provider,)).fetchone()
            if first and admission_ticket.get() != (provider,first[0]):
                raise Deferred(1, 'user_priority')
            db.execute('INSERT OR IGNORE INTO admission(provider) VALUES (?)', (provider,))
            due, failures, reason, active, lease = db.execute(
                'SELECT due,failures,reason,owner,lease FROM admission WHERE provider=?', (provider,)).fetchone()
            if active and lease > now:
                raise Deferred(3)
            if due > now:
                raise Deferred(due-now, reason or 'rate_limit')
            if not interactive.get():
                # Ignore expired tickets even if cleanup rolls back on deferral.
                candidate = db.execute('''SELECT token,lane FROM background_waiters
                    WHERE provider=? AND expires>? ORDER BY
                    (lane=coalesce((SELECT lane FROM background_turn WHERE provider=?),'')),
                    created,rowid LIMIT 1''',(provider,now,provider)).fetchone()
                if candidate and admission_ticket.get() != (provider,candidate[0]):
                    raise Deferred(1,'background_turn')
                if candidate:
                    db.execute('INSERT OR REPLACE INTO background_turn VALUES (?,?)',(provider,candidate[1]))
                    db.execute('''INSERT INTO background_admissions VALUES (?,?,1)
                        ON CONFLICT(provider,lane) DO UPDATE SET admitted=admitted+1''',(provider,candidate[1]))
                    db.execute('DELETE FROM background_waiters WHERE token=?',(candidate[0],))
            db.execute('DELETE FROM background_waiters WHERE expires<=?',(now,))
            # The caller must bound the whole operation to less than this lease.
            db.execute('UPDATE admission SET owner=?,lease=? WHERE provider=?', (owner, now+180, provider))
        delay, reason, failed = self.interval, '', 0
        try:
            yield
        except BaseException as error:
            import asyncio
            import httpx
            from .tracker_control import TrackerPaused
            if isinstance(error, (TrackerPaused, Deferred, asyncio.CancelledError)):
                pass
            elif isinstance(error, httpx.HTTPStatusError) and error.response.status_code in (404, 410):
                delay = 0  # Permit the bounded search that replaces an expired link.
            else:
                failed = failures+1
                reason = 'auth' if isinstance(error, AuthRequired) or is_auth(str(error)) else 'unavailable'
                delay = max(300 if reason == 'auth' else 60, min(900, 60*2**min(failed-1, 4)))
                self.observe(provider, 'auth' if reason == 'auth' else 'error')
            raise
        finally:
            with self.db() as db:
                db.execute('UPDATE admission SET owner=?,lease=0,due=?,failures=?,reason=? WHERE provider=? AND owner=?',
                           ('', self.clock()+delay, failed, reason, provider, owner))
