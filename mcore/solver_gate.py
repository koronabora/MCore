"""Single-worker private FlareSolverr gateway shared by MCore and Jackett.

No request queue: reject excess work before it can create a Chrome process.
Run exactly one uvicorn worker, bound only to the private Docker bridge.
"""
import asyncio
from contextlib import asynccontextmanager
import json
import logging
import math
import os
import re
import time

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

log = logging.getLogger(__name__)

PUBLIC_PAGES = {
    'rutracker': re.compile(r'https://rutracker\.org/forum/(?:index\.php|viewforum\.php\?f=\d+(?:&start=\d+)?|viewtopic\.php\?t=\d+)'),
    'kinozal': re.compile(r'https://kinozal\.me/(?:browse\.php\?c=\d+&page=\d+|details\.php\?id=\d+|get_srv_details\.php\?id=\d+&pagesd=2)'),
}


class SolverGate:
    def __init__(self, client, clock=time.monotonic, interval=5, backoff=60, upstream='http://127.0.0.1:8191/v1', catalog=None):
        self.client, self.clock = client, clock
        self.upstream = upstream
        self.interval, self.backoff = interval, backoff
        self.task = None
        self.next_allowed = 0
        self.failures = 0
        self.last_error = ''
        self.pages = PUBLIC_PAGES.get(catalog)
        self.session = None
        self.idle = None

    def expire(self):
        if self.session and not self.status()['busy']:
            self.task = asyncio.create_task(self.cleanup())

    async def cleanup(self):
        try:
            await self.close_session()
        except httpx.HTTPError as error:
            log.warning('Catalog browser cleanup failed: %s',type(error).__name__)
            self.idle = asyncio.get_running_loop().call_later(90, self.expire)

    async def close_session(self):
        if self.idle:
            self.idle.cancel()
            self.idle = None
        if self.session:
            response = await self.client.post(self.upstream, timeout=10,
                json={'cmd':'sessions.destroy', 'session':self.session})
            if response.is_error and "session doesn't exist" not in response.text:
                response.raise_for_status()
            self.session = None

    def status(self):
        return dict(busy=self.task is not None and not self.task.done(),
                    retry_after=max(0, math.ceil(self.next_allowed-self.clock())),
                    failures=self.failures, last_error=self.last_error)

    async def request(self, payload):
        state = self.status()
        if state['busy'] or state['retry_after']:
            delay = max(5, state['retry_after'])
            return 503, {'status': 'error', 'message': 'Solver busy or cooling down'}, delay
        # No await between checking the slot and reserving it.
        payload = dict(payload, maxTimeout=60000)
        self.task = asyncio.create_task(self.solve(payload))
        # A disconnected/cancelled caller must not release the slot while Chrome
        # is still running. solve() owns the slot until the upstream completes.
        return await asyncio.shield(self.task)

    async def solve(self, payload):
        try:
            # Only a plain, anonymous catalog GET can reuse the single browser.
            # Release it before any unrelated (e.g. authenticated Jackett) work.
            if (self.pages and payload.get('cmd') == 'request.get'
                    and payload.keys() == {'cmd','url','maxTimeout'}
                    and isinstance(payload['url'], str) and self.pages.fullmatch(payload['url'])):
                self.session = 'mcore-public-catalog'
                # ImageCache fetches media separately. Keep the HTML and image
                # URLs without blocking navigation on external image hosts.
                payload = dict(payload, session=self.session, session_ttl_minutes=30, disableMedia=True)
            elif self.session:
                await self.close_session()
            response = await asyncio.wait_for(
                self.client.post(self.upstream, json=payload), timeout=75)
            response.raise_for_status()
            data = response.json()
            if not isinstance(data, dict) or data.get('status') != 'ok':
                message = str(data.get('message', '')) if isinstance(data, dict) else ''
                chrome = any(word in message.lower() for word in
                             ('chrome not reachable', 'cannot connect to chrome', 'session not created'))
                raise ValueError('chrome_start' if chrome else 'solver_error')
        except (httpx.HTTPError, ValueError, TimeoutError) as error:
            self.failures += 1
            self.last_error = str(error) if isinstance(error, ValueError) else type(error).__name__
            delay = min(900, self.backoff * 2**min(self.failures-1, 4))
            # A transport timeout may leave upstream Chrome alive briefly.
            # The >=60 second cooldown prevents immediately overlapping it.
            self.next_allowed = self.clock()+delay
            log.warning('Solver failed (%s); cooldown %ss', self.last_error, delay)
            return 503, {'status': 'error', 'message': 'Solver unavailable: '+self.last_error}, delay
        finally:
            if self.session:
                if self.idle:
                    self.idle.cancel()
                self.idle = asyncio.get_running_loop().call_later(30 if self.failures else 90, self.expire)
        self.failures = 0
        self.last_error = ''
        self.next_allowed = self.clock()+self.interval
        return 200, data, 0


@asynccontextmanager
async def lifespan(app):
    async with httpx.AsyncClient(timeout=httpx.Timeout(75, connect=5), trust_env=False) as client:
        app.state.gate = SolverGate(client, catalog=os.environ.get('SOLVER_PUBLIC_CATALOG'),
                                   interval=max(0, float(os.environ.get('SOLVER_COOLDOWN', '5'))),
                                   upstream=os.environ.get('SOLVER_UPSTREAM_URL', 'http://127.0.0.1:8191/v1'))
        remaining = float(os.environ.get('SOLVER_RETRY_UNTIL','0')) - time.time()
        if remaining > 0:
            app.state.gate.next_allowed = time.monotonic() + remaining
        yield
        task = app.state.gate.task
        if task and not task.done():
            await asyncio.shield(task)
        await app.state.gate.close_session()


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


@app.get('/health')
async def health():
    return app.state.gate.status()


@app.post('/v1')
async def solve(request: Request):
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > 65536:
            return JSONResponse({'status': 'error', 'message': 'Request too large'}, status_code=413)
    try:
        payload = json.loads(body)
        if not isinstance(payload, dict) or payload.get('cmd') not in ('request.get', 'request.post'):
            raise ValueError('Unsupported command')
        # Only the gateway may own the single bounded public browser.
        if any(key in payload for key in ('session', 'session_ttl_minutes')):
            raise ValueError('Persistent sessions are disabled')
    except (ValueError, UnicodeError):
        return JSONResponse({'status': 'error', 'message': 'Invalid solver request'}, status_code=400)
    code, data, delay = await app.state.gate.request(payload)
    return JSONResponse(data, status_code=code, headers={'Retry-After': str(delay)} if delay else {})
