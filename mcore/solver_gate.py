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
import time

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

log = logging.getLogger(__name__)


class SolverGate:
    def __init__(self, client, clock=time.monotonic, interval=5, backoff=60, upstream='http://127.0.0.1:8191/v1'):
        self.client, self.clock = client, clock
        self.upstream = upstream
        self.interval, self.backoff = interval, backoff
        self.task = None
        self.next_allowed = 0
        self.failures = 0
        self.last_error = ''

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
        self.failures = 0
        self.last_error = ''
        self.next_allowed = self.clock()+self.interval
        return 200, data, 0


@asynccontextmanager
async def lifespan(app):
    async with httpx.AsyncClient(timeout=httpx.Timeout(75, connect=5), trust_env=False) as client:
        app.state.gate = SolverGate(client, interval=max(0, float(os.environ.get('SOLVER_COOLDOWN', '5'))),
                                   upstream=os.environ.get('SOLVER_UPSTREAM_URL', 'http://127.0.0.1:8191/v1'))
        yield
        task = app.state.gate.task
        if task and not task.done():
            await asyncio.shield(task)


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
        # Persistent sessions would keep browsers alive beyond the worker slot.
        if any(key in payload for key in ('session', 'session_ttl_minutes')):
            raise ValueError('Persistent sessions are disabled')
    except (ValueError, UnicodeError):
        return JSONResponse({'status': 'error', 'message': 'Invalid solver request'}, status_code=400)
    code, data, delay = await app.state.gate.request(payload)
    return JSONResponse(data, status_code=code, headers={'Retry-After': str(delay)} if delay else {})
