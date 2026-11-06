import json
from pathlib import Path
import runpy
from mcore.catalog import normalize
from mcore.store import Store


def test_audit_detects_technical_mismerge_and_separate_duplicate_cards(tmp_path):
    store=Store(tmp_path)
    rows=[
        ('1','Wrong One (1 сезон: 1-10 серии) / 2024 / WEB-DLRip','mixed'),
        ('2','Wrong Two (1 сезон: 1-10 серии) / 2024 / WEB-DLRip','mixed'),
        ('3','Название / Real Original / Сезон: 1 [2020, HDTV]','left'),
        ('4','Название / Real Original / Сезон: 2 [2021, HDTV]','right')]
    with store.connect() as db:
        for rid,title,mid in rows:
            item=normalize('rutracker',{'Id':rid,'Title':title})
            item['movie']=mid
            db.execute('INSERT INTO releases VALUES (?,?,?,?)',(item['id'],mid,json.dumps(item),1))
    before=store.path.read_bytes()
    audit=runpy.run_path(str(Path(__file__).resolve().parents[1]/'tools/audit-catalog-identities.py'))['audit']
    result=audit(store.path)
    assert result['releases']==4 and result['cards']==3
    assert [r['movie'] for r in result['internal_conflicts']]==['mixed']
    assert len(result['duplicate_components'])==1
    assert result['duplicate_components'][0]['movies']==['left','right']
    assert result['duplicate_components'][0]['strong_evidence']
    assert store.path.read_bytes()==before
