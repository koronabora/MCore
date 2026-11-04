import asyncio
from unittest.mock import AsyncMock

import pytest

from mcore import tracker_control
from mcore.jackett import Jackett
from mcore.metadata import Metadata


def test_manual_flag_blocks_requests_and_removal_resumes(tmp_path, monkeypatch):
    flag = tmp_path/'jackett.pause'
    monkeypatch.setattr(tracker_control, 'PAUSE_FILE', flag)
    key = tmp_path/'key'
    key.write_text('test')

    async def run():
        jackett = Jackett({'url':'http://localhost:9117', 'api_key_file':str(key)})
        metadata = Metadata({})
        try:
            search = AsyncMock(return_value=[])
            monkeypatch.setattr(jackett, '_search', search)
            post = AsyncMock()
            monkeypatch.setattr(metadata.client, 'post', post)
            flag.touch()
            for call in (lambda: jackett.search('rutracker', 'test'),
                         lambda: jackett.download('http://localhost:9117/download'),
                         lambda: metadata.html('rutracker', '/forum/')):
                with pytest.raises(tracker_control.TrackerPaused):
                    await call()
            search.assert_not_awaited()
            post.assert_not_awaited()
            assert jackett.failures == {} and jackett.retry_at == {}
            assert metadata.failures == 0 and metadata.retry_at == 0
            flag.unlink()
            assert await jackett.search('rutracker', 'test') == []
            search.assert_awaited_once()
        finally:
            await jackett.client.aclose()
            await metadata.client.aclose()
    asyncio.run(run())
