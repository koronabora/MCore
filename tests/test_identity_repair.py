import json
from mcore.catalog import normalize
from mcore.identity_repair import apply, initialize, plan, inventories
from mcore.store import Store


def insert(db,rid,title,mid,torrent):
    r=normalize('rutracker',{'Id':rid,'Title':title})
    r.update(movie=mid,torrent_id=torrent,identity_version=3)
    db.execute('INSERT INTO releases VALUES (?,?,?,?)',(r['id'],mid,json.dumps(r),1))
    db.execute('INSERT INTO source_files VALUES (?,?,?)',(r['id'],0,json.dumps(dict(name='video.mkv',torrent=torrent))))
    db.execute('INSERT INTO torrent_manifests VALUES (?,?,?,?)',(r['id'],torrent,'{}',1))
    db.execute('INSERT INTO source_index_jobs(release,completed) VALUES (?,1)',(r['id'],))
    db.execute('INSERT INTO episode_files VALUES (?,?,?,?,?,?,?,?)',(r['id'],torrent,0,mid,'s001e0001',1,1,'video.mkv'))
    return r


def test_split_preserves_files_and_moves_only_identified_history(tmp_path):
    store=Store(tmp_path)
    with store.connect() as db:
        initialize(db)
        a=insert(db,'1','Первый / First / Сезон: 1 [2020, HDTV]','mixed','a')
        b=insert(db,'2','Второй / Second / Сезон: 1 [2020, HDTV]','mixed','b')
        db.execute("INSERT INTO history VALUES ('u','mixed',123,10,'a',0)")
        db.execute("INSERT INTO history VALUES ('unknown','mixed',77,10,NULL,NULL)")
        db.execute("INSERT INTO episode_history VALUES ('u','mixed','s001e0001',45,90,0,'b',0,10)")
        db.execute("INSERT INTO season_metadata VALUES ('mixed',1,100,'catalog:old')")
        db.execute("INSERT INTO dvd_catalog VALUES (?,'disc','a',?,1)",(a['id'],json.dumps({'titles':[{'source':'dvd-a'}]})))
        db.execute("INSERT INTO dvd_history VALUES ('u','dvd-a','mixed',99,120,0,1)")
        report=dict(internal_conflicts=[dict(movie='mixed',incompatible_example=[a['id'],b['id']])])
        op=plan(db,report,'split')[0]
        before=inventories(db,[a['id'],b['id']])
    with store.connect() as db:
        db.execute('BEGIN IMMEDIATE')
        assert apply(db,op)=='applied'
        assert inventories(db,[a['id'],b['id']])==before
        assert db.execute("SELECT movie FROM history WHERE user='u'").fetchone()[0]==op['targets'][a['id']]
        assert db.execute("SELECT movie FROM history WHERE user='unknown'").fetchone()[0]=='mixed'
        assert db.execute('SELECT movie FROM episode_history').fetchone()[0]==op['targets'][b['id']]
        assert db.execute('SELECT movie FROM dvd_history').fetchone()[0]==op['targets'][a['id']]
        assert db.execute("SELECT 1 FROM retired_movie_aliases WHERE alias='mixed'").fetchone()
        assert db.execute("SELECT count(*) FROM identity_repair_archive WHERE kind='history'").fetchone()[0]==2
    with store.connect() as db: assert apply(db,op)=='already_applied'


def test_merge_archives_collisions_preserves_aliases_and_external_metadata(tmp_path):
    store=Store(tmp_path)
    with store.connect() as db:
        initialize(db)
        a=insert(db,'1','Фильм / Movie [2020, HDTV]','left','a')
        b=insert(db,'2','Фильм / Movie [2020, HDTV]','right','b')
        db.execute("INSERT INTO history VALUES ('u','left',10,1,NULL,NULL)")
        db.execute("INSERT INTO history VALUES ('u','right',20,2,NULL,NULL)")
        db.execute("INSERT INTO retired_movie_aliases VALUES ('right')")
        db.execute("INSERT INTO season_metadata VALUES ('right',1,10,'external')")
        db.execute("INSERT INTO season_metadata VALUES ('right',2,20,'external')")
        db.execute("INSERT INTO external_episodes VALUES ('right','s001e0001','id',1,1)")
        report=dict(duplicate_components=[dict(movies=['left','right'],strong_evidence=True,complete_pairwise_compatibility=True)])
        op=plan(db,report,'merge')[0]
    with store.connect() as db:
        db.execute('BEGIN IMMEDIATE')
        assert apply(db,op)=='applied'
        assert db.execute("SELECT movie,position FROM history WHERE user='u'").fetchone()[:]==('left',20)
        assert db.execute('SELECT count(*) FROM season_metadata WHERE movie=?',('left',)).fetchone()[0]==2
        assert db.execute('SELECT movie FROM external_episodes').fetchone()[0]=='left'
        assert not db.execute("SELECT 1 FROM retired_movie_aliases WHERE alias='right'").fetchone()
        for r in db.execute('SELECT data FROM releases'):
            assert 'right' in json.loads(r['data'])['movie_aliases']
        assert db.execute("SELECT count(*) FROM identity_repair_archive WHERE kind='history'").fetchone()[0]==2


def test_live_revalidation_skips_changed_identity_but_preserves_new_availability(tmp_path):
    store=Store(tmp_path)
    with store.connect() as db:
        initialize(db)
        a=insert(db,'1','Фильм / Movie [2020, HDTV]','left','a')
        b=insert(db,'2','Фильм / Movie [2020, HDTV]','right','b')
        report=dict(duplicate_components=[dict(movies=['left','right'],strong_evidence=True,complete_pairwise_compatibility=True)])
        op=plan(db,report,'merge')[0]
        a['seeds']=99
        db.execute('UPDATE releases SET data=? WHERE id=?',(json.dumps(a),a['id']))
        b['release_title']='Other [2020]'
        db.execute('UPDATE releases SET data=? WHERE id=?',(json.dumps(b),b['id']))
        assert apply(db,op)=='stale'
        b['release_title']='Фильм / Movie [2020, HDTV]'
        db.execute('UPDATE releases SET data=? WHERE id=?',(json.dumps(b),b['id']))
        assert apply(db,op)=='applied'
        assert json.loads(db.execute('SELECT data FROM releases WHERE id=?',(a['id'],)).fetchone()[0])['seeds']==99


def test_merge_retains_current_card_url_over_outside_historical_alias(tmp_path):
    store=Store(tmp_path)
    with store.connect() as db:
        initialize(db)
        insert(db,'1','Film / Original [2020, HDTV]','left','a')
        insert(db,'2','Film / Original [2020, HDTV]','right','b')
        outside=insert(db,'3','Other / Different [2020, HDTV]','other','c')
        outside['movie_aliases']=['right','keep']
        db.execute('UPDATE releases SET data=? WHERE id=?',(json.dumps(outside),outside['id']))
        op=plan(db,dict(duplicate_components=[dict(movies=['left','right'],strong_evidence=True,complete_pairwise_compatibility=True)]),'merge')[0]
        before=inventories(db,[outside['id']])
        assert apply(db,op)=='applied'
        saved=json.loads(db.execute('SELECT data FROM releases WHERE id=?',(outside['id'],)).fetchone()[0])
        assert saved['movie']=='other' and saved['movie_aliases']==['keep']
        assert inventories(db,[outside['id']])==before
