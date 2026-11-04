import asyncio
import hashlib
from types import SimpleNamespace
from unittest.mock import AsyncMock
import libtorrent as lt
from mcore import api, sources
from mcore.store import Store
from mcore.torrents import Torrents
from mcore import tracker_control


def test_evicted_indexed_torrent_starts_without_tracker(tmp_path, monkeypatch):
    flag=tmp_path/'jackett.pause'
    flag.touch()
    monkeypatch.setattr(tracker_control,'PAUSE_FILE',flag)
    async def run():
        data=lt.bencode({b'info':{b'name':b'movie.mkv',b'length':1024,b'piece length':16384,b'pieces':hashlib.sha1(b'x'*1024).digest()}})
        key=str(lt.torrent_info(data).info_hashes().get_best())
        manager=Torrents.__new__(Torrents)
        manager.store=Store(tmp_path); manager.resume=tmp_path; manager.root=tmp_path/'cache'
        manager.network={'enable_pex':True}; manager.lock=asyncio.Lock()
        manager.handles={}; manager.metadata_only=set(); manager.last_used={}; manager.active={}; manager.errors={}
        manager.session=SimpleNamespace(add_torrent=lambda p: SimpleNamespace(torrent_file=lambda: p.ti,prioritize_files=lambda priorities: None),remove_torrent=lambda h: None)
        await manager.add(data,metadata_only=True)
        manager.release_metadata(key)
        assert key not in manager.handles and (tmp_path/(key+'.torrent')).is_file()
        monkeypatch.setattr(api.app.state,'torrents',manager,raising=False)
        monkeypatch.setattr(api.app.state,'catalog',SimpleNamespace(release=lambda rid: {'id':rid,'torrent_id':key,'download':'expired'}),raising=False)
        resolver=AsyncMock(side_effect=AssertionError('Tracker must not be contacted for cached torrent'))
        monkeypatch.setattr(sources,'resolve',resolver)
        assert await api.start_release(SimpleNamespace(release='rutracker:1'))=={'id':key}
        resolver.assert_not_awaited()
        assert key in manager.handles and key not in manager.metadata_only
        assert manager.files(key)[0]['name']=='movie.mkv'
        with manager.store.connect() as db:
            assert not db.execute('SELECT 1 FROM metadata_only_torrents WHERE torrent=?',(key,)).fetchone()
        # A poisoned cache entry cannot restore another torrent under this ID.
        wrong='f'*40
        (tmp_path/(wrong+'.torrent')).write_bytes(data)
        assert await manager.restore_cached(wrong) is None
        assert await manager.restore_cached('../escape') is None
    asyncio.run(run())
