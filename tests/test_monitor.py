import importlib.util
import json
from pathlib import Path
import sqlite3
import time

from mcore.store import Store

spec = importlib.util.spec_from_file_location('mcore_top', Path(__file__).parents[1]/'deploy'/'mcore-top.py')
monitor = importlib.util.module_from_spec(spec)
spec.loader.exec_module(monitor)


def test_activity_is_read_only_while_server_writes(tmp_path):
    store = Store(tmp_path)
    user = store.create_user('tester')
    empty = store.create_user('new')
    with store.connect() as db:
        db.execute('INSERT INTO sessions VALUES (?,?,?,?)', ('secret-session-hash', user, 'device', 1))
        db.execute('INSERT INTO history(user,movie,position,updated) VALUES (?,?,?,?)', (user, 'movie', 15000, 5))
        db.execute('INSERT INTO episode_history VALUES (?,?,?,?,?,?,?,?,?)', (user, 'movie', 's001e0002', 15000, 60000, 0, 't', 1, 5))
        db.execute('INSERT INTO releases VALUES (?,?,?,?)', ('release', 'movie', json.dumps({'title': 'Test movie'}), 1))
    writer = store.connect()
    try:
        writer.execute('BEGIN IMMEDIATE')
        writer.execute('INSERT INTO queries VALUES (?,?,?)', (user, 'uncommitted search', 6))
        snapshot = monitor.activity(store.path)
        assert snapshot[0]['event']['episode'] == 's001e0002'
        assert snapshot[0]['event']['title'] == 'Test movie'
        assert snapshot[0]['sessions'] == 1
        assert snapshot[1]['id'] == empty and snapshot[1]['event'] == {}
        assert 'secret-session-hash' not in json.dumps(snapshot)
        writer.commit()
        assert monitor.activity(store.path)[0]['event']['query'] == 'uncommitted search'
    finally:
        writer.close()
    with store.connect() as db:
        assert db.execute('SELECT COUNT(*) FROM sessions').fetchone()[0] == 1
        assert db.execute('SELECT position FROM history').fetchone()[0] == 15000


def test_missing_database_is_not_created(tmp_path):
    path = tmp_path/'missing.db'
    try:
        monitor.activity(path)
    except sqlite3.OperationalError:
        pass
    else:
        raise AssertionError('Missing database should be reported')
    assert not path.exists()


def test_disk_scan_measures_allocated_space_and_finishes(tmp_path):
    cache = tmp_path/'cache'
    cache.mkdir()
    with (cache/'sparse-video').open('wb') as file:
        file.seek(32*1024*1024)
        file.write(b'end')
    scan = monitor.DiskScan({'cache': cache}, 60)
    try:
        scan.refresh()
        scan.thread.join(timeout=5)
        result = scan.snapshot()
        assert not result['running'] and not result['error']
        assert 0 < result['bytes']['cache'] < 32*1024*1024
        started = scan.last_started
        scan.refresh()
        assert scan.last_started == started
    finally:
        scan.close()


def test_terminal_control_characters_are_not_rendered():
    assert '\x1b' not in monitor.clean('name\x1b[2J\nnext')
    assert '\n' not in monitor.clean('name\nnext')
    assert monitor.clean('Тестировщик') == 'Тестировщик'


def test_torrent_panel_hides_stale_rates_and_distinguishes_gb(tmp_path):
    path = tmp_path/'torrent-stats.json'
    row = dict(name='Video', state='Скачивание', percent=25, uploaded=12_500_000_000,
               download_rate=1024, upload_rate=2048, metadata_only=False)
    path.write_text(json.dumps(dict(schema=1, pid=42, updated=100, torrents=[row])))
    current = monitor.torrent_activity(path, 42, 105)
    assert current['available'] and not current['stale']
    panel = '\n'.join(monitor.torrent_lines(dict(time=105, torrents=current)))
    assert '25.0%' in panel and '12.500' in panel and '2.0 KiB' in panel
    for pid, now in ((43, 105), (42, 116)):
        stale = monitor.torrent_activity(path, pid, now)
        assert stale['stale']
        panel = '\n'.join(monitor.torrent_lines(dict(time=now, torrents=stale)))
        assert '2.0 KiB' not in panel and '1.0 KiB' not in panel
        assert 'устарел' in panel


def test_missing_telemetry_does_not_break_monitor(tmp_path):
    path = tmp_path/'missing.json'
    data = monitor.torrent_activity(path, 42, time.time())
    assert not data['available'] and data['message']
    path.write_text('{incomplete')
    assert not monitor.torrent_activity(path, 42, time.time())['available']


def test_tables_fit_terminal_and_show_size_without_terminal_codes():
    data = dict(available=True, stale=False, updated=100, message='', rows=[
        dict(name='Long title '*30+'\x1b[2J', size=4*1024**3, percent=50,
             state='Скачивание', download_rate=1024, upload_rate=2048, uploaded=0)])
    for width in (80, 120, 160):
        rows = list(monitor.torrent_lines(dict(time=101, torrents=data), width=width))
        table = [line for line in rows if line.startswith(('|', '+'))]
        assert table and all(len(line) == width for line in table)
        assert '4.0 GiB' in '\n'.join(table)
        assert '\x1b' not in '\n'.join(rows)
    users = dict(time=101, users=[dict(login='Тест', sessions=2, event=dict(kind='search', query='Film '*60, updated=100))])
    table = [line for line in monitor.user_lines(users, width=80) if line.startswith(('|', '+'))]
    assert all(len(line) == 80 for line in table)


def test_meter_and_error_colors_have_plain_text_fallback():
    assert monitor.meter(50, 8) == '[####....]'
    assert monitor.meter(None, 4) == '[????]'
    assert monitor.line_style('CPU '+monitor.meter(95)) == 4
    assert monitor.line_style('Снимок устарел') == 4
    assert monitor.line_style('CPU '+monitor.meter(20)) == 2


def test_queue_snapshot_distinguishes_retry_wait_and_periodic_refresh(tmp_path):
    store = Store(tmp_path)
    with store.connect() as db:
        for rid,due,completed,attempts in (('fresh',11000,9900,0),('retry',11000,0,2),('refresh',9000,5000,0)):
            db.execute('INSERT INTO sync_jobs VALUES (?,?,?,?,?,?,?,?)',(rid,'detail','rutracker',json.dumps({'release':rid}),due,attempts,'failure' if attempts else '',completed))
        db.execute('INSERT INTO identity_rechecks VALUES (?,?,?,?,?)',('retry',9000,0,'','failure'))
        db.execute('INSERT INTO identity_rechecks VALUES (?,?,?,?,?)',('fresh',9000,9500,'movie',''))
        db.execute('INSERT INTO source_index_jobs VALUES (?,?,?,?,?)',('file',11000,3,'timeout',0))
        db.execute('INSERT INTO source_index_jobs VALUES (?,?,?,?,?)',('done',11000,0,'',9800))
    writer = store.connect()
    try:
        writer.execute('BEGIN IMMEDIATE')
        writer.execute("UPDATE source_index_jobs SET completed=10000 WHERE release='file'")
        data = monitor.queue_activity(store.path,10000)
    finally:
        writer.rollback(); writer.close()
    rows = {r['kind']:r for r in data['rows']}
    assert (rows['detail']['total'],rows['detail']['pending'],rows['detail']['ready'],rows['detail']['retrying'],rows['detail']['success_hour']) == (3,2,1,1,1)
    assert rows['recheck']['pending']==1 and rows['recheck']['ready']==0 and rows['recheck']['success_hour']==1
    assert rows['files']['pending']==1 and rows['files']['ready']==0
    data['gateway']=dict(busy=False,retry_after=120,failures=2,last_error='HTTPStatusError')
    for width in (80,120,160):
        lines = list(monitor.queue_lines(dict(time=10000,queues=data),width))
        assert all(len(line)==width for line in lines if line.startswith(('+','|')))
        assert 'пауза 120с' in '\n'.join(lines)


def test_queue_reader_does_not_create_missing_database(tmp_path):
    import pytest
    path = tmp_path/'missing.db'
    with pytest.raises(sqlite3.OperationalError):
        monitor.queue_activity(path,10000)
    assert not path.exists()
