import sqlite3
import pytest
from mcore.store import Store


def test_connection_closes_after_commit_and_rollback(tmp_path):
    store=Store(tmp_path)
    with store.connect() as db:
        db.execute("INSERT INTO sync_state VALUES ('commit','yes')")
    with pytest.raises(sqlite3.ProgrammingError):
        db.execute('SELECT 1')
    with pytest.raises(RuntimeError):
        with store.connect() as failed:
            failed.execute("INSERT INTO sync_state VALUES ('rollback','no')")
            raise RuntimeError('rollback')
    with pytest.raises(sqlite3.ProgrammingError):
        failed.execute('SELECT 1')
    with store.connect() as check:
        assert check.execute("SELECT value FROM sync_state WHERE key='commit'").fetchone()[0]=='yes'
        assert check.execute("SELECT value FROM sync_state WHERE key='rollback'").fetchone() is None
