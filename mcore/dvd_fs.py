"""Read-only DVD file view for native libdvdread/libdvdnav (separate service).

Only short-lived mappings written by MCore are visible. All bytes come from
its verified-piece loopback endpoint, never from sparse torrent files.
"""
import errno
import json
import os
from pathlib import Path
import re
import stat
import sys
import urllib.request
from urllib.parse import urlsplit

try:
    from fusepy import FUSE, Operations, FuseOSError
except ImportError:
    from fuse import FUSE, Operations, FuseOSError


class DVDView(Operations):
    def __init__(self, mappings):
        self.mappings = Path(mappings)
        self.http = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def resolve(self, path):
        parts = path.strip('/').split('/') if path != '/' else []
        if not parts:
            return None, None
        if not re.fullmatch('[a-f0-9]{32}', parts[0]):
            raise FuseOSError(errno.ENOENT)
        try:
            data = json.loads((self.mappings/(parts[0]+'.json')).read_text())
        except (OSError, ValueError):
            raise FuseOSError(errno.ENOENT)
        if data.get('tree'):
            relative='/'.join(parts[1:])
            if relative in data['files']:
                return data,data['files'][relative]
            if not relative or any(name.startswith(relative+'/') for name in data['files']):
                return data,None
            raise FuseOSError(errno.ENOENT)
        if len(parts) == 1 or parts[1:] == ['VIDEO_TS']:
            return data, None
        if len(parts) != 3 or parts[1] != 'VIDEO_TS' or parts[2] not in data['files']:
            raise FuseOSError(errno.ENOENT)
        return data, data['files'][parts[2]]

    def getattr(self, path, fh=None):
        data, file = self.resolve(path)
        return dict(st_mode=(stat.S_IFREG|0o400) if file else (stat.S_IFDIR|0o500),
            st_nlink=1 if file else 2, st_size=file['size'] if file else 0,
            st_uid=os.getuid(), st_gid=os.getgid(), st_mtime=0, st_ctime=0, st_atime=0)

    def readdir(self, path, fh):
        data, file = self.resolve(path)
        if file:
            raise FuseOSError(errno.ENOTDIR)
        if path == '/':
            return ['.','..',*(p.stem for p in self.mappings.glob('*.json'))]
        if data.get('tree'):
            relative='/'.join(path.strip('/').split('/')[1:])
            prefix=relative+'/' if relative else ''
            return ['.','..',*sorted({name[len(prefix):].split('/')[0] for name in data['files'] if name.startswith(prefix)})]
        return ['.','..',*(data['files'] if path.endswith('/VIDEO_TS') else ['VIDEO_TS'])]

    def open(self, path, flags):
        _, file = self.resolve(path)
        if not file or flags & (os.O_WRONLY|os.O_RDWR):
            raise FuseOSError(errno.EACCES)
        return 0

    def read(self, path, size, offset, fh):
        data, file = self.resolve(path)
        if not file:
            raise FuseOSError(errno.EISDIR)
        end = min(file['size'], offset+size)-1
        if end < offset:
            return b''
        url = data['url']+'/'+str(file['index'])
        parsed = urlsplit(url)
        if parsed.scheme != 'http' or parsed.hostname != '127.0.0.1':
            raise FuseOSError(errno.EACCES)
        try:
            request = urllib.request.Request(url, headers={'Range':f'bytes={offset}-{end}'})
            with self.http.open(request, timeout=100) as response:
                if response.status != 206:
                    raise ValueError('Range required')
                result = response.read(end-offset+2)
                if len(result) != end-offset+1:
                    raise ValueError('Short DVD read')
                return result
        except (OSError, ValueError):
            raise FuseOSError(errno.EIO)


if __name__ == '__main__':
    FUSE(DVDView(sys.argv[1]), sys.argv[2], foreground=True, ro=True,
         attr_timeout=0, entry_timeout=0, negative_timeout=0)
