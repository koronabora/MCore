import asyncio
from types import SimpleNamespace

import httpx
import pytest

from mcore.jackett import Jackett
from mcore.jackett_gate import Gate, Deferred, AuthRequired
from mcore.source_index import SourceIndex
from mcore.store import Store
from mcore.sources import resolve
from unittest.mock import AsyncMock


def test_gate_shared_across_instances_and_survives_restart(tmp_path):
    now = [1000]
    a, b = (Gate(tmp_path, clock=lambda: now[0]) for _ in range(2))
    with a.request('rutracker'):
        with pytest.raises(Deferred):
            with b.request('rutracker'):
                pytest.fail('concurrent request admitted')
        with b.request('kinozal'):
            pass
    with pytest.raises(Deferred):
        with b.request('rutracker'):
            pass
    now[0] += 3
    with pytest.raises(AuthRequired):
        with b.request('rutracker'):
            raise AuthRequired('captcha')
    restored = Gate(tmp_path, clock=lambda: now[0])
    with pytest.raises(Deferred) as error:
        with restored.request('rutracker'):
            pass
    assert error.value.reason == 'auth' and error.value.seconds == 300
    now[0] += 300
    with restored.request('rutracker'):
        pass


def test_cancelled_request_releases_lease_and_crashed_lease_expires(tmp_path):
    now = [1000]
    gate = Gate(tmp_path, clock=lambda: now[0])
    with pytest.raises(asyncio.CancelledError):
        with gate.request('rutracker'):
            raise asyncio.CancelledError()
    now[0] += 3
    with gate.request('rutracker'):
        pass
    with gate.db() as db:
        db.execute("UPDATE admission SET owner='crashed',lease=1100,due=0")
    with pytest.raises(Deferred):
        with gate.request('rutracker'):
            pass
    now[0] = 1101
    with gate.request('rutracker'):
        pass


def test_auth_download_blocks_search_other_download_and_monitor_gate(tmp_path):
    key = tmp_path/'key'
    key.write_text('test')
    calls = []
    def reply(request):
        calls.append(request.url.path)
        return httpx.Response(500, text='Введите код подтверждения')
    async def run():
        adapter = Jackett(dict(url='http://jackett',api_key_file=str(key),state_dir=str(tmp_path)))
        await adapter.client.aclose()
        adapter.client = httpx.AsyncClient(transport=httpx.MockTransport(reply))
        try:
            with pytest.raises(AuthRequired):
                await adapter.download('http://jackett/dl/rutracker/a')
            with pytest.raises(Deferred):
                await adapter.search('rutracker','movie')
            with pytest.raises(Deferred):
                await adapter.download('http://jackett/dl/rutracker/b')
            with pytest.raises(Deferred):
                with Gate(tmp_path).request('rutracker'):
                    pass
            assert calls == ['/dl/rutracker/a']
        finally:
            await adapter.client.aclose()
    asyncio.run(run())


def test_deferred_index_job_preserves_error_attempts_and_manifest(tmp_path):
    store = Store(tmp_path)
    with store.connect() as db:
        db.execute("INSERT INTO source_index_jobs(release,due,attempts,error) VALUES ('r',0,2,'previous')")
    async def start(rid):
        raise Deferred(300,'auth')
    index = SourceIndex(store, None, SimpleNamespace(), start)
    asyncio.run(index.index({'release':'r','attempts':2}))
    with store.connect() as db:
        row = db.execute('SELECT * FROM source_index_jobs').fetchone()
        assert row['attempts'] == 2 and row['error'] == 'previous' and row['due'] > 0


def test_known_magnet_does_not_spend_torrent_download_quota():
    download = AsyncMock(side_effect=AssertionError('No torrent request needed'))
    catalog = SimpleNamespace(jackett=SimpleNamespace(download=download))
    item = {'magnet':'magnet:?xt=urn:btih:'+'a'*40, 'download':'http://jackett/dl/rutracker/old'}
    assert asyncio.run(resolve(catalog,item)) == item['magnet']
    download.assert_not_awaited()
