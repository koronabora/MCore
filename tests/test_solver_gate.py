import asyncio
import importlib.util
from pathlib import Path
import json

import httpx
from fastapi.testclient import TestClient

from mcore.solver_gate import SolverGate, app
from mcore.metadata import Metadata


def test_catalog_browser_is_bounded_and_isolated():
    async def scenario():
        calls = []
        async def upstream(request):
            calls.append(json.loads(request.content))
            return httpx.Response(200,json={'status':'ok'})
        async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as client:
            gate = SolverGate(client, interval=0, catalog='rutracker')
            request = dict(cmd='request.get',url='https://rutracker.org/forum/viewtopic.php?t=33')
            await gate.request(request)
            await gate.request(dict(request,url='https://rutracker.org/forum/viewforum.php?f=7&start=50'))
            assert calls[0]['session']==calls[1]['session'] and calls[1]['session_ttl_minutes']==30
            assert calls[0]['disableMedia'] and calls[1]['disableMedia']
            await gate.request(dict(request,cookies=[{'name':'user'}]))
            assert calls[2]['cmd']=='sessions.destroy' and 'session' not in calls[3]
            await gate.request(dict(request,url='https://kinozal.me/details.php?id=1'))
            assert 'session' not in calls[4]
            await gate.request(request)
            gate.expire()
            await gate.task
            assert calls[-1]['cmd']=='sessions.destroy' and gate.session is None
    asyncio.run(scenario())


def test_watchdog_only_recovers_repeated_browser_failures_when_idle():
    spec = importlib.util.spec_from_file_location('watchdog', Path(__file__).parents[1]/'deploy'/'solver-watchdog.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    state = dict(busy=False, failures=3, retry_after=120, last_error='chrome_start')
    assert module.should_restart(state, 0, 1000)
    for changes in (dict(busy=True), dict(failures=2), dict(retry_after=10), dict(last_error='solver_error')):
        assert not module.should_restart(dict(state, **changes), 0, 1000)
    assert not module.should_restart(state, 500, 1000)


def test_shared_slot_survives_caller_cancellation():
    async def scenario():
        entered, release = asyncio.Event(), asyncio.Event()
        calls = []
        async def upstream(request):
            calls.append(request)
            entered.set()
            await release.wait()
            return httpx.Response(200, json={'status': 'ok', 'solution': {'response': 'page'}})
        async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as client:
            now = [100.0]
            gate = SolverGate(client, clock=lambda: now[0])
            first = asyncio.create_task(gate.request({'cmd': 'request.get'}))
            await entered.wait()
            first.cancel()
            try:
                await first
            except asyncio.CancelledError:
                pass
            results = await asyncio.gather(*(gate.request({'cmd': 'request.get'}) for _ in range(50)))
            assert all(result[0] == 503 for result in results)
            assert len(calls) == 1
            release.set()
            assert (await gate.task)[0] == 200
            assert (await gate.request({'cmd': 'request.get'}))[0] == 503
            now[0] += 5
            assert (await gate.request({'cmd': 'request.get'}))[0] == 200
            assert len(calls) == 2
    asyncio.run(scenario())


def test_chrome_failures_back_off_then_recover():
    async def scenario():
        healthy = [False]
        async def upstream(request):
            return httpx.Response(200, json={'status': 'ok'} if healthy[0] else
                                  {'status': 'error', 'message': 'session not created: cannot connect to chrome'})
        async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as client:
            now = [100.0]
            gate = SolverGate(client, clock=lambda: now[0])
            for delay in (60, 120, 240, 480, 900, 900):
                result = await gate.request({'cmd': 'request.get'})
                assert result[0] == 503 and result[2] == delay
                assert gate.last_error == 'chrome_start'
                now[0] += delay
            healthy[0] = True
            assert (await gate.request({'cmd': 'request.get'}))[0] == 200
            assert gate.failures == 0 and gate.last_error == ''
    asyncio.run(scenario())


def test_transport_timeout_does_not_start_another_browser():
    async def scenario():
        calls = []
        async def upstream(request):
            calls.append(request)
            raise httpx.ReadTimeout('timeout')
        async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as client:
            gate = SolverGate(client)
            assert (await gate.request({}))[2] == 60
            assert (await gate.request({}))[0] == 503
            assert len(calls) == 1
    asyncio.run(scenario())


def test_metadata_respects_gateway_cooldown():
    async def scenario():
        calls = []
        async def upstream(request):
            calls.append(request)
            return httpx.Response(503, headers={'Retry-After': '120'})
        metadata = Metadata({})
        await metadata.client.aclose()
        async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as client:
            metadata.client = client
            for _ in range(2):
                try:
                    await metadata.html('rutracker', '/forum/index.php')
                except (httpx.HTTPError, ValueError):
                    pass
                else:
                    raise AssertionError('Expected cooldown failure')
            assert len(calls) == 1
    asyncio.run(scenario())


def test_http_gateway_bounds_requests_and_propagates_cooldown():
    requests = []
    async def upstream(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200, json={'status': 'ok', 'solution': {'response': 'page'}})
    with TestClient(app) as client:
        # Replace transport only; the lifespan still closes the real client.
        app.state.gate.client._transport = httpx.MockTransport(upstream)
        assert client.post('/v1', json={'cmd': 'sessions.create'}).status_code == 400
        assert client.post('/v1', json={'cmd': 'request.get', 'session': 'x'}).status_code == 400
        assert client.post('/v1', content=b'x'*65537).status_code == 413
        assert client.post('/v1', json={'cmd': 'request.get', 'maxTimeout': 900000}).status_code == 200
        assert requests[0]['maxTimeout'] == 60000
        blocked = client.post('/v1', json={'cmd': 'request.get'})
        assert blocked.status_code == 503 and int(blocked.headers['Retry-After']) >= 1
        assert len(requests) == 1
