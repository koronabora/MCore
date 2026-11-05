import asyncio
import pytest
from mcore.jackett_gate import Gate, Deferred
from mcore.priority import background_work, user_work


def test_background_lanes_alternate_after_user_across_gate_instances(tmp_path):
    async def check():
        gate=Gate(tmp_path,interval=0)
        order=[]
        async def operation(name):
            order.append(name)
        def spawn(name,lane):
            with background_work(lane):
                return asyncio.create_task(Gate(tmp_path,interval=0).run('r',lambda:operation(name)))
        with gate.request('r'):
            tasks=[spawn('catalog1','catalog'),spawn('catalog2','catalog'),
                   spawn('source1','source'),spawn('source2','source')]
            with user_work():
                tasks.append(asyncio.create_task(gate.run('r',lambda:operation('user'))))
            await asyncio.sleep(0)
            assert order==[]
            # Provider isolation: another tracker is not held by this queue.
            with gate.request('other'): pass
        try:
            await asyncio.wait_for(asyncio.gather(*tasks),8)
            assert order==['user','catalog1','source1','catalog2','source2']
            with gate.db() as db:
                assert db.execute('SELECT count(*) FROM background_waiters').fetchone()[0]==0
                assert db.execute('SELECT count(*) FROM user_waiters').fetchone()[0]==0
                assert dict(db.execute('SELECT lane,admitted FROM background_admissions'))=={'catalog':2,'source':2}
        finally:
            for task in tasks: task.cancel()
            await asyncio.gather(*tasks,return_exceptions=True)
    asyncio.run(check())


def test_cancelled_background_waiter_and_expired_ticket_release_turn(tmp_path):
    async def check():
        gate=Gate(tmp_path,interval=0)
        with gate.request('r'):
            with background_work('source'):
                task=asyncio.create_task(gate.run('r',lambda:asyncio.sleep(0)))
            await asyncio.sleep(0)
            task.cancel()
            await asyncio.gather(task,return_exceptions=True)
        with gate.db() as db:
            assert db.execute('SELECT count(*) FROM background_waiters').fetchone()[0]==0
            db.execute("INSERT INTO background_waiters VALUES ('crash','r','source',0,1)")
        with background_work('catalog'):
            await gate.run('r',lambda:asyncio.sleep(0))
        with gate.db() as db:
            assert db.execute('SELECT count(*) FROM background_waiters').fetchone()[0]==0
    asyncio.run(check())


@pytest.mark.parametrize('reason',['auth','unavailable'])
def test_background_waiting_preserves_provider_backoff(tmp_path,reason):
    async def check():
        gate=Gate(tmp_path,interval=0,clock=lambda:100)
        with gate.db() as db:
            db.execute('INSERT INTO admission(provider,due,reason) VALUES (?,?,?)',('r',200,reason))
        with background_work('source'):
            with pytest.raises(Deferred) as caught:
                await gate.run('r',lambda:pytest.fail('backoff bypassed'))
        assert caught.value.reason==reason and caught.value.seconds==100
        with gate.db() as db:
            assert db.execute('SELECT count(*) FROM background_waiters').fetchone()[0]==0
            assert db.execute('SELECT due FROM admission').fetchone()[0]==200
    asyncio.run(check())


def test_admitted_operation_deferral_is_not_replayed(tmp_path):
    async def check():
        gate=Gate(tmp_path,interval=0)
        calls=[]
        async def operation():
            calls.append(1)
            raise Deferred(2)
        with background_work('source'):
            with pytest.raises(Deferred): await gate.run('r',operation)
        assert calls==[1]
        with gate.request('r'): pass
    asyncio.run(check())
