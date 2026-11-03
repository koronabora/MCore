"""Read-only live-card/invariant verification after deployment."""
from collections import defaultdict
import itertools
import json
from pathlib import Path
import sqlite3
import ssl
import tempfile
import httpx
from mcore.identity import compatible, facts
from mcore.config import load
from mcore.store import Store, digest

config = load()
store = Store(config['state_dir'])
with tempfile.TemporaryDirectory(prefix='verify059-') as directory:
    path = Path(directory)/'snapshot.db'
    with sqlite3.connect('file:/var/lib/mcore/mcore.db?mode=ro',uri=True) as live, sqlite3.connect(path) as out:
        live.backup(out)
    db = sqlite3.connect(path)
    groups = defaultdict(dict)
    releases = {}
    for mid,raw in db.execute('SELECT movie,data FROM releases'):
        r = json.loads(raw); releases[r['id']] = r
        signature = json.dumps({k:sorted(v) if isinstance(v,set) else v for k,v in facts(r).items()},sort_keys=True)+json.dumps(r.get('external_ids') or {},sort_keys=True)
        if not compatible(r,r | {'id':'signature-probe:'+r['id']}):
            signature += r['id']
        groups[mid][signature] = r
    conflicts = [mid for mid,rs in groups.items() if any(not compatible(a,b) for a,b in itertools.combinations(rs.values(),2))]
    broken = db.execute("SELECT count(*) FROM episode_files e LEFT JOIN releases r ON e.release=r.id WHERE r.id IS NULL OR e.movie<>r.movie OR e.torrent<>json_extract(r.data,'$.torrent_id')").fetchone()[0]
    assert not conflicts, conflicts[:10]
    assert not broken, broken
    assert db.execute('PRAGMA integrity_check').fetchone()[0]=='ok'
    print('PASS: all',len(releases),'releases in',len(groups),'cards; zero identity conflicts and stale episode links',flush=True)
    with httpx.Client(base_url=config['public_url'],verify=ssl.create_default_context(cafile=config['tls_cert']),timeout=20,trust_env=False) as client:
        response = client.post('/v1/pair',json={'token':store.invite('emulator-test')}); response.raise_for_status()
        token = response.json()['key']; client.headers['Authorization']='Bearer '+token
        try:
            selected = []
            for title in ('Футурама','Симпсоны','One Piece. Большой куш','Гангстерленд','Игра престолов','Настоящая игра престолов'):
                item = next(r for r in releases.values() if r['title']==title and r['provider'] in config['providers'])
                selected.append(item['movie'])
                response = client.get('/v1/movies/'+item['movie']); response.raise_for_status()
                card = response.json(); assert card['catalog_identity_version']==3
                assert all(s['release'] in {r['id'] for r in card['releases']} for w in card['works'] for s in w['sources'])
                print('LIVE',title,item['movie'],len(card['releases']),'releases',flush=True)
            assert len(set(selected))==len(selected), 'Unrelated works reunited'
            progress = client.get('/v1/index-status'); progress.raise_for_status()
            print('TRACKER RECHECK',json.dumps(progress.json().get('identity_rechecks')),flush=True)
        finally:
            with store.connect() as connection:
                connection.execute('DELETE FROM sessions WHERE hash=?',(digest(token),))
