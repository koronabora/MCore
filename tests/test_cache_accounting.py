from mcore.store import Store
from mcore.torrents import cache_accounting


def test_dormant_payload_counts_toward_quota_without_loading_magnet_backlog(tmp_path):
    store=Store(tmp_path)
    with store.connect() as db:
        db.executemany('INSERT INTO torrents(id,magnet,size,added) VALUES (?,?,?,?)',[
            ('offline','magnet:offline',1000,0),('new','magnet:new',0,3),('old','magnet:old',200,2),
            *[('metadata'+str(i),'magnet:large-inventory-only',0,1) for i in range(200)]])
        reserved,rows=cache_accounting(db,{'new':object(),'old':object()})
        assert reserved==1200
        assert [dict(row) for row in rows]==[{'id':'old','size':200},{'id':'new','size':0}]
        assert cache_accounting(db,{})==(1200,[])
