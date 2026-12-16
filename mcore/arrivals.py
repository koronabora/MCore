"""Revisit listing fronts without creating duplicate requests or resetting failures."""
import json
import re
import time
from . import rt_sections

DAY = 86400
MAX_DEPTH = 3
# Active cinema, animation and ongoing series. Other forums are promoted on a hit.
HOT = set('22 252 313 312 1457 1940 2343 930 1460 1106 9 812 81 842 1803 1171'.split())


def head(path):
    return bool(re.fullmatch(r'/forum/viewforum\.php\?f=\d+|/browse\.php\?c=\d+&page=0',path))


def priority(provider,path):
    return provider=='kinozal' or path.partition('?f=')[2] in HOT


def interval(provider,hot):
    return 600 if provider=='kinozal' else (1800 if hot else 14400)


def register(db,key,provider,path):
    if head(path):
        db.execute('INSERT OR IGNORE INTO archive_watch(job,provider,hot) VALUES (?,?,?)',
                   (key,provider,priority(provider,path)))


def seed(db,provider,normal):
    marker='archive-watch-v1:'+provider
    if db.execute('SELECT 1 FROM sync_state WHERE key=?',(marker,)).fetchone():
        return
    for row in db.execute("SELECT id,payload,completed,due,attempts FROM sync_jobs WHERE kind='archive' AND provider=?",(provider,)):
        path=json.loads(row['payload']).get('path','')
        if not head(path):
            continue
        register(db,row['id'],provider,path)
        # Only shorten an ordinary successful refresh, never a provider deferral,
        # explicit hold, failed retry or weekly empty-section check.
        if row['completed'] and not row['attempts'] and abs(row['due']-row['completed']-normal)<1:
            db.execute('UPDATE sync_jobs SET due=min(due,?) WHERE id=?',
                       (row['completed']+interval(provider,priority(provider,path)),row['id']))
    db.execute('INSERT INTO sync_state VALUES (?,?)',(marker,str(time.time())))


def next_page(db,provider,turn):
    # One shared deadline: normal archive visits and front checks satisfy each other.
    # Rotate through popular, ordinary and overflow pages even during a backlog.
    band=turn%4
    return db.execute('''SELECT j.* FROM archive_watch w CROSS JOIN sync_jobs j ON j.id=w.job
        WHERE w.provider=? AND j.due<=?
        ORDER BY CASE WHEN ?=3 AND w.depth>0 THEN 0
                      WHEN w.depth=0 AND w.hot=? THEN 1 ELSE 2 END,j.due,j.id LIMIT 1''',
        (provider,time.time(),band,int(band in (0,2)))).fetchone()


def follow(db,provider,section,rows,links,depth):
    """Follow a moving first page while its tail has not reached a known topic."""
    if not rows or depth>=MAX_DEPTH:
        return None
    if provider=='rutracker':
        path='/forum/viewforum.php?f='+section.split(':')[1]+'&start='+str(50*(depth+1))
    else:
        path='/browse.php?c='+section.split(':')[1]+'&page='+str(depth+1)
    if path not in links:
        return None
    for row in rows[-5:]:
        if db.execute('SELECT 1 FROM archive_seen WHERE provider=? AND section=? AND release=?',
                      (provider,section,provider+':'+row['Id'])).fetchone():
            return None
    return path


def finish(db,job,path,depth,found,following,normal,delay,slow):
    provider=job['provider']
    if following:
        db.execute('''INSERT OR IGNORE INTO archive_watch(job,provider,depth)
                      VALUES (?,?,?)''',(following,provider,depth+1))
        db.execute('''UPDATE sync_jobs SET due=min(due,?) WHERE id=? AND attempts=0
                      AND completed>0 AND abs(due-completed-?)<1''',(time.time()+delay,following,normal))
    if depth:
        db.execute('DELETE FROM archive_watch WHERE job=?',(job['id'],))
    elif head(path):
        hot=priority(provider,path) or found>0
        register(db,job['id'],provider,path)
        db.execute('UPDATE archive_watch SET hot=?,checks=checks+1 WHERE job=?',(hot,job['id']))
        if not slow:
            return min(normal,interval(provider,hot))
    return max(normal,rt_sections.WEEK) if slow else normal


def progress(db):
    now=time.time()
    return [dict(row) for row in db.execute('''SELECT w.provider,sum(w.depth=0) fronts,
        sum(w.depth>0) overflow,sum(j.due<=?) ready,sum(j.attempts>0) retrying,
        sum(w.checks) checks,max(j.completed) last_success,
        (SELECT count(*) FROM fresh_releases f WHERE f.provider=w.provider AND f.discovered>?) new_24h
        FROM archive_watch w JOIN sync_jobs j ON j.id=w.job GROUP BY w.provider''',(now,now-DAY))]
