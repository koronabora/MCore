#!/usr/bin/env python3
"""Read-only Linux console monitor; independent of the running MCore process."""
import argparse
import curses
import datetime
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
import tomllib
import unicodedata
import urllib.request


def clean(value):
    return ''.join(c if not unicodedata.category(c).startswith('C') else ' ' for c in str(value))


def size(value):
    if value is None:
        return '—'
    for unit in ('B', 'KiB', 'MiB', 'GiB', 'TiB'):
        if abs(value) < 1024 or unit == 'TiB':
            return f'{value:.1f} {unit}'
        value /= 1024


def duration(seconds):
    seconds = max(0, int(seconds))
    hours, seconds = divmod(seconds, 3600)
    minutes, seconds = divmod(seconds, 60)
    return f'{hours}:{minutes:02}:{seconds:02}'


def age(timestamp, now):
    if not timestamp:
        return 'нет событий'
    seconds = max(0, int(now-timestamp))
    if seconds < 60:
        return f'{seconds}с назад'
    if seconds < 3600:
        return f'{seconds//60}м назад'
    if seconds < 86400:
        return f'{seconds//3600}ч назад'
    return f'{seconds//86400}д назад'


def service():
    result = subprocess.run(['systemctl', 'show', 'mcore.service', '--no-pager',
                             '--property=MainPID,ActiveState,SubState,InvocationID'],
                            capture_output=True, text=True, timeout=2, check=True)
    return dict(line.split('=', 1) for line in result.stdout.splitlines() if '=' in line)


def counters(pid, interface):
    values = list(map(int, Path('/proc/stat').read_text().splitlines()[0].split()[1:9]))
    result = {'clock': time.monotonic(), 'cpu_total': sum(values), 'cpu_idle': sum(values[3:5]), 'pid': pid}
    memory = {line.split(':')[0]: int(line.split()[1])*1024 for line in Path('/proc/meminfo').read_text().splitlines()}
    result.update(memory_total=memory['MemTotal'], memory_available=memory['MemAvailable'],
                  swap_total=memory['SwapTotal'], swap_free=memory['SwapFree'],
                  uptime=float(Path('/proc/uptime').read_text().split()[0]), load=os.getloadavg())
    result.update(process_ticks=None, rss=None, process_read=None, process_write=None)
    if pid:
        try:
            fields = Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()
            result.update(process_ticks=int(fields[11])+int(fields[12]),
                          process_start=int(fields[19]), rss=int(fields[21])*os.sysconf('SC_PAGE_SIZE'))
            io = dict(line.split(': ') for line in Path(f'/proc/{pid}/io').read_text().splitlines())
            result.update(process_read=int(io['read_bytes']), process_write=int(io['write_bytes']))
        except (OSError, ValueError, IndexError):
            pass  # The service may stop between systemctl and /proc reads.
    result.update(rx=None, tx=None)
    for line in Path('/proc/net/dev').read_text().splitlines()[2:]:
        name, fields = line.split(':', 1)
        if name.strip() == interface:
            fields = fields.split()
            result.update(rx=int(fields[0]), tx=int(fields[8]))
    return result


def rates(old, new):
    result = dict(cpu=None, process_cpu=None, rx=None, tx=None, process_read=None, process_write=None)
    if not old:
        return result
    elapsed = new['clock']-old['clock']
    total = new['cpu_total']-old['cpu_total']
    if total > 0:
        result['cpu'] = max(0, min(100, 100*(1-(new['cpu_idle']-old['cpu_idle'])/total)))
    if elapsed <= 0:
        return result
    same_process = new['pid'] == old['pid'] and new.get('process_start') == old.get('process_start')
    for key in ('rx', 'tx', 'process_read', 'process_write'):
        if key.startswith('process_') and not same_process:
            continue
        if new.get(key) is not None and old.get(key) is not None and new[key] >= old[key]:
            result[key] = (new[key]-old[key])/elapsed
    if same_process and new['process_ticks'] is not None and old['process_ticks'] is not None:
        result['process_cpu'] = max(0, (new['process_ticks']-old['process_ticks'])/os.sysconf('SC_CLK_TCK')/elapsed*100)
    return result


def network_interface():
    for line in Path('/proc/net/route').read_text().splitlines()[1:]:
        fields = line.split()
        if fields[1] == '00000000' and int(fields[3], 16) & 1:
            return fields[0]
    return next((p.name for p in Path('/sys/class/net').iterdir() if p.name != 'lo'), 'lo')


def connections(port):
    count, listening = 0, False
    for path in ('/proc/net/tcp', '/proc/net/tcp6'):
        try:
            for line in Path(path).read_text().splitlines()[1:]:
                fields = line.split()
                if int(fields[1].rsplit(':', 1)[1], 16) == port:
                    count += fields[3] == '01'
                    listening |= fields[3] == '0A'
        except FileNotFoundError:
            pass
    return {'established': count, 'listening': listening}


def activity(database):
    """No Store constructor, migrations, tokens, or writes; short bounded reads only."""
    db = sqlite3.connect(database.resolve().as_uri()+'?mode=ro', uri=True, timeout=.25)
    db.row_factory = sqlite3.Row
    try:
        db.execute('PRAGMA query_only=ON')
        deadline = time.monotonic()+2
        db.set_progress_handler(lambda: int(time.monotonic() > deadline), 1000)
        users = [dict(row) for row in db.execute('''
            SELECT u.id,u.login,COUNT(s.hash) AS sessions,MAX(s.created) AS paired
            FROM users u LEFT JOIN sessions s ON s.user=u.id GROUP BY u.id ORDER BY u.login''')]
        rows = db.execute('''
            SELECT * FROM (
                SELECT *,ROW_NUMBER() OVER(PARTITION BY user ORDER BY updated DESC,priority DESC) AS rank FROM (
                    SELECT user,movie,episode,position,updated,'view' AS kind,'' AS query,2 AS priority FROM episode_history
                    UNION ALL SELECT user,movie,'' AS episode,position,updated,'view','',1 FROM history
                    UNION ALL SELECT user,'','',0,updated,'search',query,0 FROM queries
                )
            ) WHERE rank=1''').fetchall()
        events = {r['user']: dict(r) for r in rows}
        for user in users:
            event = events.get(user['id'], {})
            if (user['paired'] or 0) > (event.get('updated') or 0):
                event = dict(updated=user['paired'], kind='pair')
            user['event'] = event
            if event.get('movie'):
                row = db.execute('SELECT data FROM releases WHERE movie=? LIMIT 1', (event['movie'],)).fetchone()
                try:
                    event['title'] = json.loads(row['data']).get('title', event['movie']) if row else event['movie']
                except (ValueError, TypeError):
                    event['title'] = event['movie']
        users.sort(key=lambda u: u['event'].get('updated', 0), reverse=True)
        return users
    finally:
        db.close()


def torrent_activity(path, pid, now):
    result = dict(available=False, stale=True, updated=0, rows=[], message='')
    try:
        with path.open('r', encoding='utf-8') as file:
            value = json.loads(file.read(8*1024*1024))
        if value.get('schema') != 1 or not isinstance(value.get('torrents'), list):
            raise ValueError('Неподдерживаемый формат статистики')
        updated = float(value['updated'])
        rows = value['torrents']
        if any(not isinstance(row, dict) for row in rows):
            raise ValueError('Некорректный список раздач')
        stale = not pid or value['pid'] != pid or not -5 <= now-updated <= 15
        result.update(available=True, stale=stale, updated=updated, rows=rows,
                      message='Снимок устарел или принадлежит прежнему процессу; скорости скрыты' if stale else '')
    except FileNotFoundError:
        result['message'] = 'Статистика ещё не опубликована MCore. Нужен запуск версии с экспортом статистики.'
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        result['message'] = 'Статистика недоступна: '+clean(error)
    return result


def queue_activity(database, now):
    """Read persisted queues; due work is not necessarily running work."""
    db = sqlite3.connect(database.resolve().as_uri()+'?mode=ro', uri=True, timeout=.25)
    db.row_factory = sqlite3.Row
    try:
        db.execute('PRAGMA query_only=ON')
        deadline = time.monotonic()+5
        db.set_progress_handler(lambda: int(time.monotonic()>deadline),1000)
        db.execute('BEGIN')
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        rows = []
        fast = 'queue_totals' in tables
        if fast:
            try:
                from mcore.queue_stats import current
            except ImportError:  # standalone console outside the service's PYTHONPATH
                fast = False
        if fast:
            rows = current(db,now)
        if not fast and 'sync_jobs' in tables:
            for r in db.execute('''SELECT kind,count(*) total,
                    sum(completed=0 OR due<=?) pending,sum(due<=?) ready,
                    sum(attempts>0) retrying,sum(completed>?) success_hour,max(completed) last_success
                    FROM sync_jobs GROUP BY kind''',(now,now,now-3600)):
                rows.append(dict(r))
        for table,kind in (('source_index_jobs','files'),('image_jobs',None)):
            if fast or table not in tables:
                continue
            group = 'kind' if kind is None else "'"+kind+"'"
            for r in db.execute(f'''SELECT {group} kind,count(*) total,sum(completed=0) pending,
                    sum(completed=0 AND due<=?) ready,sum(completed=0 AND attempts>0) retrying,
                    sum(completed>?) success_hour,max(completed) last_success FROM {table} GROUP BY {group}''',(now,now-3600)):
                rows.append(dict(r))
        if 'identity_rechecks' in tables:
            checks = db.execute('SELECT * FROM identity_rechecks').fetchall()
            pending = [r for r in checks if r['checked']<r['requested']]
            if fast:
                import hashlib
                ready = set()
                for check in pending:
                    rid = check['release']
                    provider = rid.partition(':')[0]
                    key = hashlib.sha256(('detail'+provider+json.dumps({'release':rid})).encode()).hexdigest()
                    if db.execute('SELECT 1 FROM sync_jobs WHERE id=? AND due<=?',(key,now)).fetchone():
                        ready.add(rid)
            else:
                ready = {r[0] for r in db.execute("SELECT json_extract(payload,'$.release') FROM sync_jobs WHERE kind='detail' AND due<=?",(now,))} if pending else set()
            rows.append(dict(kind='recheck',total=len(checks),pending=len(pending),
                             ready=sum(r['release'] in ready for r in pending),retrying=sum(bool(r['error']) for r in pending),
                             success_hour=sum(r['checked']>=r['requested'] and r['checked']>now-3600 for r in checks),
                             last_success=max((r['checked'] for r in checks),default=0)))
        next_item = None
        if 'sync_jobs' in tables:
            r = db.execute('''SELECT json_extract(r.data,'$.title') title,j.provider FROM
                (SELECT payload,provider FROM sync_jobs WHERE kind='detail' AND completed=0 AND due<=? ORDER BY due LIMIT 1) j
                LEFT JOIN releases r ON r.id=json_extract(j.payload,'$.release')
                ''',(now,)).fetchone()
            next_item = dict(r) if r else None
        return dict(updated=now,rows=rows,next=next_item,error='')
    finally:
        db.close()


class QueueScan:
    """Aggregate on a worker, at most once per 15 seconds; never block curses."""
    def __init__(self, database, gateway):
        self.database, self.gateway = database, gateway
        self.result = dict(updated=0,rows=[],next=None,error='',gateway={})
        self.thread = None
        self.started = 0
        self.stopped = False

    def refresh(self):
        if self.stopped or self.thread and self.thread.is_alive() or time.monotonic()-self.started<15:
            return
        self.started = time.monotonic()
        self.thread = threading.Thread(target=self.scan,daemon=True)
        self.thread.start()

    def scan(self):
        try:
            result = queue_activity(self.database,time.time())
        except (OSError,sqlite3.Error) as error:
            self.result = dict(self.result,error=clean(error))
            return
        result['gateway'] = {}
        if self.gateway:
            try:
                opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                with opener.open(self.gateway.rsplit('/',1)[0]+'/health',timeout=1) as response:
                    result['gateway'] = json.loads(response.read(16384))
            except (OSError,ValueError):
                result['gateway'] = dict(unavailable=True)
        self.result = result

    def snapshot(self):
        return self.result

    def close(self):
        self.stopped = True
        if self.thread:
            self.thread.join(timeout=6)


class DiskScan:
    """Slow disk walks run off-screen, at most once per minute, at low priority."""
    def __init__(self, paths, interval):
        self.paths, self.interval = paths, interval
        self.result = {'bytes': {}, 'updated': 0, 'error': '', 'running': False}
        self.lock = threading.Lock()
        self.thread = None
        self.process = None
        self.stopped = False
        self.last_started = 0

    def refresh(self):
        if self.stopped or (self.thread and self.thread.is_alive()) or time.monotonic()-self.last_started < self.interval:
            return
        self.last_started = time.monotonic()
        with self.lock:
            self.result['running'] = True
        self.thread = threading.Thread(target=self.scan, daemon=True)
        self.thread.start()

    def scan(self):
        found = {name: path for name, path in self.paths.items() if path.exists()}
        result = {'bytes': {name: 0 for name in self.paths if name not in found}, 'updated': time.time(), 'error': '', 'running': False}
        try:
            if found:
                with self.lock:
                    if self.stopped:
                        return
                    self.process = subprocess.Popen(['nice', '-n', '19', 'du', '-s', '-B1', '--', *map(str, found.values())],
                                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                    process = self.process
                try:
                    out, err = process.communicate(timeout=20)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.communicate()
                    raise RuntimeError('Подсчёт каталогов превысил 20с')
                for name, path in found.items():
                    for line in out.splitlines():
                        amount, _, entry = line.partition('\t')
                        if entry == str(path):
                            result['bytes'][name] = int(amount)
                if process.returncode:
                    result['error'] = clean(err.strip())[:150] or 'Подсчёт прерван'
        except (OSError, ValueError, RuntimeError) as error:
            result['error'] = clean(error)
        with self.lock:
            self.result = result
            self.process = None

    def snapshot(self):
        with self.lock:
            return dict(self.result, bytes=dict(self.result['bytes']))

    def close(self):
        with self.lock:
            self.stopped = True
            if self.process and self.process.poll() is None:
                self.process.terminate()
        if self.thread:
            self.thread.join(timeout=2)


class Monitor:
    def __init__(self, config, interface, disk_interval):
        self.config, self.interface = config, interface
        self.database = Path(config['state_dir'])/'mcore.db'
        self.disk = DiskScan({'cache': Path(config['cache_dir']), 'state': Path(config['state_dir']),
                              'backups': Path('/var/backups/mcore')}, disk_interval)
        self.previous = None
        self.queues = QueueScan(self.database,config.get('jackett',{}).get('flaresolverr_url',''))

    def sample(self):
        result = {'time': time.time(), 'interface': self.interface, 'errors': []}
        try:
            result['service'] = service()
        except (OSError, subprocess.SubprocessError) as error:
            result['service'] = {}
            result['errors'].append('systemctl: '+clean(error))
        current = counters(int(result['service'].get('MainPID', 0)), self.interface)
        result.update(system=current, rates=rates(self.previous, current), connections=connections(int(self.config['port'])))
        self.previous = current
        try:
            result['users'] = activity(self.database)
        except (OSError, sqlite3.Error) as error:
            result['users'] = []
            result['errors'].append('База: '+clean(error))
        result['volumes'] = []
        for path in dict.fromkeys(('/', self.config['cache_dir'], self.config['state_dir'])):
            try:
                usage = shutil.disk_usage(path)
                result['volumes'].append(dict(path=path, total=usage.total, used=usage.used, free=usage.free))
            except OSError as error:
                result['errors'].append(clean(error))
        self.disk.refresh()
        result['disk'] = self.disk.snapshot()
        result['cache_limit'] = self.config['cache_bytes']
        result['torrents'] = torrent_activity(Path(self.config['state_dir'])/'torrent-stats.json', current['pid'], result['time'])
        self.queues.refresh()
        result['queues'] = self.queues.snapshot()
        return result


def percent(value):
    return '—' if value is None else f'{value:.1f}%'


def meter(value, width=14):
    if value is None:
        return '['+'?'*width+']'
    filled = round(max(0, min(100, value))*width/100)
    return '['+'#'*filled+'.'*(width-filled)+']'


def cell(value, width):
    text, used = '', 0
    for char in clean(value):
        n = 0 if unicodedata.combining(char) else 2 if unicodedata.east_asian_width(char) in ('W', 'F') else 1
        if used+n > width:
            break
        text += char
        used += n
    return text+' '*(width-used)


def table(headers, rows, widths):
    edge = '+'+'+'.join('-'*(w+2) for w in widths)+'+'
    yield edge
    yield '| '+' | '.join(cell(h, w) for h, w in zip(headers, widths))+' |'
    yield edge
    for row in rows:
        yield '| '+' | '.join(cell(v, w) for v, w in zip(row, widths))+' |'
    yield edge


def user_lines(snapshot, offset=0, width=140):
    yield f"ПОЛЬЗОВАТЕЛИ: {len(snapshot['users'])}"
    yield 'События приложения, не точный онлайн. Ключи = сохранённые входы.'
    widths = [16, 5, 12, max(12, width-46)]
    rows = []
    for user in snapshot['users'][offset:]:
        event = user['event']; kind = event.get('kind')
        if kind == 'view':
            detail = f"Просмотр: {event.get('title', '?')} {event.get('episode', '')} @ {duration(event['position']/1000)}"
        elif kind == 'search':
            detail = 'Поиск: '+event['query']
        elif kind == 'pair':
            detail = 'Подключено устройство'
        else:
            detail = 'Нет сохранённой активности'
        rows.append((user['login'], user['sessions'], age(event.get('updated'), snapshot['time']), detail))
    yield from table(('Пользователь', 'Ключи', 'Активность', 'Последнее действие'), rows, widths)


def lines(snapshot, offset=0, include_torrents=True, width=140):
    s, r, svc = snapshot['system'], snapshot['rates'], snapshot['service']
    now = snapshot['time']
    yield 'MCORE TOP   '+datetime.datetime.fromtimestamp(now).strftime('%Y-%m-%d %H:%M:%S')
    yield f"MCore: {svc.get('ActiveState', '?')}/{svc.get('SubState', '?')}  PID {s['pid']}  CPU {percent(r['process_cpu'])} (100%=1 ядро)  RSS {size(s['rss'])}"
    conn = snapshot['connections']
    yield f"API: {'слушает' if conn['listening'] else 'НЕ слушает'}  TCP-соединений: {conn['established']}  Аптайм ОС: {duration(s['uptime'])}"
    yield f"CPU {meter(r['cpu'])} {percent(r['cpu'])}  Load {' / '.join(f'{v:.2f}' for v in s['load'])}"
    ram = 100*(s['memory_total']-s['memory_available'])/max(1, s['memory_total'])
    yield f"RAM {meter(ram)} {percent(ram)}  {size(s['memory_total']-s['memory_available'])}/{size(s['memory_total'])}  Swap {size(s['swap_total']-s['swap_free'])}/{size(s['swap_total'])}"
    yield f"Сеть ОС [{snapshot['interface']}]: ↓ {size(r['rx'])}/с  ↑ {size(r['tx'])}/с  Диск MCore: чтение {size(r['process_read'])}/с  запись {size(r['process_write'])}/с"
    yield ''
    yield from queue_lines(snapshot,width)
    yield ''
    yield 'ДИСКИ (строки одного раздела не суммировать)'
    for volume in snapshot['volumes']:
        usage = 100*volume['used']/volume['total']
        yield f"{meter(usage)} {usage:.1f}% {volume['path']}: {size(volume['used'])}/{size(volume['total'])}  свободно {size(volume['free'])}"
    disk = snapshot['disk']
    yield f"Каталоги, физически: видео {size(disk['bytes'].get('cache'))}  данные {size(disk['bytes'].get('state'))}  бэкапы {size(disk['bytes'].get('backups'))}"
    yield f"Лимит видеокеша: {size(snapshot['cache_limit'])} (логический)  Подсчёт: {'в работе' if disk['running'] else age(disk['updated'], now)}"
    yield ''
    yield from user_lines(snapshot, offset, width)
    if disk['error']:
        yield 'Диск: '+disk['error']
    for error in snapshot['errors']:
        yield 'Ошибка: '+error
    if include_torrents:
        yield ''
        yield from torrent_lines(snapshot, width=width)


def queue_lines(snapshot,width=140):
    data = snapshot.get('queues',{})
    yield 'ОЧЕРЕДИ СКАНИРОВАНИЯ / ОБНОВЛЕНИЯ'
    if not data.get('updated'):
        yield 'Сбор статистики очередей…'+(' Ошибка: '+data['error'] if data.get('error') else '')
        return
    gate = data.get('gateway',{})
    if gate:
        yield ('Шлюз: недоступен' if gate.get('unavailable') else
               f"Шлюз: {'занят' if gate.get('busy') else 'пауза' if gate.get('retry_after') else 'готов'}; пауза {gate.get('retry_after',0)}с; ошибок подряд {gate.get('failures',0)}; {gate.get('last_error') or 'без ошибки'}")
    labels = dict(recheck='Перепроверка',detail='Описания',files='Файлы torrent',archive='Страницы',search='Поиск',poster='Постеры',screenshot='Скриншоты',screenshots='Поиск кадров')
    order = {key:n for n,key in enumerate(labels)}
    rows = []
    for r in sorted(data['rows'],key=lambda r:order.get(r['kind'],99)):
        rows.append((labels.get(r['kind'],r['kind']),f"{r['pending'] or 0}/{r['total']}",r['ready'] or 0,
                     r['retrying'] or 0,r['success_hour'] or 0,age(r['last_success'],snapshot['time'])))
    yield from table(('Очередь','Ждут/всего','Сейчас','Повтор','Усп/ч','Успех'),rows,[max(8,width-66),14,8,7,7,11])
    yield 'Сейчас = готовы к попытке, не активные; Усп/ч = успешные задания за час.'
    yield 'Перепроверка входит в описания; повторы входят в ожидание.'
    if data.get('next'):
        yield 'Ближайшее описание: '+clean(data['next'].get('title') or '—')
    yield 'Снимок очередей: '+age(data['updated'],snapshot['time'])+' (обновление раз в 15с)'
    if data.get('error'):
        yield 'Очереди: ошибка, показан прошлый снимок: '+data['error']


def torrent_lines(snapshot, offset=0, include_metadata=False, width=140):
    data = snapshot['torrents']
    all_rows = data['rows']
    rows = [row for row in all_rows if include_metadata or not row.get('metadata_only')]
    rows.sort(key=lambda row: (-(row.get('download_rate') or 0)-(row.get('upload_rate') or 0), str(row.get('name', ''))))
    yield 'MCORE TOP — РАЗДАЧИ'
    yield f"Показано {len(rows)} / {len(all_rows)}; только индекс: {sum(bool(r.get('metadata_only')) for r in all_rows)}; m — показать/скрыть индекс"
    yield 'Отдано и скорости ↑ — торрент-пирам, не HTTP-трафик просмотра. GB = 1 000 000 000 байт.'
    yield f"Снимок: {age(data['updated'], snapshot['time'])}; процент — от всей раздачи, не только выбранного файла."
    if data['message']:
        yield data['message']
    if not data['available']:
        return
    if not data['stale']:
        yield f"Всего: ↓ {size(sum(r.get('download_rate') or 0 for r in all_rows))}/с  ↑ {size(sum(r.get('upload_rate') or 0 for r in all_rows))}/с"
    yield ''
    compact = width < 120
    widths = [max(12, width-(50 if compact else 90)), 9, 7 if compact else 18, 9, 9]
    headers = ['Название', 'Размер', 'Готово', 'DL /с', 'UL /с']
    if not compact:
        widths += [10, 13]; headers += ['Отдано GB', 'Статус']
    output = []
    for row in rows[offset:]:
        uploaded = '—' if row.get('uploaded') is None else f"{row['uploaded']/1_000_000_000:.3f}"
        down = None if data['stale'] else row.get('download_rate')
        up = None if data['stale'] else row.get('upload_rate')
        name = clean(row.get('name', row.get('id', '?')))
        error = clean(row.get('error', ''))
        progress = percent(row.get('percent')) if compact else meter(row.get('percent'), 8)+' '+percent(row.get('percent'))
        values = [name, size(row.get('size') or None), progress, size(down), size(up)]
        if not compact:
            values += [uploaded, 'ОШИБКА' if error else row.get('state', '?')]
        elif error:
            values[0] = '! '+name
        output.append(values)
    yield from table(headers, output, widths)
    if compact:
        yield 'При ширине >=120 колонок: шкала, отдано GB и статус.'
    if not rows:
        yield 'Раздач с видеоданными пока нет.' if not include_metadata else 'Раздач пока нет.'


def line_style(text):
    if any(word in text.lower() for word in ('ошибка', 'недоступ', 'не слушает', 'устарел', 'failed')):
        return 4
    if text.startswith(('+', '| Название', '| Пользователь', 'MCORE', 'ПОЛЬЗОВАТЕЛИ', 'ДИСКИ', 'ОЧЕРЕДИ')):
        return 1
    if text.startswith('|'):
        return 2 if '100.0%' in text or 'Раздача' in text else 1
    if '[' in text and ']' in text and ('#' in text or '.' in text):
        bar = text.split('[', 1)[1].split(']', 1)[0]
        ratio = bar.count('#')/max(1, len(bar))
        return 4 if ratio >= .9 else 3 if ratio >= .7 else 2
    if 'Раздача' in text or 'Скачано' in text or 'active/running' in text:
        return 2
    return 0


def interactive(screen, monitor, interval, view='server', color=True):
    try:
        curses.curs_set(0)
    except curses.error:
        pass
    screen.timeout(200)
    color = color and curses.has_colors()
    if color:
        curses.start_color()
        try:
            curses.use_default_colors(); background = -1
        except curses.error:
            background = curses.COLOR_BLACK
        for index, foreground in enumerate((curses.COLOR_CYAN, curses.COLOR_GREEN, curses.COLOR_YELLOW, curses.COLOR_RED), 1):
            curses.init_pair(index, foreground, background)
    offset, paused, due, snapshot = 0, False, 0, None
    include_metadata = False
    while True:
        if not paused and time.monotonic() >= due:
            snapshot = monitor.sample()
            due = time.monotonic()+interval
        if snapshot:
            screen.erase()
            height, width = screen.getmaxyx()
            content = list(torrent_lines(snapshot, offset, include_metadata, width-1) if view == 'torrents' else user_lines(snapshot, offset, width-1) if view == 'users' else lines(snapshot, include_torrents=False, width=width-1))
            if view == 'server':
                content = content[offset:]
            for row, text in enumerate(content[:max(0, height-1)]):
                try:
                    attr = curses.color_pair(line_style(text)) if color else 0
                    if row == 0 or text.startswith('| Название') or text.startswith('| Пользователь'):
                        attr |= curses.A_BOLD
                    screen.addnstr(row, 0, clean(text), max(0, width-1), attr)
                except curses.error:
                    pass
            footer = ('ПАУЗА  ' if paused else '')+'1 сервер  2 раздачи  3 пользователи  Tab панель  q выход  Space пауза  r обновить  ↑/↓ строки  m индекс'
            try:
                screen.addnstr(height-1, 0, footer, max(0, width-1), curses.A_REVERSE)
            except curses.error:
                pass
            screen.refresh()
        key = screen.getch()
        if key in (ord('q'), ord('Q'), 27):
            return
        if key == ord(' '):
            paused = not paused
        elif key in (ord('1'), ord('2'), ord('3'), 9):
            views = ('server', 'torrents', 'users')
            view = views[(views.index(view)+1)%3] if key == 9 else views[key-ord('1')]
            offset = 0
        elif key in (ord('m'), ord('M')):
            include_metadata, offset = not include_metadata, 0
        elif key in (ord('r'), ord('R')):
            paused, due = False, 0
        elif key == curses.KEY_DOWN and snapshot:
            count = len([r for r in snapshot['torrents']['rows'] if include_metadata or not r.get('metadata_only')]) if view == 'torrents' else len(list(lines(snapshot,include_torrents=False))) if view == 'server' else len(snapshot['users'])
            offset = min(max(0, count-1), offset+1)
        elif key == curses.KEY_UP:
            offset = max(0, offset-1)


def main():
    parser = argparse.ArgumentParser(description='MCore: консольный монитор без перезапуска сервиса')
    parser.add_argument('--config', default=os.environ.get('MCORE_CONFIG', '/etc/mcore/config.toml'))
    parser.add_argument('--interval', type=float, default=2, help='обновление экрана, секунды (минимум 1)')
    parser.add_argument('--disk-interval', type=float, default=60, help='подсчёт каталогов, секунды (минимум 60)')
    parser.add_argument('--interface', help='сетевой интерфейс; по умолчанию основной маршрут')
    parser.add_argument('--view', choices=('server', 'torrents', 'users'), default='server', help='начальная панель')
    parser.add_argument('--no-color', action='store_true', help='отключить цвет в интерактивной панели')
    parser.add_argument('--once', action='store_true', help='один текстовый снимок')
    parser.add_argument('--json', action='store_true', help='один снимок JSON')
    args = parser.parse_args()
    if args.interval < 1 or args.disk_interval < 60:
        parser.error('interval >= 1, disk-interval >= 60')
    try:
        with open(args.config, 'rb') as file:
            config = tomllib.load(file)
        monitor = Monitor(config, args.interface or network_interface(), args.disk_interval)
        try:
            if args.once or args.json or not sys.stdout.isatty() or not sys.stdin.isatty():
                monitor.previous = counters(int(service().get('MainPID', 0)), monitor.interface)
                time.sleep(.2)
                snapshot = monitor.sample()
                if monitor.disk.thread:
                    monitor.disk.thread.join(timeout=21)
                snapshot['disk'] = monitor.disk.snapshot()
                if monitor.queues.thread:
                    monitor.queues.thread.join(timeout=3)
                snapshot['queues'] = monitor.queues.snapshot()
                print(json.dumps(snapshot, ensure_ascii=False, indent=2) if args.json else '\n'.join(torrent_lines(snapshot) if args.view == 'torrents' else user_lines(snapshot) if args.view == 'users' else lines(snapshot)))
            else:
                curses.wrapper(interactive, monitor, args.interval, args.view, not args.no_color and 'NO_COLOR' not in os.environ)
        finally:
            monitor.disk.close()
            monitor.queues.close()
    except KeyboardInterrupt:
        pass
    except (OSError, ValueError, KeyError, subprocess.SubprocessError, curses.error) as error:
        raise SystemExit('mcore-top: '+clean(error))


if __name__ == '__main__':
    main()
