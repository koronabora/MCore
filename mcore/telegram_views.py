"""Telegram text with explicit entities: dynamic names/logs are never markup."""
import time


def length(text):
    return len(text.encode('utf-16-le'))//2


class RichText(str):
    def __new__(cls, value, entities):
        result = super().__new__(cls, value)
        result.entities = entities
        return result


class Message:
    def __init__(self):
        self.parts, self.entities, self.offset = [], [], 0

    def line(self, text='', style=None):
        text = str(text)
        if style and text:
            self.entities.append(dict(type=style, offset=self.offset, length=length(text)))
        self.parts.append(text+'\n')
        self.offset += length(text)+1

    def done(self):
        return RichText(''.join(self.parts), self.entities)


def size(value):
    if value is None:
        return '—'
    for unit in ('B', 'KiB', 'MiB', 'GiB', 'TiB'):
        if abs(value) < 1024 or unit == 'TiB':
            return f'{value:.1f} {unit}'
        value /= 1024


def bar(value):
    if value is None:
        return '—'
    filled = round(max(0, min(100, value))*8/100)
    return '▰'*filled+'▱'*(8-filled)+f' {value:.1f}%'


def stamp(value):
    return time.strftime('%d.%m %H:%M:%S', time.localtime(value)) if value else 'ещё не было'


def journal_details(message, snapshot, group):
    samples = snapshot.get('journal_samples', {}).get(group, [])
    for row in samples[-3:]:
        repeated = f" · ×{row.get('repeats', 1)}" if row.get('repeats', 1) > 1 else ''
        message.line(f"{stamp(row.get('time'))} · {row['source']}{repeated}")
        message.line(row['text'], 'pre')
    if not samples:
        message.line('Текст записей пока отсутствует в снимке.')


def problem_lines(message, snapshot, details):
    problems = snapshot.get('problems', {})
    if not problems:
        message.line('✅ Активных проблем не обнаружено')
    for key, text in problems.items():
        message.line('⚠️ '+text)
        if details and key.startswith('journal:'):
            journal_details(message, snapshot, key.split(':', 1)[1])
        message.line()


def alert_message(pending, snapshot):
    message = Message()
    message.line('🔔 MCore · события', 'bold')
    message.line(stamp(snapshot.get('time')))
    message.line()
    for key, recovered, text in pending:
        message.line(text, 'bold')
        if not recovered and key.startswith('journal:'):
            journal_details(message, snapshot, key.split(':', 1)[1])
        message.line()
    return message.done()


def help_report():
    message = Message()
    message.line('🤖 MCore · команды', 'bold')
    message.line()
    for command, description in [('/status', 'Сервер и текущие проблемы'), ('/top', 'Общая сводка'),
                                 ('/queues', 'Очереди и solver'), ('/trackers', 'Проверки Jackett'),
                                 ('/torrents', 'Раздачи и скорости'), ('/users', 'Активность пользователей'),
                                 ('/alerts', 'Проблемы и строки журналов')]:
        message.line(command, 'code')
        message.line(description)
        message.line()
    message.line('Данные из последнего снимка. Команды не запускают новые запросы к трекерам.')
    return message.done()


def report(snapshot, section='status'):
    message = Message()
    titles = dict(status='🖥 Сервер', all='📊 Сводка', queues='📚 Очереди', trackers='🌐 Трекеры', torrents='🎬 Раздачи', users='👥 Пользователи', alerts='🚨 Проблемы')
    message.line('MCore · '+titles.get(section, section), 'bold')
    if not snapshot:
        message.line('Первый снимок ещё собирается…')
        return message.done()
    message.line(stamp(snapshot['time'])+' · время сервера')
    message.line()
    if section in ('status', 'all'):
        system, rates = snapshot.get('system', {}), snapshot.get('rates', {})
        active = snapshot.get('service', {}).get('ActiveState') == 'active'
        message.line(('🟢 MCore работает' if active else '🔴 MCore остановлен')+' · API '+('✅' if snapshot.get('api_ok') else '❌'), 'bold')
        message.line('CPU   '+bar(rates.get('cpu')), 'code')
        used = 100*(1-system['memory_available']/system['memory_total']) if system.get('memory_total') else None
        message.line('RAM   '+bar(used), 'code')
        message.line(f"RAM свободно {size(system.get('memory_available'))} / {size(system.get('memory_total'))}")
        message.line(f"Процесс MCore: RAM {size(system.get('rss'))} · CPU {rates.get('process_cpu', 0) or 0:.1f}%")
        message.line(f"Аптайм ОС {system.get('uptime', 0)/3600:.1f} ч · TCP {snapshot.get('connections', {}).get('established', '—')}")
        message.line(f"Swap свободно {size(system.get('swap_free'))} / {size(system.get('swap_total'))}")
        message.line(f"Сеть  ↓ {size(rates.get('rx'))}/с  ↑ {size(rates.get('tx'))}/с")
        message.line(f"Диск I/O  чтение {size(rates.get('process_read'))}/с · запись {size(rates.get('process_write'))}/с")
        message.line()
        message.line('💾 Диски', 'bold')
        devices = set()
        for row in snapshot.get('volumes', []):
            device = row.get('device', row['path'])
            if device in devices:
                continue
            devices.add(device)
            message.line(row['path'], 'code')
            message.line(bar(100*row.get('used', row['total']-row['free'])/row['total']) if row['total'] else '—', 'code')
            message.line(f"Свободно {size(row['free'])} / {size(row['total'])}")
        message.line('Лимит видеокеша: '+size(snapshot.get('cache_limit')))
        message.line()
        message.line('🚨 Проблемы: '+str(len(snapshot.get('problems', {}))), 'bold')
        problem_lines(message, snapshot, False)
        if snapshot.get('problems'):
            message.line('Подробности и строки журналов: /alerts')
        message.line()
    if section == 'alerts':
        problem_lines(message, snapshot, True)
        message.line('Журнал: окно 5 минут, до 3 последних примеров на источник. Секреты скрыты.')
    if section in ('queues', 'all'):
        message.line('📚 Сканирование и обновление', 'bold')
        labels = dict(detail='Описания', recheck='Перепроверка', files='Файлы torrent', archive='Страницы', search='Поиск', poster='Постеры', screenshot='Скриншоты', screenshots='Поиск кадров')
        queues = snapshot.get('queues', {})
        for row in queues.get('rows', []):
            message.line(labels.get(row['kind'], row['kind']), 'bold')
            message.line(f"⏳ {row.get('pending') or 0:,} / {row['total']:,} · готовы {row.get('ready') or 0:,}".replace(',', ' '))
            message.line(f"↻ {row.get('retrying') or 0:,} повторов · ✓ {row.get('success_hour') or 0:,}/ч".replace(',', ' '))
        gate = queues.get('gateway', {})
        state = 'нет данных' if not gate else 'недоступен' if gate.get('unavailable') else 'занят' if gate.get('busy') else 'пауза' if gate.get('retry_after') else 'готов'
        message.line()
        message.line('🚦 Solver: '+state, 'bold')
        message.line(f"Пауза {gate.get('retry_after', 0)} с · ошибок подряд {gate.get('failures', 0)}")
        message.line('Готовы ≠ активные запросы. Перепроверки входят в описания, повторы — в ожидание.')
        message.line()
    if section in ('trackers', 'all'):
        message.line('🌐 Проверки через Jackett', 'bold')
        for provider, row in snapshot.get('trackers', {}).items():
            icon = '✅' if row.get('status') == 'ok' else '❌' if row.get('status') in ('auth', 'error') else '⏳'
            message.line(icon+' '+provider, 'bold')
            message.line(row.get('message', 'Ожидание проверки'))
            message.line('Проверка: '+stamp(row.get('checked')))
            if row.get('results') is not None:
                message.line(f"Найдено: {row['results']}")
            if row.get('deferred'):
                message.line('⏸ '+row['deferred'])
            message.line()
        message.line('Успешный поиск не гарантирует скачивание каждой раздачи.')
        message.line()
    if section in ('torrents', 'all'):
        message.line('🎬 Torrent-раздачи', 'bold')
        data = snapshot.get('torrents', {})
        if data.get('stale'):
            message.line('⏸ Снимок устарел; скорости скрыты.')
        else:
            rows = [r for r in data.get('rows', []) if not r.get('metadata_only')]
            rows.sort(key=lambda r: -((r.get('download_rate') or 0)+(r.get('upload_rate') or 0)))
            limit = 5 if section == 'all' else 20
            message.line(f'Всего {len(rows)} · показано {min(limit, len(rows))} · активные первыми')
            for row in rows[:limit]:
                message.line()
                message.line(str(row.get('name', '?'))[:160], 'bold')
                message.line(bar(row.get('percent')), 'code')
                message.line(f"{size(row.get('size'))} · {row.get('state', '—')}")
                message.line(f"↓ {size(row.get('download_rate'))}/с  ↑ {size(row.get('upload_rate'))}/с · отдано {size(row.get('uploaded'))}")
            if section == 'all':
                message.line('\nПодробнее: /torrents')
    if section == 'users':
        message.line('Сохранённая активность, не точный онлайн.')
        for row in snapshot.get('users', [])[:30]:
            event = row.get('event', {})
            message.line()
            message.line(str(row.get('login', '?'))[:100], 'bold')
            message.line(stamp(event.get('updated'))+' · '+str(event.get('kind', '—')))
            message.line(str(event.get('title') or event.get('query') or '')[:200])
    return message.done()
