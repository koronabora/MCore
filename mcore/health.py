"""Independent, read-only health checks. No catalog constructors or migrations."""
import importlib.util
import json
import os
import re
from pathlib import Path
import ssl
import subprocess
import time

import httpx
from . import tracker_control
from .jackett_gate import Gate, Deferred, AuthRequired, is_auth


def redact_log(value, secrets=()):
    text = str(value)
    for secret in sorted((s for s in secrets if s), key=len, reverse=True):
        text = text.replace(secret, '[скрыто]')
    text = re.sub(r'\d{5,}:[A-Za-z0-9_-]{20,}', '[токен скрыт]', text)
    text = re.sub(r'''(?i)["']?\b(?:authorization|proxy-authorization|cookie|set-cookie)["']?\s*[:=].*''', '[заголовок скрыт]', text)
    text = re.sub(r'''(?i)(["']?(?:password|passwd|token|api[_-]?key|secret)["']?\s*[:=]\s*)(?:"[^"]*"|'[^']*'|[^\s,;]+)''', r'\1[скрыто]', text)
    text = re.sub(r'(https?://)[^/\s@]+@', r'\1[скрыто]@', text)
    text = re.sub(r'(https?://[^\s?]+)\?[^\s]+', r'\1?[параметры скрыты]', text)
    text = ''.join(c for c in text if c in '\n\t' or ord(c) >= 32)
    return text[:600]


def journal_summary(output, group, secrets=()):
    count, samples = 0, []
    for line in output.splitlines():
        entry = json.loads(line)
        message = str(entry.get('MESSAGE', ''))
        if not (int(entry.get('PRIORITY', 6)) <= 3 or (group == 'mcore' and any(word in message.lower() for word in ('error:', 'traceback (most recent call last)', 'failed to', 'exception:')))):
            continue
        count += 1
        safe = redact_log(message, secrets)
        source = redact_log(entry.get('_SYSTEMD_UNIT') or entry.get('SYSLOG_IDENTIFIER') or group, secrets)[:80]
        timestamp = int(entry.get('__REALTIME_TIMESTAMP', 0))/1_000_000
        if samples and samples[-1]['text'] == safe and samples[-1]['source'] == source:
            samples[-1].update(repeats=samples[-1]['repeats']+1, time=timestamp)
        else:
            samples.append(dict(text=safe, source=source, time=timestamp, repeats=1))
    return count, samples[-5:]


def save_json(path, value):
    path = Path(path)
    temporary = path.with_suffix('.tmp')
    with temporary.open('w', encoding='utf-8') as file:
        os.chmod(temporary, 0o600)
        json.dump(value, file, ensure_ascii=False)
        file.flush()
        os.fsync(file.fileno())
    temporary.replace(path)


def read_json(path):
    try:
        return json.loads(Path(path).read_text())
    except FileNotFoundError:
        return {}


class TrackerChecks:
    def __init__(self, config, state, interval=900):
        self.config, self.state = config, state
        self.interval = max(300, interval)
        self.providers = config.get('providers', [])
        self.started = time.time()
        self.gate = Gate(config.get('state_dir'), config.get('jackett', {}).get('request_interval', 3))

    async def check(self, client, now):
        """One actual Jackett query per tick; defer while the shared solver is busy."""
        for provider, observed in self.gate.observations().items():
            if provider not in self.providers:
                continue
            row = self.state.setdefault(provider, {})
            if observed['checked'] <= row.get('checked', 0):
                continue
            row.update(checked=observed['checked'], status=observed['status'],
                       deferred='', deferred_since=0)
            if observed['status'] == 'ok':
                row.update(success=observed['checked'], results=observed['results'],
                           message='Подтверждён успешный поиск через Jackett')
            else:
                row.pop('results', None)
                row['message'] = 'Нужна авторизация/капча в Jackett' if observed['status']=='auth' else 'Ошибка обращения к Jackett'
        if tracker_control.paused():
            return
        settings = self.config.get('jackett')
        if not settings:
            return
        candidates = [p for p in self.providers if self.state.get(p, {}).get('checked', 0)+self.interval <= now]
        if not candidates:
            return
        provider = min(candidates, key=lambda p: self.state.get(p, {}).get('attempted', 0))
        settings = {**settings, **settings.get('endpoints', {}).get(provider, {})}
        row = self.state.setdefault(provider, {})
        row['attempted'] = now
        try:
            gate = settings.get('flaresolverr_url')
            if gate:
                response = await client.get(gate.rsplit('/', 1)[0]+'/health', timeout=5)
                response.raise_for_status()
                status = response.json()
                if status.get('busy') or status.get('retry_after'):
                    row['deferred'] = 'Шлюз занят или выдерживает паузу'
                    row.setdefault('deferred_since', now)
                    return
            key = Path(settings['api_key_file']).read_text().strip()
            indexer = settings.get('indexers', {}).get(provider, 'kinozal-magnet' if provider == 'kinozal' else provider)
            tracker_control.check()
            with self.gate.request(provider):
                response = await client.get(settings['url'].rstrip('/')+'/api/v2.0/indexers/'+indexer+'/results',
                                            params={'apikey': key, 'Query': 'Пробуждение силы', 'Category': '2000,5000'}, timeout=80)
                response.raise_for_status()
                data = response.json()
                errors = ' '.join(str(i.get('Error') or '') for i in data.get('Indexers', []))
                if is_auth(errors):
                    raise AuthRequired('Jackett authentication required')
                if errors.strip() or not isinstance(data.get('Results'), list):
                    raise ValueError('Jackett indexer unavailable')
                row.update(status='ok', message='Поиск через Jackett выполнен', results=len(data['Results']), success=now)
                self.gate.observe(provider, 'ok', len(data['Results']))
        except (Deferred, tracker_control.TrackerPaused):
            row['deferred'] = 'Запросы приостановлены или трекер занят'
            row.setdefault('deferred_since', now)
            return
        except AuthRequired:
            row.update(status='auth', message='Нужна авторизация/капча в Jackett')
        except httpx.HTTPStatusError as error:
            row.update(status='error', message=f'Jackett/шлюз: HTTP {error.response.status_code}')
        except (httpx.HTTPError, OSError, ValueError, TypeError, AttributeError):
            row.update(status='error', message='Проверка Jackett/шлюза недоступна')
        if row.get('status') != 'ok':
            row.pop('results', None)
        row.update(checked=now, deferred='', deferred_since=0)


class Collector:
    def __init__(self, config, script):
        spec = importlib.util.spec_from_file_location('mcore_top_health', script)
        self.top = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.top)
        self.monitor = self.top.Monitor(config, self.top.network_interface(), 300)
        self.config = config
        self.secret_files = [config.get('jackett', {}).get('api_key_file'), '/etc/mcore/telegram-token']
        self.secret_files.extend(s.get('api_key_file') for s in config.get('jackett', {}).get('endpoints', {}).values())

    def sample(self):
        snapshot = self.monitor.sample()
        snapshot['inodes'] = []
        for volume in snapshot['volumes']:
            try:
                stat = os.statvfs(volume['path'])
                volume['device'] = os.stat(volume['path']).st_dev
                snapshot['inodes'].append(dict(path=volume['path'], total=stat.f_files, free=stat.f_favail))
            except OSError:
                snapshot['errors'].append('Не удалось проверить inode')
        # Requests need TLS verification even on localhost. No admin credentials.
        try:
            context = ssl.create_default_context(cafile=self.config['tls_cert'])
            url = httpx.URL(self.config['public_url'].rstrip('/')+'/v1/home')
            with httpx.Client(verify=context, trust_env=False, timeout=5) as client:
                try:
                    response = client.get(url)
                    snapshot['api_ok'] = response.status_code == 401
                    if not snapshot['api_ok']:
                        snapshot['api_error'] = 'HTTP '+str(response.status_code)
                except httpx.HTTPError as error:
                    snapshot.update(api_ok=False, api_error=type(error).__name__)
                if not snapshot['api_ok']:
                    local = client.get(url.copy_with(host='127.0.0.1'),headers={'Host':url.netloc.decode()},
                                       extensions={'sni_hostname':url.host})
                    snapshot['local_api_ok'] = local.status_code == 401
        except (httpx.HTTPError, OSError, ValueError):
            snapshot['api_ok'] = False
        snapshot['journal_errors'] = {}
        snapshot['journal_samples'] = {}
        secrets = []
        for path in self.secret_files:
            if path:
                try:
                    secrets.append(Path(path).read_text().strip())
                except OSError:
                    pass
        for key, selection in (('mcore', ['-u', 'mcore', '-u', 'mcore-solver-gate']), ('kernel', ['-k', '-p', 'err'])):
            try:
                result = subprocess.run(['journalctl', *selection, '--since=-5min', '-n', '100', '-o', 'json', '--no-pager'],
                                        capture_output=True, text=True, timeout=3, check=True)
                count, samples = journal_summary(result.stdout, key, secrets)
                snapshot['journal_errors'][key] = count
                snapshot['journal_samples'][key] = samples
            except (OSError, subprocess.SubprocessError, ValueError, TypeError):
                snapshot['errors'].append('Не удалось прочитать журнал '+key)
        if self.monitor.queues.thread:
            self.monitor.queues.thread.join(timeout=6.1)
        snapshot['queues'] = self.monitor.queues.snapshot()
        snapshot['workers'] = {}
        for name in ('catalog', 'source-index'):
            try:
                snapshot['workers'][name] = read_json(Path(self.config['state_dir']) / ('worker-'+name+'.json'))
            except (OSError, ValueError):
                snapshot['workers'][name] = {}
        return snapshot

    def close(self):
        self.monitor.disk.close()
        self.monitor.queues.close()


def findings(snapshot, settings, now):
    problems = {}
    if snapshot.get('service', {}).get('ActiveState') != 'active':
        problems['service'] = 'MCore остановлен или служба завершилась с ошибкой'
    if not snapshot.get('api_ok'):
        if snapshot.get('local_api_ok'):
            problems['public-route'] = 'Публичный HTTPS недоступен с сервера ('+snapshot.get('api_error','ошибка')+'); локальный API отвечает'
        else:
            problems['api'] = 'HTTPS API MCore не отвечает ожидаемым образом'
    for name, worker in snapshot.get('workers', {}).items():
        if worker.get('status') != 'running' or now-worker.get('updated', 0) > 90:
            problems['worker:'+name] = 'Фоновый работник '+name+' не работает или восстанавливается'
    devices = set()
    for row in snapshot.get('volumes', []):
        device = row.get('device', row['path'])
        if device in devices:
            continue
        devices.add(device)
        if row['free'] < settings.get('disk_free_gib', 10)*1024**3:
            problems['disk:'+row['path']] = f"Мало места на {row['path']}: {row['free']/1024**3:.1f} GiB"
    for row in snapshot.get('inodes', []):
        if row['total'] and row['free']/row['total'] < .01:
            problems['inode:'+row['path']] = 'Заканчиваются inode: '+row['path']
    system = snapshot.get('system', {})
    if system.get('memory_total') and system['memory_available']/system['memory_total'] < .05:
        problems['memory'] = 'Свободно менее 5% оперативной памяти'
    if (snapshot.get('rates', {}).get('cpu') or 0) >= 95:
        problems['cpu'] = 'Загрузка CPU не ниже 95%'
    for name, count in snapshot.get('journal_errors', {}).items():
        if count:
            problems['journal:'+name] = f'Ошибки в журнале {name} за последние 5 минут: {count} (до 100 последних записей)'
    queues = snapshot.get('queues', {})
    queue_stale = not queues.get('updated') or now-queues.get('updated', 0) > 180
    if queue_stale:
        problems['queues'] = 'Нет свежего снимка очередей (ошибка чтения/сбора)'
    errors = snapshot.get('errors', [])
    if errors and not (queue_stale and all(str(error).startswith('База:') for error in errors)):
        problems['collection'] = 'Ошибка сбора системной статистики или чтения базы'
    gate = queues.get('gateway', {})
    if gate.get('unavailable') or gate.get('failures', 0) >= 3:
        problems['gateway'] = 'Solver-шлюз недоступен или повторно не проходит проверку трекера'
    for row in queues.get('rows', []):
        threshold = settings.get('stall_seconds', 3600)
        # Rechecks are a subset of detail jobs, not an independent worker.
        if row['kind']=='recheck':
            threshold = settings.get('recheck_stall_seconds',3*threshold)
        if row.get('ready') and now-max(row.get('last_success') or 0, settings.get('started', now)) >= threshold:
            problems['queue:'+row['kind']] = 'Очередь '+row['kind']+': есть готовые задания, давно нет успешных завершений'
    for provider, row in snapshot.get('trackers', {}).items():
        if row.get('status') in ('error', 'auth'):
            problems['tracker:'+provider] = provider+': '+row['message']
        if now-max(row.get('checked', 0), settings.get('started', now)) > settings.get('tracker_interval', 900)*2+120:
            problems['tracker-stale:'+provider] = provider+': давно не удаётся выполнить проверку через Jackett'
    torrents = snapshot.get('torrents', {})
    if torrents.get('stale') and 'service' not in problems:
        problems['telemetry'] = 'Нет свежей статистики torrent-процесса'
    failed = sum(bool(r.get('error')) for r in torrents.get('rows', []))
    if failed and not torrents.get('stale'):
        problems['torrents'] = f'Ошибки у {failed} активных torrent-раздач'
    return problems


class Alerts:
    """Persist observations separately from delivery: failed sends remain pending."""
    def __init__(self, state, confirmations=2, reminder=21600, delays=None, recovery_delay=0):
        self.state, self.confirmations, self.reminder = state, confirmations, reminder
        self.delays, self.recovery_delay = delays or {}, recovery_delay

    def observe(self, problems, now):
        for key in set(self.state) | set(problems):
            row = self.state.setdefault(key, dict(count=0, clear=0, sent=0, notified=False))
            if key in problems:
                if not row['count']: row['since'] = now
                row.setdefault('since', now)
                row.pop('clear_since', None)
                row.update(count=row['count']+1, clear=0, message=problems[key])
            else:
                if not row['clear']: row['clear_since'] = now
                row.setdefault('clear_since', now)
                row.update(count=0, clear=row['clear']+1)
                if not row['notified']:
                    del self.state[key]

    def pending(self, now):
        for key, row in list(self.state.items()):
            delay = self.delays.get(key, self.delays.get(key.split(':')[0], 0))
            if row['count'] >= self.confirmations and now-row.get('since',now)>=delay and (not row['notified'] or now-row['sent'] >= self.reminder):
                yield key, False, '⚠️ MCore: '+row['message']
            elif row['notified'] and row['clear'] >= self.confirmations and now-row.get('clear_since',now)>=self.recovery_delay:
                yield key, True, '✅ Проблема устранена: '+row['message']

    def delivered(self, key, recovered, now):
        if recovered:
            self.state.pop(key, None)
        else:
            self.state[key].update(sent=now, notified=True)


def report(snapshot, section='status'):
    def size(value):
        if value is None:
            return '—'
        for unit in ('B', 'KiB', 'MiB', 'GiB', 'TiB'):
            if abs(value) < 1024 or unit == 'TiB':
                return f'{value:.1f} {unit}'
            value /= 1024
    if not snapshot:
        return 'Первый снимок мониторинга ещё собирается.'
    lines = ['MCore • '+time.strftime('%d.%m %H:%M:%S %Z', time.localtime(snapshot['time']))]
    if section in ('status', 'all'):
        system, rates = snapshot.get('system', {}), snapshot.get('rates', {})
        cpu = f"{rates['cpu']:.1f}%" if rates.get('cpu') is not None else '—'
        process_cpu = f"{rates['process_cpu']:.1f}%" if rates.get('process_cpu') is not None else '—'
        lines += [f"Служба: {snapshot.get('service', {}).get('ActiveState', 'неизвестно')}; API: {'OK' if snapshot.get('api_ok') else 'ОШИБКА'}",
                  f"CPU: {cpu}; RAM: {size(system.get('memory_available'))} свободно / {size(system.get('memory_total'))}",
                  f"CPU MCore: {process_cpu} (100%=ядро); аптайм ОС: {system.get('uptime', 0)/3600:.1f}ч; load: {system.get('load', [])}",
                  f"Swap: {size(system.get('swap_free'))} свободно / {size(system.get('swap_total'))}; TCP: {snapshot.get('connections', {}).get('established', '—')}",
                  f"MCore RAM: {size(system.get('rss'))}; сеть ↓ {size(rates.get('rx'))}/с ↑ {size(rates.get('tx'))}/с",
                  f"Диск I/O ↓ {size(rates.get('process_read'))}/с ↑ {size(rates.get('process_write'))}/с"]
        lines += [f"Диск {r['path']}: свободно {size(r['free'])} / {size(r['total'])}" for r in snapshot.get('volumes', [])]
        lines += [f"Лимит кеша: {size(snapshot.get('cache_limit'))}"]
        problems = snapshot.get('problems', {})
        lines += ['Проблемы: '+str(len(problems))]+list(problems.values())
    if section in ('queues', 'all'):
        labels = dict(detail='Описания', recheck='Перепроверка', files='Файлы torrent', archive='Страницы', search='Поиск', poster='Постеры', screenshot='Скриншоты', screenshots='Поиск кадров')
        queues = snapshot.get('queues', {})
        lines += ['Очереди: ждут/всего; готовы; повторы; успехи/ч']
        for row in queues.get('rows', []):
            lines.append(f"{labels.get(row['kind'], row['kind'])}: {row.get('pending') or 0}/{row['total']}; {row.get('ready') or 0}; {row.get('retrying') or 0}; {row.get('success_hour') or 0}")
        gate = queues.get('gateway', {})
        lines += [f"Шлюз: {'занят' if gate.get('busy') else 'недоступен' if gate.get('unavailable') else 'пауза' if gate.get('retry_after') else 'готов' if gate else 'нет данных'}; пауза {gate.get('retry_after', 0)}с; ошибок {gate.get('failures', 0)}",
                  'Готовы — не активные запросы. Перепроверки входят в описания; повторы — в ожидание.']
    if section in ('trackers', 'all'):
        lines += ['Проверка через Jackett (реальный поиск):']
        for provider, row in snapshot.get('trackers', {}).items():
            checked = time.strftime('%H:%M:%S', time.localtime(row['checked'])) if row.get('checked') else 'ещё не было'
            lines.append(f"{provider}: {row.get('message', 'ожидание проверки')}; проверка {checked}; результатов {row.get('results', '—')}")
            if row.get('deferred'):
                lines.append('Новая проверка отложена: '+row['deferred'])
        lines.append('Успешный поиск не гарантирует скачивание каждой раздачи.')
    if section in ('torrents', 'all'):
        data = snapshot.get('torrents', {})
        if data.get('stale'):
            lines.append('Статистика torrent устарела; скорости скрыты.')
        else:
            rows = [r for r in data.get('rows', []) if not r.get('metadata_only')]
            rows.sort(key=lambda r: -(r.get('download_rate', 0)+r.get('upload_rate', 0)))
            lines.append(f'Раздач: {len(rows)} (первые 20):')
            for row in rows[:20]:
                percent = f"{row['percent']:.1f}%" if row.get('percent') is not None else '—'
                lines.append(f"{str(row.get('name', row.get('id', '?')))[:160]}: {size(row.get('size'))}, {percent}; ↓ {size(row.get('download_rate'))}/с ↑ {size(row.get('upload_rate'))}/с; отдано {size(row.get('uploaded'))}; {row.get('state', '—')}")
    if section == 'users':
        lines.append('Пользователи — сохранённая активность, не точный онлайн:')
        for row in snapshot.get('users', [])[:30]:
            event = row.get('event', {})
            when = time.strftime('%d.%m %H:%M', time.localtime(event['updated'])) if event.get('updated') else '—'
            detail = event.get('title') or event.get('query') or ''
            lines.append(f"{str(row.get('login', '?'))[:100]}: {event.get('kind', '—')}, {when}; {str(detail)[:200]} {event.get('episode', '')}")
    return '\n'.join(lines)
