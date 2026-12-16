import hashlib
import secrets
import sqlite3
import time
from pathlib import Path


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


class Connection(sqlite3.Connection):
    """Commit/rollback and release SQLite caches/descriptors on context exit."""
    def __exit__(self, *args):
        try:
            return super().__exit__(*args)
        finally:
            self.close()


class Store:
    def __init__(self, directory):
        self.path = Path(directory) / 'mcore.db'
        with self.connect() as db:
            db.executescript('''
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS users (id TEXT PRIMARY KEY, login TEXT UNIQUE NOT NULL);
                CREATE TABLE IF NOT EXISTS invites (hash TEXT PRIMARY KEY, user TEXT NOT NULL, expires REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS sessions (hash TEXT PRIMARY KEY, user TEXT NOT NULL, device TEXT, created REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS history (user TEXT, movie TEXT, position INTEGER, updated REAL, PRIMARY KEY(user,movie));
                CREATE TABLE IF NOT EXISTS queries (user TEXT, query TEXT, updated REAL, PRIMARY KEY(user,query));
                CREATE TABLE IF NOT EXISTS releases (id TEXT PRIMARY KEY, movie TEXT, data TEXT, updated REAL);
                CREATE INDEX IF NOT EXISTS releases_movie ON releases(movie);
                CREATE INDEX IF NOT EXISTS releases_updated ON releases(updated);
                CREATE INDEX IF NOT EXISTS releases_torrent ON releases(json_extract(data,'$.torrent_id'));
                CREATE INDEX IF NOT EXISTS releases_magnet_ready ON releases(id)
                    WHERE substr(json_extract(data,'$.magnet'),1,7)='magnet:';
                CREATE TABLE IF NOT EXISTS torrents (id TEXT PRIMARY KEY, magnet TEXT, added REAL, size INTEGER DEFAULT 0);
                CREATE TABLE IF NOT EXISTS media_info (torrent TEXT, file INTEGER, data TEXT, PRIMARY KEY(torrent,file));
                CREATE TABLE IF NOT EXISTS episode_files (release TEXT, torrent TEXT, file INTEGER, movie TEXT, episode TEXT, season INTEGER, number INTEGER, name TEXT, PRIMARY KEY(torrent,file));
                CREATE INDEX IF NOT EXISTS episode_movie ON episode_files(movie);
                CREATE INDEX IF NOT EXISTS episode_release ON episode_files(release);
                CREATE TABLE IF NOT EXISTS episode_history (user TEXT, movie TEXT, episode TEXT, position INTEGER, duration INTEGER, completed INTEGER, torrent TEXT, file INTEGER, updated REAL, PRIMARY KEY(user,movie,episode));
                CREATE TABLE IF NOT EXISTS sync_jobs (id TEXT PRIMARY KEY, kind TEXT, provider TEXT, payload TEXT, due REAL, attempts INTEGER DEFAULT 0, error TEXT DEFAULT '', completed REAL DEFAULT 0);
                CREATE TABLE IF NOT EXISTS sync_state (key TEXT PRIMARY KEY, value TEXT);
                CREATE INDEX IF NOT EXISTS sync_due ON sync_jobs(kind,due);
                CREATE TABLE IF NOT EXISTS title_links (alias TEXT, kind TEXT, year TEXT, movie TEXT, PRIMARY KEY(alias,kind,year,movie));
                CREATE TABLE IF NOT EXISTS retired_movie_aliases (alias TEXT PRIMARY KEY);
                CREATE TABLE IF NOT EXISTS identity_history_archive (kind TEXT, data TEXT, PRIMARY KEY(kind,data));
                CREATE TABLE IF NOT EXISTS identity_rechecks (release TEXT PRIMARY KEY, requested REAL, checked REAL DEFAULT 0, movie TEXT DEFAULT '', error TEXT DEFAULT '');
                CREATE INDEX IF NOT EXISTS title_movie ON title_links(movie);
                CREATE TABLE IF NOT EXISTS source_files (release TEXT, file INTEGER, data TEXT, PRIMARY KEY(release,file));
                CREATE TABLE IF NOT EXISTS torrent_manifests (release TEXT PRIMARY KEY, torrent TEXT NOT NULL, data TEXT NOT NULL, updated REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS dvd_catalog (release TEXT, disc TEXT, torrent TEXT, data TEXT NOT NULL, updated REAL NOT NULL, PRIMARY KEY(release,disc));
                CREATE TABLE IF NOT EXISTS dvd_jobs (release TEXT, disc TEXT, torrent TEXT, root TEXT, due REAL DEFAULT 0, attempts INTEGER DEFAULT 0, error TEXT DEFAULT '', completed REAL DEFAULT 0, PRIMARY KEY(release,disc));
                CREATE TABLE IF NOT EXISTS dvd_history (user TEXT, source TEXT, movie TEXT, position INTEGER, duration INTEGER, completed INTEGER, updated REAL, PRIMARY KEY(user,source));
                CREATE TABLE IF NOT EXISTS media_jobs (release TEXT, disc TEXT, torrent TEXT, root TEXT, kind TEXT, due REAL DEFAULT 0, attempts INTEGER DEFAULT 0, error TEXT DEFAULT '', completed REAL DEFAULT 0, PRIMARY KEY(release,disc));
                CREATE TABLE IF NOT EXISTS media_catalog (release TEXT, disc TEXT, torrent TEXT, data TEXT NOT NULL, updated REAL NOT NULL, PRIMARY KEY(release,disc));
                CREATE TABLE IF NOT EXISTS media_history (user TEXT, source TEXT, movie TEXT, position INTEGER, duration INTEGER, completed INTEGER, updated REAL, PRIMARY KEY(user,source));
                CREATE TABLE IF NOT EXISTS metadata_only_torrents (torrent TEXT PRIMARY KEY);
                CREATE TABLE IF NOT EXISTS source_index_jobs (release TEXT PRIMARY KEY, due REAL, attempts INTEGER DEFAULT 0, error TEXT DEFAULT '', completed REAL DEFAULT 0);
                CREATE INDEX IF NOT EXISTS source_index_due ON source_index_jobs(completed,due);
                CREATE INDEX IF NOT EXISTS source_provider_due ON source_index_jobs(substr(release,1,instr(release,':')-1),due)
                    WHERE completed=0;
                CREATE INDEX IF NOT EXISTS source_retry_due ON source_index_jobs(substr(release,1,instr(release,':')-1),due)
                    WHERE completed=0 AND attempts>0;
                CREATE TABLE IF NOT EXISTS source_prepared (release TEXT PRIMARY KEY, torrent TEXT NOT NULL, prepared REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS source_resolution (release TEXT PRIMARY KEY, data TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS source_versions (release TEXT PRIMARY KEY, revision INTEGER NOT NULL DEFAULT 0);
                CREATE TABLE IF NOT EXISTS archive_seen (provider TEXT, section TEXT, release TEXT, seen REAL, PRIMARY KEY(provider,section,release));
                CREATE TABLE IF NOT EXISTS archive_watch (job TEXT PRIMARY KEY,provider TEXT NOT NULL,
                    hot INTEGER DEFAULT 0,depth INTEGER DEFAULT 0,checks INTEGER DEFAULT 0);
                CREATE TABLE IF NOT EXISTS fresh_releases (release TEXT PRIMARY KEY,provider TEXT NOT NULL,
                    detail TEXT NOT NULL,discovered REAL NOT NULL);
                CREATE INDEX IF NOT EXISTS fresh_discovered ON fresh_releases(provider,discovered);
                CREATE INDEX IF NOT EXISTS sync_pending ON sync_jobs(kind,completed,due);
                CREATE INDEX IF NOT EXISTS sync_provider_frontier ON sync_jobs(provider,kind,(completed>0),due);
                CREATE TABLE IF NOT EXISTS series_rechecks (release TEXT PRIMARY KEY, requested REAL, checked REAL DEFAULT 0, error TEXT DEFAULT '');
                CREATE TABLE IF NOT EXISTS archive_sections (provider TEXT, section TEXT, path TEXT, title TEXT, series INTEGER DEFAULT 0, updated REAL, PRIMARY KEY(provider,section));
                CREATE VIRTUAL TABLE IF NOT EXISTS release_search USING fts5(release UNINDEXED, terms, tokenize='unicode61');
                CREATE TABLE IF NOT EXISTS release_search_keys (release TEXT PRIMARY KEY, row_id INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS season_metadata (movie TEXT, season INTEGER, total INTEGER, origin TEXT, PRIMARY KEY(movie,season));
                CREATE TABLE IF NOT EXISTS external_episodes (movie TEXT, episode TEXT, external_id TEXT, season INTEGER, number INTEGER, PRIMARY KEY(movie,episode));
                CREATE TABLE IF NOT EXISTS image_jobs (key TEXT PRIMARY KEY, url TEXT, kind TEXT, due REAL, attempts INTEGER DEFAULT 0, completed REAL DEFAULT 0, error TEXT DEFAULT '');
                CREATE INDEX IF NOT EXISTS image_jobs_due ON image_jobs(completed,due);
                CREATE INDEX IF NOT EXISTS image_kind_due ON image_jobs(kind,completed,due);
                CREATE INDEX IF NOT EXISTS sync_retry_lane ON sync_jobs(provider,kind,due)
                    WHERE completed=0 AND attempts>0;
                CREATE INDEX IF NOT EXISTS sync_first_lane ON sync_jobs(provider,kind,due)
                    WHERE completed=0 AND attempts=0;
                CREATE INDEX IF NOT EXISTS sync_refresh_lane ON sync_jobs(provider,kind,due)
                    WHERE completed>0;
                CREATE INDEX IF NOT EXISTS image_retry_lane ON image_jobs(due) WHERE completed=0 AND attempts>0;
                CREATE INDEX IF NOT EXISTS image_first_lane ON image_jobs(due) WHERE completed=0 AND attempts=0;
            ''')
            from .queue_stats import install
            if not any(r['name']=='provider_key' for r in db.execute('PRAGMA table_xinfo(releases)')):
                db.execute("""ALTER TABLE releases ADD COLUMN provider_key TEXT
                           GENERATED ALWAYS AS (json_extract(data,'$.provider')) VIRTUAL""")
            install(db)
            columns = {r['name'] for r in db.execute('PRAGMA table_info(history)')}
            for name, kind in [('torrent', 'TEXT'), ('file', 'INTEGER')]:
                if name not in columns:
                    db.execute(f'ALTER TABLE history ADD COLUMN {name} {kind}')
        self.path.chmod(0o600)

    def connect(self):
        db = sqlite3.connect(self.path, timeout=30, factory=Connection)
        db.execute('PRAGMA recursive_triggers=ON')
        db.row_factory = sqlite3.Row
        return db

    def create_user(self, login):
        if not login.strip() or len(login) > 100:
            raise ValueError('Invalid login')
        uid = secrets.token_hex(16)
        with self.connect() as db:
            db.execute('INSERT INTO users VALUES (?,?)', (uid, login))
        return uid

    def invite(self, login):
        token = secrets.token_urlsafe(32)
        with self.connect() as db:
            user = db.execute('SELECT id FROM users WHERE login=?', (login,)).fetchone()
            if not user:
                raise ValueError('Unknown user')
            db.execute('DELETE FROM invites WHERE expires < ?', (time.time(),))
            db.execute('INSERT INTO invites VALUES (?,?,?)', (digest(token), user['id'], time.time()+120))
        return token

    def redeem(self, token, device):
        key = secrets.token_urlsafe(32)
        with self.connect() as db:
            # DELETE RETURNING consumes the invitation atomically, including concurrent requests.
            row = db.execute('DELETE FROM invites WHERE hash=? AND expires>? RETURNING user',
                             (digest(token), time.time())).fetchone()
            if row is None:
                return None
            db.execute('INSERT INTO sessions VALUES (?,?,?,?)', (digest(key), row['user'], device, time.time()))
        return {'key': key, 'user_id': row['user']}

    def authenticate(self, key):
        with self.connect() as db:
            row = db.execute('SELECT user FROM sessions WHERE hash=?', (digest(key),)).fetchone()
            return row['user'] if row else None
