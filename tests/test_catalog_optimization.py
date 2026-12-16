import asyncio
import json
from types import SimpleNamespace

import pytest

from mcore import episodes, queue_stats
from mcore.jackett_gate import Deferred
from mcore.sources import source_hold, resolve
from mcore.store import Store
from mcore.sync import Synchronizer


def test_totals_follow_replacements_rollback_and_deadlines(tmp_path):
    s = Store(tmp_path)
    with s.connect() as db:
        db.execute("INSERT INTO releases VALUES ('x','m',?,0)",(json.dumps({'provider':'kinozal'}),))
        db.execute("INSERT OR REPLACE INTO releases VALUES ('x','m',?,0)",(json.dumps({'provider':'rutracker'}),))
        db.execute("INSERT INTO sync_jobs VALUES ('a','detail','rutracker','{}',10,0,'',0)")
        db.execute("INSERT OR IGNORE INTO sync_jobs VALUES ('b','detail','rutracker','{}',15,2,'',4)")
        db.execute("UPDATE sync_jobs SET attempts=3 WHERE id='b'")
        db.execute("INSERT INTO source_index_jobs(release,due) VALUES ('x',20)")
        db.execute("INSERT INTO image_jobs(key,kind,due) VALUES ('i','poster',10)")
        db.execute("DELETE FROM image_jobs WHERE key='i'")
        db.commit()
        db.execute("DELETE FROM sync_jobs")
        db.rollback()
    with Store(tmp_path).connect() as db:
        assert [tuple(r) for r in db.execute('SELECT * FROM provider_totals WHERE releases>0')]==[('rutracker',1)]
        for now in (9,10,15,20,4000):
            rows = {r['kind']:r for r in queue_stats.current(db,now)}
            assert set(rows)=={'detail','files'}
            assert rows['files']['ready']==int(now>=20)
            assert rows['detail']['pending']==1+int(now>=15)
            assert rows['detail']['ready']==int(now>=10)+int(now>=15)
            assert rows['detail']['retrying']==1
        db.execute("UPDATE sync_jobs SET completed=12,attempts=0 WHERE id='a'")
        db.execute("DELETE FROM sync_jobs WHERE id='b'")
        row = db.execute("SELECT total,completed,retrying FROM queue_totals WHERE kind='detail'").fetchone()
        assert tuple(row)==(1,1,0)


def test_due_retries_and_refreshes_make_progress_without_stealing_all_first_visits(tmp_path):
    s = Store(tmp_path)
    sync = Synchronizer(SimpleNamespace(store=s,config={}))
    with s.connect() as db:
        for rid,completed,attempts in [('new',0,0),('retry',0,2),('refresh',3,0)]:
            db.execute("INSERT INTO sync_jobs VALUES (?,'detail','kinozal','{}',0,?,'',?)",(rid,attempts,completed))
    ids = [sync._next_job('kinozal',1)[0]['id'] for _ in range(10)]
    assert ids.count('new')>5 and 'retry' in ids and 'refresh' in ids


def test_cached_source_survives_daily_quota_and_temporary_link_failure(tmp_path):
    s = Store(tmp_path)
    for _ in range(3):
        source_hold(s,'kinozal','repeated_404')
    with pytest.raises(Deferred) as exc:
        source_hold(s,'kinozal','repeated_404')
    assert exc.value.reason=='source_unavailable'
    with s.connect() as db:
        db.execute("DELETE FROM sync_state WHERE key='source-provider-backoff'")
    with pytest.raises(Deferred):
        source_hold(s,'kinozal','quota')
    catalog = SimpleNamespace(store=Store(tmp_path))
    release = dict(provider='kinozal',id='kinozal:22')
    with pytest.raises(Deferred) as exc:
        asyncio.run(resolve(catalog,release))
    assert exc.value.reason=='quota' and exc.value.seconds>86000
    assert asyncio.run(resolve(catalog,dict(release,magnet='magnet:?xt=cached')))=='magnet:?xt=cached'
    source_hold(s,'rutracker')


def test_packed_file_roundtrip_and_identical_inventory_keeps_revision(tmp_path):
    store = Store(tmp_path)
    release = dict(id='kinozal:12',movie='m',series=False)
    files = [dict(index=5,name='Фильм.mkv',size=123)]
    episodes.register(store,release,'hash',files)
    with store.connect() as db:
        row = db.execute('SELECT * FROM source_files').fetchone()
        assert episodes.unpack_file(row)['index']==5
        assert episodes.unpack_file(row)['release']==release['id']
        version = db.execute('SELECT revision FROM source_versions').fetchone()[0]
    episodes.register(store,release,'hash',files)
    with store.connect() as db:
        assert db.execute('SELECT revision FROM source_versions').fetchone()[0]==version
        db.execute('INSERT OR REPLACE INTO source_files SELECT * FROM source_files')
        assert tuple(db.execute('SELECT * FROM file_totals').fetchone())==(1,1)
        db.execute('DELETE FROM source_files')
        assert tuple(db.execute('SELECT * FROM file_totals').fetchone())==(0,0)


def test_compaction_can_resume_and_restore_legacy_reader(tmp_path):
    import runpy
    from pathlib import Path
    compact = runpy.run_path(str(Path(__file__).parents[1]/'deploy/compact-catalog.py'))['compact']
    store = Store(tmp_path)
    original = dict(release='x',index=2,torrent='t',name='Фильм.mkv')
    with store.connect() as db:
        db.execute("INSERT INTO source_files VALUES ('x',2,?)",(json.dumps(original),))
        db.execute("INSERT INTO source_files VALUES ('x',3,?)",(json.dumps(original),))
    for expand in (False,False,True,False,True):
        compact(store,'source_files',batch=1,expand=expand)
        with store.connect() as db:
            row,stale = db.execute('SELECT * FROM source_files ORDER BY file')
            assert episodes.unpack_file(row)==original
            assert json.loads(stale['data'])==original
            assert (json.loads(row['data'])==original)==expand
            assert tuple(db.execute('SELECT * FROM file_totals').fetchone())==(2,1)
