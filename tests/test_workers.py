import asyncio
import json
import sqlite3
from mcore.workers import supervise
from mcore.health import findings


def test_queue_recovers_after_sqlite_failure_and_cancels_cleanly(tmp_path):
    async def check():
        calls = 0
        recovered = asyncio.Event()
        cleaned = asyncio.Event()
        async def runner():
            nonlocal calls
            calls += 1
            if calls == 1:
                raise sqlite3.OperationalError('unable to open database file')
            try:
                recovered.set()
                await asyncio.Event().wait()
            finally:
                cleaned.set()
        task = asyncio.create_task(supervise('test', runner, tmp_path, retry_base=.01, heartbeat=.01))
        try:
            await asyncio.wait_for(recovered.wait(), 1)
            state = json.loads((tmp_path/'worker-test.json').read_text())
            assert state['status'] == 'running' and state['failures'] == 1
            assert calls == 2
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        assert cleaned.is_set()
        assert json.loads((tmp_path/'worker-test.json').read_text())['status'] == 'stopped'
    asyncio.run(check())


def test_health_detects_dead_worker_even_when_api_is_alive():
    snapshot = {'service': {'ActiveState': 'active'}, 'api_ok': True,
                'workers': {'catalog': {'status': 'running', 'updated': 1},
                            'source-index': {'status': 'retrying', 'updated': 100}}}
    problems = findings(snapshot, {}, 100)
    assert 'worker:catalog' in problems and 'worker:source-index' in problems
