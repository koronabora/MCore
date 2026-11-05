import asyncio
from types import SimpleNamespace
import httpx
import pytest
from mcore.jackett_gate import Gate, Deferred
from mcore.priority import user_work, interactive
from mcore.metadata import Metadata


def test_user_waiter_gets_next_slot_and_background_resumes(tmp_path):
    async def check():
        background=Gate(tmp_path,interval=0)
        foreground=Gate(tmp_path,interval=0)
        entered=asyncio.Event(); release=asyncio.Event(); user_entered=asyncio.Event(); finish=asyncio.Event()
        order=[]
        async def first():
            order.append('background'); entered.set(); await release.wait()
        async def user():
            order.append('user'); user_entered.set(); await finish.wait()
        task=asyncio.create_task(background.run('rutracker',first))
        await entered.wait()
        with user_work():
            pending=asyncio.create_task(foreground.run('rutracker',user))
        try:
            await asyncio.sleep(0)
            release.set(); await task
            with pytest.raises(Deferred) as caught:
                with background.request('rutracker'): pass
            assert caught.value.reason=='user_priority'
            await asyncio.wait_for(user_entered.wait(),2)
            with background.request('kinozal'): pass
            finish.set(); await pending
            with background.request('rutracker'): order.append('resumed')
            assert order==['background','user','resumed']
            with background.db() as db:
                assert db.execute('SELECT count(*) FROM user_waiters').fetchone()[0]==0
        finally:
            task.cancel(); pending.cancel()
            await asyncio.gather(task,pending,return_exceptions=True)
    asyncio.run(check())


def test_cancelled_and_crashed_waiters_do_not_stall_background(tmp_path):
    async def check():
        gate=Gate(tmp_path,interval=0)
        with gate.request('rutracker'):
            with user_work():
                task=asyncio.create_task(gate.run('rutracker',lambda: asyncio.sleep(0)))
            await asyncio.sleep(0)
            task.cancel(); await asyncio.gather(task,return_exceptions=True)
        with gate.request('rutracker'): pass
        with gate.db() as db:
            db.execute("INSERT INTO user_waiters VALUES ('crashed','rutracker',0,1)")
        with gate.request('rutracker'): pass
    asyncio.run(check())


def test_metadata_and_jackett_share_admission(tmp_path):
    async def check():
        calls=[]
        async def response(request):
            calls.append(request)
            return httpx.Response(200,json={'status':'ok','solution':{'response':'html'}})
        async with httpx.AsyncClient(transport=httpx.MockTransport(response)) as client:
            metadata=Metadata({'state_dir':str(tmp_path),'request_interval':0},client=client)
            gate=Gate(tmp_path,interval=0)
            with gate.request('rutracker'):
                with pytest.raises(Deferred): await metadata.html('rutracker','/forum/index.php')
                assert not calls
            assert await metadata.html('rutracker','/forum/index.php')=='html'
    asyncio.run(check())


def test_search_endpoint_marks_spawned_refresh_as_user_work(tmp_path,monkeypatch):
    from fastapi.testclient import TestClient
    from mcore import api
    from mcore.store import Store
    observed=[]
    catalog=SimpleNamespace(refresh_search=lambda q:observed.append(interactive.get()),
        movies=lambda q:[],search_refresh={})
    monkeypatch.setattr(api.app.state,'catalog',catalog,raising=False)
    monkeypatch.setattr(api.app.state,'store',Store(tmp_path),raising=False)
    api.app.dependency_overrides[api.user]=lambda:'priority-test'
    try:
        assert TestClient(api.app).get('/v1/search?q=test').status_code==200
        assert observed==[True]
        assert not interactive.get()
    finally:
        api.app.dependency_overrides.pop(api.user,None)


def test_guest_metadata_route_keeps_shared_provider_admission(tmp_path):
    async def check():
        calls=[]
        async def response(request):
            calls.append(request)
            return httpx.Response(200,json={'status':'ok','solution':{'response':'guest html'}})
        async with httpx.AsyncClient(transport=httpx.MockTransport(response)) as client:
            metadata=Metadata({'state_dir':str(tmp_path),'request_interval':0,
                'flaresolverr_url':'http://authenticated/v1',
                'public_metadata_endpoints':{'rutracker':{'flaresolverr_url':'http://guest/v1'}}},client=client)
            with Gate(tmp_path,interval=0).request('rutracker'):
                with pytest.raises(Deferred): await metadata.html('rutracker','/forum/index.php')
            assert not calls
            assert await metadata.html('rutracker','/forum/index.php')=='guest html'
            assert calls[0].url.host=='guest'
            assert 'cookies' not in __import__('json').loads(calls[0].content)
            assert await metadata.html('kinozal','/')=='guest html'
            assert calls[1].url.host=='authenticated'
    asyncio.run(check())
