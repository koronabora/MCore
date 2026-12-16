"""Transactional queue totals. Moving time windows are read from indexed deadlines."""

TABLES = {
    'sync_jobs': 'kind',
    'source_index_jobs': "'files'",
    'image_jobs': 'kind',
}


def install(db):
    if db.execute("SELECT 1 FROM sync_state WHERE key='queue-totals-v1'").fetchone():
        return
    db.execute('BEGIN IMMEDIATE')
    if db.execute("SELECT 1 FROM sync_state WHERE key='queue-totals-v1'").fetchone():
        return
    db.execute('''CREATE TABLE queue_totals (
        queue TEXT,kind TEXT,total INTEGER,completed INTEGER,retrying INTEGER,
        PRIMARY KEY(queue,kind)) WITHOUT ROWID''')
    for table, kind in TABLES.items():
        retry = 'attempts>0' if table=='sync_jobs' else 'attempts>0 AND completed=0'
        db.execute(f'''INSERT INTO queue_totals
            SELECT '{table}',{kind},count(*),sum(completed>0),sum({retry})
            FROM {table} GROUP BY {kind}''')
        def delta(row, sign):
            key = row+'.kind' if kind=='kind' else kind
            retrying = retry.replace('attempts',row+'.attempts').replace('completed',row+'.completed')
            return f'''INSERT INTO queue_totals VALUES
                ('{table}',{key},{sign}1,{sign}({row}.completed>0),{sign}({retrying}))
                ON CONFLICT(queue,kind) DO UPDATE SET total=total+excluded.total,
                completed=completed+excluded.completed,retrying=retrying+excluded.retrying;'''
        add, remove = delta('NEW','+'), delta('OLD','-')
        change = '(OLD.completed>0)!=(NEW.completed>0) OR (OLD.attempts>0)!=(NEW.attempts>0)'
        if kind=='kind':
            change += ' OR OLD.kind!=NEW.kind'
        for action, condition, body in [('INSERT','',add),('DELETE','',remove),
                                        ('UPDATE','WHEN '+change,remove+add)]:
            db.execute(f'''CREATE TRIGGER totals_{table}_{action} AFTER {action} ON {table}
                {condition} BEGIN {body} END''')
    db.execute('''CREATE TABLE provider_totals(provider TEXT PRIMARY KEY, releases INTEGER)''')
    db.execute('''INSERT INTO provider_totals SELECT provider_key,count(*) FROM releases
                  WHERE provider_key IS NOT NULL GROUP BY provider_key''')
    db.execute('''CREATE TRIGGER provider_added AFTER INSERT ON releases WHEN NEW.provider_key IS NOT NULL
        BEGIN INSERT INTO provider_totals VALUES(NEW.provider_key,1)
        ON CONFLICT(provider) DO UPDATE SET releases=releases+1; END''')
    db.execute('''CREATE TRIGGER provider_removed AFTER DELETE ON releases
        BEGIN UPDATE provider_totals SET releases=releases-1 WHERE provider=OLD.provider_key; END''')
    db.execute('''CREATE TRIGGER provider_changed AFTER UPDATE OF data ON releases
        WHEN NEW.provider_key IS NOT OLD.provider_key BEGIN
        UPDATE provider_totals SET releases=releases-1 WHERE provider=OLD.provider_key;
        INSERT INTO provider_totals SELECT NEW.provider_key,1 WHERE NEW.provider_key IS NOT NULL
        ON CONFLICT(provider) DO UPDATE SET releases=releases+1; END''')
    db.execute('''CREATE TABLE file_totals AS SELECT count(*) files,count(DISTINCT release) releases
                  FROM source_files''')
    db.execute('''CREATE TRIGGER files_added AFTER INSERT ON source_files
        BEGIN UPDATE file_totals SET files=files+1,
        releases=releases+(NOT EXISTS(SELECT 1 FROM source_files WHERE release=NEW.release LIMIT 1 OFFSET 1)); END''')
    db.execute('''CREATE TRIGGER files_removed AFTER DELETE ON source_files
        BEGIN UPDATE file_totals SET files=files-1,
        releases=releases-(NOT EXISTS(SELECT 1 FROM source_files WHERE release=OLD.release)); END''')
    db.execute('''CREATE TRIGGER files_moved AFTER UPDATE OF release ON source_files
        WHEN OLD.release!=NEW.release BEGIN UPDATE file_totals SET releases=releases
        -(NOT EXISTS(SELECT 1 FROM source_files WHERE release=OLD.release))
        +(NOT EXISTS(SELECT 1 FROM source_files WHERE release=NEW.release LIMIT 1 OFFSET 1)); END''')
    db.execute("INSERT INTO sync_state VALUES ('queue-totals-v1','done')")


def current(db, now):
    """Same schema as the monitor. Count the smaller future tail, not all ready jobs."""
    rows = []
    for row in db.execute('SELECT * FROM queue_totals WHERE total>0 ORDER BY queue,kind'):
        table, kind = row['queue'], row['kind']
        filtered = TABLES[table]=='kind'
        where = 'kind=? AND ' if filtered else ''
        args = (kind,) if filtered else ()
        def scalar(expression, condition, params=()):
            return db.execute(f'SELECT {expression} FROM {table} WHERE {where}{condition}',
                              args+params).fetchone()[0]
        pending = row['total']-row['completed']
        if table=='sync_jobs':
            ready = row['total']-scalar('count(*)','due>?',(now,))
            pending += scalar('count(*)','completed>0 AND due<=?',(now,))
        else:
            ready = pending-scalar('count(*)','completed=0 AND due>?',(now,))
        rows.append(dict(kind=kind,total=row['total'],pending=pending,ready=ready,
                         retrying=row['retrying'],success_hour=scalar('count(*)','completed>?',(now-3600,)),
                         last_success=scalar('max(completed)','completed>=0')))
    return rows
