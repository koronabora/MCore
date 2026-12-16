"""Complete torrent inventories, independent of directly playable source files."""
from collections import Counter
import json
from pathlib import PurePosixPath
import re
import time

PLAYABLE = {'.mkv', '.mp4', '.avi', '.webm', '.mov', '.m4v', '.ts'}
OTHER_VIDEO = {'.vob', '.m2ts', '.mts', '.mpg', '.mpeg', '.wmv', '.asf', '.flv', '.rm', '.rmvb', '.ogv', '.3gp', '.mxf', '.divx', '.f4v'}
IMAGES = {'.iso', '.img', '.mdf', '.nrg', '.bin'}


def inventory(info):
    import libtorrent as lt
    files = info.files()
    return dict(name=info.name(), bytes=info.total_size(), private=info.priv(),
                piece_length=info.piece_length(), files=[dict(index=i, name=files.file_path(i),
                size=files.file_size(i), pad=bool(files.file_flags(i) & lt.file_storage.flag_pad_file))
                for i in range(files.num_files())])


def describe(manifest):
    counts, kinds, groups = Counter(), set(), {}
    playable = unsupported = payload = 0
    for item in manifest['files']:
        if item.get('pad'):
            continue
        name = item['name'].replace('\\', '/')
        lower = name.lower()
        suffix = PurePosixPath(lower).suffix
        counts[suffix or '(none)'] += 1
        payload += item['size']
        playable += suffix in PLAYABLE
        unsupported += suffix in OTHER_VIDEO or suffix in IMAGES
        kind = None
        match = re.search(r'(?i)(?:^|/)(VIDEO_TS|BDMV)(?:/|$)', name)
        if match:
            kind = 'dvd' if match[1].lower() == 'video_ts' else 'bluray'
            root = name[:match.start()].rstrip('/')
            key = kind+':'+root
            group = groups.setdefault(key, dict(kind=kind, root=root, files=0, bytes=0))
            group['files'] += 1
            group['bytes'] += item['size']
        elif suffix in IMAGES:
            kind = 'disc_image'
        elif suffix in OTHER_VIDEO:
            kind = 'other_video'
        elif suffix in {'.rar', '.zip', '.7z'} or re.fullmatch(r'\.r\d\d', suffix):
            kind = 'archive'
        if kind:
            kinds.add(kind)
    needs_conversion = bool(kinds & {'dvd', 'bluray', 'disc_image', 'other_video'})
    status = 'playable' if playable else 'needs_conversion' if needs_conversion else 'archive' if 'archive' in kinds else 'no_video'
    return dict(status=status, file_count=len(manifest['files']), bytes=payload,
                playable_files=playable, unsupported_media_files=unsupported,
                kinds=sorted(kinds), extensions=dict(sorted(counts.items())),
                disc_groups=list(groups.values()), needs_conversion=needs_conversion)


def save(store, release, torrent, manifest):
    if manifest is None:
        return
    from .dvd import schedule
    schedule(store,release,torrent,manifest)
    from .media_sources import schedule as schedule_media
    schedule_media(store,release,torrent,manifest)
    data = dict(manifest, torrent=torrent, summary=describe(manifest))
    raw = json.dumps(data, ensure_ascii=False, sort_keys=True,separators=(',',':'))
    with store.connect() as db:
        old = db.execute('SELECT data FROM torrent_manifests WHERE release=?', (release,)).fetchone()
        if old and (old['data'] == raw or json.loads(old['data']) == data):
            return
        db.execute('INSERT OR REPLACE INTO torrent_manifests VALUES (?,?,?,?)', (release,torrent,raw,time.time()))
        db.execute('INSERT INTO source_versions(release,revision) VALUES (?,1) ON CONFLICT(release) DO UPDATE SET revision=revision+1', (release,))


def summaries(store, releases):
    ids = tuple(r['id'] for r in releases)
    by_id = {r['id']:r for r in releases}
    with store.connect() as db:
        rows = db.execute('SELECT release,torrent,data FROM torrent_manifests WHERE release IN ('+(','.join('?' for _ in ids) or 'NULL')+')',ids).fetchall()
    return [dict(json.loads(row['data'])['summary'], release=row['release'], torrent=row['torrent'])
            for row in rows if not by_id[row['release']].get('torrent_id') or by_id[row['release']]['torrent_id']==row['torrent']]
