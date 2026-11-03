import asyncio
from types import SimpleNamespace

import libtorrent as lt
import pytest

from mcore.torrent_identity import keys, validate
from mcore.torrents import Torrents


def hybrid(tmp_path):
    (tmp_path/'video.mkv').write_bytes(b'x'*32768)
    files = lt.file_storage()
    files.add_file('video.mkv', 32768)
    torrent = lt.create_torrent(files, 16384)
    lt.set_piece_hashes(torrent, str(tmp_path))
    return lt.torrent_info(lt.bencode(torrent.generate()))


def test_hybrid_metadata_accepts_original_magnet_hash(tmp_path):
    hashes = hybrid(tmp_path).info_hashes()
    assert hashes.has_v1() and hashes.has_v2()
    assert str(hashes.v1) != str(hashes.get_best())
    validate(str(hashes.v1), hashes)
    validate(str(hashes.v2), hashes)
    with pytest.raises(ValueError):
        validate('f'*40, hashes)


def test_piece_alert_resolves_original_v1_request(tmp_path, monkeypatch):
    import mcore.torrents as module
    hashes = hybrid(tmp_path).info_hashes()

    class PieceAlert:
        handle = SimpleNamespace(info_hashes=lambda: hashes)
        piece = 0
        error = SimpleNamespace(value=lambda: 0)
        buffer = b'verified payload'

    monkeypatch.setattr(module.lt, 'read_piece_alert', PieceAlert)

    async def check():
        torrents = Torrents.__new__(Torrents)
        future = asyncio.get_running_loop().create_future()
        torrents.piece_reads = {(str(hashes.v1), 0): future}
        alerts = [PieceAlert()]
        torrents.session = SimpleNamespace(pop_alerts=lambda: [alerts.pop()] if alerts else [])
        task = asyncio.create_task(torrents.alerts())
        try:
            assert await asyncio.wait_for(future, 1) == b'verified payload'
        finally:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
    asyncio.run(check())
