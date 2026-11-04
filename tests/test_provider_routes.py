import asyncio
import httpx
import pytest
from mcore.jackett import Jackett
from mcore.metadata import Metadata
from mcore.jackett_gate import Deferred


def test_jackett_routes_credentials_and_expires_old_opaque_links(tmp_path):
    async def check():
        first=tmp_path/'first'; first.write_text('first-key')
        second=tmp_path/'second'; second.write_text('second-key')
        adapter=Jackett(dict(url='http://localhost:9117',api_key_file=str(first),
            endpoints={'kinozal':dict(url='http://localhost:9118',api_key_file=str(second))}))
        await adapter.client.aclose()
        calls=[]
        def handle(request):
            calls.append(request)
            if request.url.path.endswith('/results'):
                assert request.url.params['apikey']==('second-key' if request.url.port==9118 else 'first-key')
                return httpx.Response(200,json={'Results':[]})
            return httpx.Response(200,content=b'd4:infodee')
        adapter.client=httpx.AsyncClient(transport=httpx.MockTransport(handle))
        try:
            await adapter._search('kinozal','film')
            await adapter._search('rutracker','film')
            assert [r.url.port for r in calls]==[9118,9117]
            with pytest.raises(httpx.HTTPStatusError) as error:
                await adapter.download('http://localhost:9117/dl/kinozal-magnet/old')
            assert error.value.response.status_code==410 and len(calls)==2
            assert await adapter.download('http://localhost:9118/dl/kinozal-magnet/new')==b'd4:infodee'
            with pytest.raises(ValueError):
                await adapter.download('http://evil.test/dl/kinozal-magnet/new')
        finally:
            await adapter.client.aclose()
    asyncio.run(check())


def test_solver_routes_have_independent_backoff():
    async def check():
        calls=[]
        def handle(request):
            calls.append(request.url.port)
            if request.url.port==8193:
                return httpx.Response(503,headers={'Retry-After':'60'})
            return httpx.Response(200,json={'status':'ok','solution':{'response':'kinozal'}})
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            metadata=Metadata(dict(flaresolverr_url='http://localhost:8193/v1',endpoints={
                'kinozal':{'flaresolverr_url':'http://localhost:8195/v1'}}),client=client)
            with pytest.raises(Deferred):
                await metadata.html('rutracker','/')
            assert await metadata.html('kinozal','/')=='kinozal'
            assert calls==[8193,8195]
            assert metadata.routes['kinozal'].client is client
    asyncio.run(check())
