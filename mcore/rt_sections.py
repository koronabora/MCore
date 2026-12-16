"""RuTracker discovery policy shared by the public tree and forum listings."""
import html
import json
import re
import time
import zlib
from bs4 import BeautifulSoup

VIDEO = {'2','18','20','28','10','39'}
BRANCHES = {'26': {'2235','2238'}, '19': {'2185','240'}, '24': {'1202'}, '29': {'957'}}
# First-pass anchors also work during a tree outage. Never seed the mixed parent
# categories (games, software, news, etc.) wholesale.
ANCHORS = frozenset('''1574 1908 864 863 2535 2534 1936 1363 2082 2241
    1980 1981 1982 1983 1984 1985 2151 1298 674 1694 2487 2182 2181 2180
    2179 2186 700 1926 287 286 240 2415 807 847 1167'''.split())
NONVIDEO = {'1386','2484','1332'}
SKIP = re.compile(r'помощ|обсуж|^переводы:|^звуковые дорожки|^авторский перевод|^закадровый перевод|'
                  r'заявк|предложен|подборки ссылок|акт[её]р|режисс[её]р|саундтрек|'
                  r'^(?:озвучка|ищу|общение|для общения|поговорим|правила|фильмографии|анонсы)\b',re.I)
MEDIA = re.compile(r'\b(?:кино|фильмы|мультфильмы|сериалы|дорамы|аниме|видеоуроки|видео|телепередачи)\b',re.I)
WEEK = 7*86400


def allowed(fid,title):
    return fid not in NONVIDEO and not SKIP.search(title.strip())


def selected(category,parent,fid,title):
    if not allowed(fid,title):
        return False
    if category in VIDEO:
        return parent not in {'214','1853'}
    if fid in ANCHORS:
        return True
    if parent in BRANCHES.get(category, set()):
        return not title.startswith('Архив')
    if category=='4' and parent=='196':
        return bool(MEDIA.search(title)) and not title.startswith('Разное')
    return category in ('24','26','19','29','11') and bool(re.match(
        r'^(?:фильмы|сериалы|мультфильмы|дорамы|аниме|видеоуроки|видео для|музыкальное видео)\b',title,re.I))


def parse_tree(raw):
    if raw.lstrip().startswith('<'):
        raw=BeautifulSoup(raw,'html.parser').get_text(strip=True)
    try:
        data=json.loads(raw)['result']
        tree,names=data['tree'],data['f']
        if not VIDEO.issubset(tree) or not isinstance(names,dict):
            raise ValueError('Incomplete forum tree')
        result={}
        for category,parents in tree.items():
            for parent,children in parents.items():
                if not isinstance(children,list):
                    raise ValueError('Invalid forum children')
                for fid in [parent,*map(str,children)]:
                    title=html.unescape(names[fid]).strip()
                    if not re.fullmatch('[0-9]{1,9}',fid) or not title or fid in result:
                        raise ValueError('Invalid forum')
                    result[fid]=(title,category=='18' or bool(re.search('сериал|аниме|мультфильм',title,re.I)),
                                 selected(category,parent,fid,title))
        if set(result)!=set(names) or len(result)<1000:
            raise ValueError('Incomplete forum list')
        return result
    except (TypeError,KeyError,AttributeError) as error:
        raise ValueError('Malformed forum tree') from error


def update_tree(store,enqueue,raw):
    entries=parse_tree(raw)
    now=time.time()
    with store.connect() as db:
        db.execute('BEGIN IMMEDIATE')
        for fid,(title,series,include) in entries.items():
            path='/forum/viewforum.php?f='+fid
            db.execute('''INSERT INTO archive_sections VALUES ('rutracker',?,?,?,?,?)
                ON CONFLICT(provider,section) DO UPDATE SET title=excluded.title,
                series=max(series,excluded.series),updated=excluded.updated
                WHERE title<>excluded.title OR series<excluded.series''',
                ('forum:'+fid,path,title,int(series),now))
            if include:
                enqueue(db,'archive','rutracker',{'path':path})
        db.execute("INSERT OR REPLACE INTO sync_state VALUES ('rt-tree',?)",
                   (json.dumps(dict(checked=now,forums=len(entries),selected=sum(v[2] for v in entries.values()))),))


def slow_section(db,section):
    return section!='forum:root' and (section[6:] in NONVIDEO or not db.execute(
        "SELECT 1 FROM archive_seen WHERE provider='rutracker' AND section=? LIMIT 1",(section,)).fetchone())


def spread_empty(db):
    """One-time reschedule from the last success, without touching retry deadlines."""
    if db.execute("SELECT 1 FROM sync_state WHERE key='rt-slow-v1'").fetchone():
        return
    slow={}
    changes=[]
    now=time.time()
    for row in db.execute("""SELECT id,payload FROM sync_jobs WHERE provider='rutracker'
            AND kind='archive' AND completed>0 AND attempts=0"""):
        match=re.search(r'[?&]f=(\d+)',json.loads(row['payload'])['path'])
        if match:
            section='forum:'+match[1]
            if section not in slow:
                slow[section]=slow_section(db,section)
            if slow[section]:
                # Distribute overdue pages across a week instead of a single burst.
                changes.append((WEEK,now+zlib.crc32(row['id'].encode())%WEEK,row['id']))
    db.executemany('UPDATE sync_jobs SET due=max(due,completed+?,?) WHERE id=? AND attempts=0 AND completed>0',changes)
    db.execute("INSERT INTO sync_state VALUES ('rt-slow-v1',?)",(str(len(changes)),))


def visible_rows(db,rows):
    """Search only. Keep direct access and actual video in mixed sections."""
    sections=['forum:'+fid for fid in NONVIDEO|{'1495'}]
    candidates=dict(db.execute("""SELECT release,section FROM archive_seen WHERE provider='rutracker'
        AND section IN (SELECT value FROM json_each(?))""",(json.dumps(sections),)))
    result=[]
    for row in rows:
        rid=row['id']
        if rid in candidates:
            manifest=db.execute("SELECT json_extract(data,'$.summary.status') FROM torrent_manifests WHERE release=?",
                                (rid,)).fetchone()
            status=manifest[0] if manifest else None
            exclude=(status=='no_video' if candidates[rid]=='forum:1495' else status not in ('playable','needs_conversion'))
            if exclude and not db.execute('SELECT 1 FROM source_files WHERE release=? LIMIT 1',(rid,)).fetchone():
                continue
        result.append(row)
    return result
