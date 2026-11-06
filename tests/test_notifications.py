import asyncio
import json
from pathlib import Path

import httpx
import pytest

from mcore.health import Alerts, TrackerChecks, findings, report, save_json
from mcore.notifications import DeliveryError, Telegram, chunks, command_reply


def test_alerts_retry_delivery_survive_restart_and_require_recovery_confirmation(tmp_path):
    alerts = Alerts({}, reminder=100)
    alerts.observe({'disk': 'No space'}, 1)
    assert not list(alerts.pending(1))
    alerts.observe({'disk': 'No space'}, 2)
    assert list(alerts.pending(2)) == [('disk', False, '⚠️ MCore: No space')]
    # Failed Telegram sends must not acknowledge the incident.
    save_json(tmp_path/'state.json', alerts.state)
    restored = Alerts(json.loads((tmp_path/'state.json').read_text()), reminder=100)
    assert list(restored.pending(3))
    restored.delivered('disk', False, 3)
    assert not list(restored.pending(4))
    assert list(restored.pending(104))
    restored.observe({}, 105)
    assert not list(restored.pending(105))
    restored.observe({}, 106)
    assert list(restored.pending(106))[0][1] is True
    restored.delivered('disk', True, 106)
    assert not restored.state


def test_temporary_problem_never_produces_recovery_message():
    alerts = Alerts({})
    alerts.observe({'api': 'down'}, 1)
    alerts.observe({}, 2)
    assert not alerts.state and not list(alerts.pending(2))


def test_tracker_auth_failure_and_success_and_shared_gateway_deferral(tmp_path):
    key = tmp_path/'key'
    key.write_text('secret')
    state, calls = {}, []
    stage = {'value': 'busy'}
    def respond(request):
        calls.append(request.url.path)
        if request.url.path == '/health':
            return httpx.Response(200, json={'busy': stage['value']=='busy', 'retry_after': 0})
        assert request.url.params['apikey'] == 'secret'
        if stage['value'] == 'auth':
            return httpx.Response(200, json={'Indexers':[{'Error':'Введите код подтверждения secret'}], 'Results':[]})
        return httpx.Response(200, json={'Indexers':[], 'Results':[]})
    checker = TrackerChecks({'providers':['rutracker'], 'jackett':{'api_key_file':str(key), 'url':'http://jackett', 'flaresolverr_url':'http://gate/v1'}}, state)
    checker.gate.clock = lambda: 1001
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            await checker.check(client, 1000)
            assert calls == ['/health'] and 'checked' not in state['rutracker']
            stage['value'] = 'auth'
            await checker.check(client, 1001)
            assert state['rutracker']['status'] == 'auth'
            assert 'secret' not in json.dumps(state)
            calls.clear()
            await checker.check(client, 1100)
            assert not calls
            stage['value'] = 'busy'
            await checker.check(client, 2000)
            assert state['rutracker']['status'] == 'auth'  # no false recovery
            stage['value'] = 'ok'
            checker.gate.clock = lambda: 2001
            await checker.check(client, 2001)
            assert state['rutracker']['status'] == 'ok'
            assert state['rutracker']['success'] == 2001  # zero results is a valid search
    asyncio.run(run())


def test_tracker_failure_does_not_reuse_old_result_count(tmp_path):
    key = tmp_path/'key'
    key.write_text('secret')
    state = {'rutracker': {'status':'ok','results':34,'checked':1,'success':1}}
    checker = TrackerChecks({'providers':['rutracker'], 'jackett':{'api_key_file':str(key), 'url':'http://jackett'}}, state)
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(503))) as client:
            await checker.check(client, 2000)
    asyncio.run(run())
    assert state['rutracker']['status'] == 'error'
    assert state['rutracker']['success'] == 1
    assert state['rutracker'].get('results') is None


def test_shared_search_success_prevents_probe_starvation_without_hiding_auth_failure(tmp_path):
    from mcore.jackett_gate import Gate, AuthRequired
    producer = Gate(tmp_path, clock=lambda: 2000)
    state = {'rutracker': {'status':'error','checked':1,'message':'old HTTP 404'}}
    checker = TrackerChecks({'state_dir':str(tmp_path),'providers':['rutracker'],
                             'jackett':{'url':'http://jackett'}},state)
    def forbidden(request):
        raise AssertionError('Fresh production search must avoid an extra probe')
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(forbidden)) as client:
            producer.observe('rutracker','ok',12)
            await checker.check(client,2001)
            assert state['rutracker']['status']=='ok'
            assert state['rutracker']['checked']==2000 and state['rutracker']['results']==12
            producer.clock=lambda:2002
            with pytest.raises(AuthRequired):
                with producer.request('rutracker'):
                    raise AuthRequired('captcha')
            await checker.check(client,2003)
            assert state['rutracker']['status']=='auth' and 'results' not in state['rutracker']
            # A late older success must not hide a newer auth failure.
            producer.clock=lambda:1999
            producer.observe('rutracker','ok',50)
            await checker.check(client,2004)
            assert state['rutracker']['status']=='auth'
            assert state['rutracker']['success']==2000
    asyncio.run(run())


def test_authorization_ignores_other_chats_bots_and_noncommands():
    snapshot = {'time':100, 'problems':{'api':'down'}}
    def update(chat, text, bot=False):
        return {'message':{'chat':{'id':chat}, 'text':text, 'from':{'is_bot':bot}}}
    assert command_reply(update(12,'/alerts'), 99, snapshot) is None
    assert command_reply(update(99,'/alerts',True), 99, snapshot) is None
    assert command_reply(update(99,'hello'), 99, snapshot) is None
    assert 'down' in command_reply(update(99,'/alerts@mybot'), 99, snapshot)
    assert '/trackers' in command_reply(update(99,'/start'),99,snapshot)


def test_unicode_chunking_and_plain_text_telegram_delivery():
    text = '🎬'*4000+'<movie & title>'
    parts = list(chunks(text))
    assert ''.join(parts) == text
    assert all(len(part.encode('utf-16-le'))//2 <= 3800 for part in parts)
    received = []
    def respond(request):
        received.append(json.loads(request.content))
        return httpx.Response(200,json={'ok':True,'result':{'message_id':1}})
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            await Telegram(client,'123:secret',99).send(text)
    asyncio.run(run())
    assert all(r['chat_id']==99 and 'parse_mode' not in r for r in received)
    assert ''.join(r['text'] for r in received) == text


def test_telegram_rate_limit_is_respected_and_secrets_not_propagated():
    calls = []
    def respond(request):
        calls.append(request)
        return httpx.Response(429,json={'ok':False,'parameters':{'retry_after':60}})
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            bot = Telegram(client,'123:secret',99)
            for _ in range(2):
                with pytest.raises(DeliveryError) as caught:
                    await bot.send('test')
                assert 'secret' not in str(caught.value)
            assert len(calls)==1
    asyncio.run(run())


def test_telegram_transport_exception_hides_token():
    def respond(request):
        raise httpx.ConnectError(str(request.url))
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            with pytest.raises(DeliveryError) as caught:
                await Telegram(client,'123:secret',99).send('test')
            assert 'secret' not in str(caught.value)
            assert caught.value.__suppress_context__
    asyncio.run(run())


def test_disk_errors_stalled_work_and_readonly_monitor_data():
    snapshot = {'time':5000, 'service':{'ActiveState':'active'}, 'api_ok':True,
                'volumes':[{'path':'/','device':1,'free':0}, {'path':'/cache','device':1,'free':0}],
                'queues':{'updated':5000,'rows':[{'kind':'detail','ready':1,'last_success':1}]},
                'trackers':{}, 'torrents':{'stale':False,'rows':[]}}
    problems = findings(snapshot, {'started':1}, 5000)
    assert set(problems)=={'disk:/','queue:detail'}
    snapshot['queues']['rows'][0]['ready'] = 0
    assert 'queue:detail' not in findings(snapshot, {'started':1},5000)


def test_torrent_report_uses_actual_percent_and_hides_stale_speeds():
    snapshot = {'time':100, 'torrents':{'stale':False,'rows':[dict(name='Movie',percent=42.5,download_rate=2048)]}}
    assert '42.5%' in report(snapshot,'torrents')
    assert '2.0 KiB' in report(snapshot,'torrents')
    snapshot['torrents']['stale'] = True
    assert '2.0 KiB' not in report(snapshot,'torrents')


def test_command_polling_persists_offset_and_replies_only_to_allowed_chat(tmp_path, monkeypatch):
    from mcore import notifications
    monkeypatch.setattr(notifications, 'Collector', lambda *args: None)
    watcher = notifications.Watcher({'providers':[]},{},tmp_path,'unused')
    watcher.snapshot = {'time':100,'problems':{'api':'API failed'}}
    sent, offsets = [], []
    def respond(request):
        payload = json.loads(request.content)
        if request.url.path.endswith('/sendMessage'):
            sent.append(payload)
            return httpx.Response(200,json={'ok':True,'result':{}})
        offsets.append(payload['offset'])
        if payload['offset']:
            raise asyncio.CancelledError()
        return httpx.Response(200,json={'ok':True,'result':[
            {'update_id':10,'message':{'chat':{'id':7},'text':'/alerts'}},
            {'update_id':11,'message':{'chat':{'id':99},'text':'/alerts'}}]})
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            with pytest.raises(asyncio.CancelledError):
                await watcher.command_loop(Telegram(client,'123:secret',99))
    asyncio.run(run())
    assert offsets == [0,12]
    assert len(sent)==1 and sent[0]['chat_id']==99 and 'API failed' in sent[0]['text']
    assert json.loads((tmp_path/'state.json').read_text())['offset']==12


def test_monitor_loop_retries_failed_alert_then_sends_recovery(tmp_path, monkeypatch):
    from mcore import notifications
    monkeypatch.setattr(notifications, 'Collector', lambda *args: None)
    watcher = notifications.Watcher({'providers':[]},{},tmp_path,'unused')
    watcher.state['summary_sent'] = 10**12
    count, attempts = [0], []
    clock = [1000]
    monkeypatch.setattr(notifications.time, 'time', lambda: clock[0])
    async def sample():
        count[0] += 1
        return {'problems':{'disk':'No space'} if count[0]<=3 else {}}
    async def sleep(_):
        clock[0] += 60
        if count[0]>=14:
            raise asyncio.CancelledError()
    class Bot:
        async def send(self,text):
            attempts.append(text)
            if len(attempts)==1:
                raise DeliveryError('offline')
    watcher.sample = sample
    monkeypatch.setattr(notifications.asyncio,'sleep',sleep)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(watcher.monitor_loop(Bot()))
    assert len(attempts)==3
    assert attempts[0]==attempts[1]
    assert 'устранена' in attempts[2]
    assert not json.loads((tmp_path/'state.json').read_text())['alerts']


def test_journal_samples_include_source_time_repeats_and_redact_secrets():
    from mcore.health import journal_summary, redact_log
    secret = '123456:ABCdefghijklmnopqrstuvwxyz_123456789'
    raw = '\n'.join(json.dumps(row) for row in [
        {'MESSAGE':'all good','PRIORITY':'6'},
        {'MESSAGE':'Error: GET https://host/path?apikey=hidden password="my password" '+secret,
         'PRIORITY':'3','_SYSTEMD_UNIT':'mcore.service','__REALTIME_TIMESTAMP':'100000000'},
        {'MESSAGE':'Error: GET https://host/path?apikey=hidden password="my password" '+secret,
         'PRIORITY':'3','_SYSTEMD_UNIT':'mcore.service','__REALTIME_TIMESTAMP':'101000000'}])
    count, samples = journal_summary(raw,'mcore',[secret])
    assert count==2 and len(samples)==1
    assert samples[0]['source']=='mcore.service' and samples[0]['time']==101
    assert samples[0]['repeats']==2
    assert all(s not in samples[0]['text'] for s in ('hidden','my password',secret))
    assert 'very-secret' not in redact_log('Cookie: session=very-secret')
    assert 'very-secret' not in redact_log('Authorization: Bearer very-secret')
    assert 'very-secret' not in redact_log('https://user:very-secret@host/path')


def test_journal_only_keeps_latest_bounded_samples():
    from mcore.health import journal_summary
    raw = '\n'.join(json.dumps({'MESSAGE':f'Error: {i} '+'x'*1000,'PRIORITY':3}) for i in range(20))
    count, samples = journal_summary(raw,'mcore')
    assert count==20 and len(samples)==5
    assert samples[0]['text'].startswith('Error: 15')
    assert all(len(r['text'])<=600 for r in samples)


def test_formatted_alerts_show_actual_errors_as_literal_preformatted_text():
    from mcore.telegram_views import report, alert_message
    snapshot = {'time':100, 'problems':{'journal:mcore':'Ошибок: 1'},
                'journal_samples':{'mcore':[{'time':99,'source':'mcore.service','text':'OSError: <disk> & full','repeats':2}]}}
    for result in (report(snapshot,'alerts'), alert_message([('journal:mcore',False,'⚠️ Ошибок: 1')],snapshot)):
        assert 'OSError: <disk> & full' in result and 'mcore.service' in result and '×2' in result
        entity = next(e for e in result.entities if e['type']=='pre')
        encoded = result.encode('utf-16-le')
        assert encoded[entity['offset']*2:(entity['offset']+entity['length'])*2].decode('utf-16-le')=='OSError: <disk> & full'


def test_rich_entities_remain_valid_across_unicode_message_chunks():
    from mcore.telegram_views import Message, length
    message = Message()
    message.line('🎬 Заголовок', 'bold')
    message.line('🎥 <raw & text> '*700, 'pre')
    text = message.done()
    received = []
    def respond(request):
        received.append(json.loads(request.content))
        return httpx.Response(200,json={'ok':True,'result':{}})
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            await Telegram(client,'123:secret',99).send(text)
    asyncio.run(run())
    assert len(received)>1 and ''.join(p['text'] for p in received)==text
    for part in received:
        assert 'parse_mode' not in part
        for entity in part['entities']:
            assert 0<=entity['offset']<entity['offset']+entity['length']<=length(part['text'])
            data = part['text'].encode('utf-16-le')
            assert data[entity['offset']*2:(entity['offset']+entity['length'])*2].decode('utf-16-le')
