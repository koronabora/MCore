import asyncio
import json
import logging
import pytest
from mcore.health import Alerts, findings
from mcore.catalog import Catalog
from mcore.jackett_gate import Deferred


def test_noisy_failures_require_duration_and_stable_recovery_across_restart():
    alerts=Alerts({},delays={'tracker':600},recovery_delay=600)
    for now in (0,60,120): alerts.observe({'tracker:r':'temporary'},now)
    assert not list(alerts.pending(120))
    alerts.observe({},180)
    assert not alerts.state
    for now in (300,360,900): alerts.observe({'tracker:r':'persistent'},now)
    pending=list(alerts.pending(900)); assert len(pending)==1 and not pending[0][1]
    alerts.delivered('tracker:r',False,900)
    alerts=Alerts(json.loads(json.dumps(alerts.state)),delays={'tracker':600},recovery_delay=600)
    for now in (960,1020,1200): alerts.observe({},now)
    assert not list(alerts.pending(1200))
    alerts.observe({'tracker:r':'flap'},1260)
    assert not list(alerts.pending(1260))
    for now in (1320,1380,1920): alerts.observe({},now)
    assert list(alerts.pending(1920))==[('tracker:r',True,'✅ Проблема устранена: flap')]


def test_critical_alerts_remain_prompt_and_failed_delivery_is_retried():
    alerts=Alerts({},delays={'collection':900},recovery_delay=600)
    for now in (0,60): alerts.observe({'service':'down','collection':'read failed'},now)
    assert list(alerts.pending(60))==[('service',False,'⚠️ MCore: down')]
    assert list(alerts.pending(61))==[('service',False,'⚠️ MCore: down')]


def test_public_route_and_dependent_recheck_have_separate_thresholds():
    snapshot=dict(service={'ActiveState':'active'},api_ok=False,local_api_ok=True,api_error='ConnectTimeout',
                  queues={'updated':4000,'rows':[dict(kind=k,ready=2,last_success=100) for k in ('detail','recheck')]})
    result=findings(snapshot,{'started':1},4000)
    assert set(result)=={'public-route','queue:detail'}
    snapshot.update(local_api_ok=False)
    snapshot['queues']['updated']=11000
    assert set(findings(snapshot,{'started':1},11000))=={'api','queue:detail','queue:recheck'}


def test_cached_queue_snapshot_survives_transient_read_failure_and_deduplicates():
    snapshot=dict(service={'ActiveState':'active'},api_ok=True,errors=[],queues={'updated':1000,'error':'interrupted'})
    assert not findings(snapshot,{},1060)
    snapshot['errors']=['База: interrupted']
    problems=findings(snapshot,{},1300)
    assert 'queues' in problems and 'collection' not in problems
    snapshot['errors'].append('systemctl: failed')
    assert 'collection' in findings(snapshot,{},1300)


def test_expected_background_deferral_is_not_logged_as_traceback(caplog):
    async def check():
        catalog=Catalog.__new__(Catalog); catalog.refresh_tasks=set()
        async def deferred(): raise Deferred(60,'unavailable')
        async def broken(): raise RuntimeError('actual failure')
        with caplog.at_level(logging.ERROR):
            await catalog.background('deferred',{},deferred)
            assert not caplog.records
            await catalog.background('broken',{},broken)
            assert len(caplog.records)==1 and caplog.records[0].exc_info
    asyncio.run(check())


def test_legacy_state_starts_duration_at_first_new_observation():
    state={'queues':dict(count=20,clear=0,sent=0,notified=False,message='old')}
    alerts=Alerts(state,delays={'queues':900},recovery_delay=600)
    alerts.observe({'queues':'old'},1000)
    assert not list(alerts.pending(1000))
    alerts.observe({'queues':'old'},1900)
    assert list(alerts.pending(1900))


def test_collector_failure_requires_continuous_failure_window(tmp_path, monkeypatch):
    from mcore import notifications
    monkeypatch.setattr(notifications, 'Collector', lambda *args: None)
    watcher=notifications.Watcher({'providers':[]},{},tmp_path,'unused')
    watcher.state['summary_sent']=10**12
    clock=[10000]; count=[0]; sent=[]
    monkeypatch.setattr(notifications.time,'time',lambda:clock[0])
    async def sample():
        count[0]+=1
        # A good sample must reset an almost-complete failure window.
        if count[0]==15: return {'problems':{}}
        raise OSError('read failed')
    async def sleep(_):
        if count[0]>=31: raise asyncio.CancelledError()
        clock[0]+=60
    class Bot:
        async def send(self,text): sent.append((clock[0],text))
    watcher.sample=sample
    monkeypatch.setattr(notifications.asyncio,'sleep',sleep)
    with pytest.raises(asyncio.CancelledError): asyncio.run(watcher.monitor_loop(Bot()))
    assert len(sent)==1 and sent[0][0]==11800
