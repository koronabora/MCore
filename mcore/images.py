"""Bounded image proxy; resolve and connect to the same public IP to prevent SSRF."""
import asyncio
import ipaddress
import socket
import hashlib
import os
from pathlib import Path
import tempfile
import time
import httpx
from io import BytesIO
from PIL import Image


async def image_bytes(url, poster=False, screenshot=False):
    from .metadata import usable_image_url
    if not usable_image_url(url):
        raise ValueError('Not a media image')
    async with httpx.AsyncClient(timeout=15, trust_env=False) as client:
        for _ in range(4):
            parsed = httpx.URL(url)
            if parsed.scheme not in ('https', 'http') or parsed.port not in (None, 80, 443) or parsed.userinfo:
                raise ValueError('Invalid image URL')
            addresses = await asyncio.to_thread(socket.getaddrinfo, parsed.host, parsed.port or (443 if parsed.scheme=='https' else 80), 0, socket.SOCK_STREAM)
            ips = [ipaddress.ip_address(a[4][0]) for a in addresses]
            if not ips or any(not ip.is_global for ip in ips):
                raise ValueError('Image host must resolve to public addresses')
            target = parsed.copy_with(host=str(ips[0]))
            async with client.stream('GET', target, headers={'Host': parsed.netloc.decode(), 'User-Agent': 'MCore/0.2.0'},
                                     extensions={'sni_hostname': parsed.host}) as response:
                if response.is_redirect:
                    url = str(parsed.join(response.headers['location']))
                    continue
                response.raise_for_status()
                media = response.headers.get('content-type', '').split(';')[0]
                if media not in ('image/jpeg', 'image/png', 'image/webp'):
                    raise ValueError('Unsupported image type')
                chunks, total = [], 0
                async for chunk in response.aiter_bytes():
                    total += len(chunk)
                    if total > 4*1024*1024:
                        raise ValueError('Image too large')
                    chunks.append(chunk)
                data = b''.join(chunks)
                if poster:
                    await asyncio.to_thread(validate_poster, data)
                if screenshot:
                    await asyncio.to_thread(validate_screenshot, data)
                return data, media
    raise ValueError('Too many image redirects')


def validate_poster(data):
    try:
        with Image.open(BytesIO(data)) as image:
            width, height = image.size
            if width < 180 or height < 240 or width > height*1.35 or width*height > 25000000:
                raise ValueError('Not a usable poster')
            image.verify()
    except (OSError, Image.DecompressionBombError) as error:
        raise ValueError('Invalid poster') from error


def validate_screenshot(data):
    try:
        with Image.open(BytesIO(data)) as image:
            width, height = image.size
            if width < 320 or height < 180 or not 1 <= width/height <= 2.5 or width*height > 25000000:
                raise ValueError('Not a usable video screenshot')
            image.verify()
    except (OSError, Image.DecompressionBombError) as error:
        raise ValueError('Invalid screenshot') from error


class ImageCache:
    """Persistent validated media, independent of the evictable video cache."""
    def __init__(self, store, fetch=image_bytes):
        self.store, self.fetch = store, fetch
        self.root = Path(store.path).parent/'images'
        self.limit = asyncio.Semaphore(2)
        self.tasks = {}

    @staticmethod
    def key(url, kind):
        return hashlib.sha256((kind+'\n'+url).encode()).hexdigest()

    def path(self, key):
        return self.root/key[:2]/(key+'.image')

    def enqueue(self, release, db):
        from .metadata import usable_image_url
        media = [(release.get('poster'), 'poster')]
        media += [(url, 'screenshot') for url in (release.get('screenshots') or [])[:3]]
        for url, kind in media:
            if isinstance(url, str) and url.startswith(('http://', 'https://')) and usable_image_url(url):
                db.execute('INSERT OR IGNORE INTO image_jobs(key,url,kind,due) VALUES (?,?,?,?)',
                           (self.key(url, kind), url, kind, time.time()))

    def read(self, url, kind):
        try:
            raw = self.path(self.key(url, kind)).read_bytes()
            media, data = raw.split(b'\n', 1)
            if media not in (b'image/jpeg', b'image/png', b'image/webp'):
                return None
            (validate_poster if kind == 'poster' else validate_screenshot)(data)
            return data, media.decode('ascii')
        except (OSError, ValueError):
            return None

    async def cached(self, url, kind):
        return await asyncio.to_thread(self.read, url, kind)

    def write(self, url, kind, data, media):
        if media not in ('image/jpeg', 'image/png', 'image/webp'):
            raise ValueError('Unsupported cached image type')
        (validate_poster if kind == 'poster' else validate_screenshot)(data)
        path = self.path(self.key(url, kind))
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(dir=path.parent, prefix='.image-')
        try:
            with os.fdopen(fd, 'wb') as output:
                output.write(media.encode('ascii')+b'\n'+data)
                output.flush()
                os.fsync(output.fileno())
            os.replace(temporary, path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)

    async def get(self, url, kind):
        cached = await self.cached(url, kind)
        if cached:
            return cached
        key = self.key(url, kind)
        task = self.tasks.get(key)
        if task is None:
            if len(self.tasks) >= 16:
                raise ValueError('Image fetch capacity reached')
            task = asyncio.create_task(self.download(url, kind))
            self.tasks[key] = task
            def done(finished):
                self.tasks.pop(key, None)
                if not finished.cancelled():
                    finished.exception()  # Observe failures even if caller disconnected.
            task.add_done_callback(done)
        return await asyncio.shield(task)

    async def download(self, url, kind):
        key = self.key(url, kind)
        with self.store.connect() as db:
            db.execute('INSERT OR IGNORE INTO image_jobs(key,url,kind,due) VALUES (?,?,?,?)',
                       (key, url, kind, time.time()))
            job = db.execute('SELECT * FROM image_jobs WHERE key=?', (key,)).fetchone()
        if job['attempts'] and job['due'] > time.time():
            raise ValueError('Image retry deferred')
        try:
            async with self.limit:
                # Another caller may have filled the cache while this task waited.
                cached = await self.cached(url, kind)
                if cached:
                    return cached
                result = await asyncio.wait_for(self.fetch(url, **{kind: True}), timeout=65)
                await asyncio.to_thread(self.write, url, kind, *result)
            with self.store.connect() as db:
                db.execute("UPDATE image_jobs SET completed=?,attempts=0,error='' WHERE key=?", (time.time(), key))
            return result
        except (ValueError, OSError, TimeoutError, httpx.HTTPError) as error:
            with self.store.connect() as db:
                delay = min(86400, 300*2**min(job['attempts'], 9))
                db.execute('UPDATE image_jobs SET completed=0,attempts=attempts+1,due=?,error=? WHERE key=?',
                           (time.time()+delay, type(error).__name__, key))
            raise

    async def run(self):
        async def one(job):
            try:
                await self.get(job['url'], job['kind'])
                with self.store.connect() as db:
                    db.execute("UPDATE image_jobs SET completed=?,attempts=0,error='' WHERE key=?", (time.time(), job['key']))
            except (ValueError, OSError, TimeoutError, httpx.HTTPError):
                pass
        while True:
            with self.store.connect() as db:
                now = time.time()
                first, retries = [db.execute(f'''SELECT * FROM image_jobs INDEXED BY image_{lane}_lane
                    WHERE completed=0 AND attempts{condition} AND due<=? ORDER BY due LIMIT 2''',
                    (now,)).fetchall() for lane,condition in (('first','=0'),('retry','>0'))]
                jobs = (first[:1]+retries+first[1:])[:2]
            if jobs:
                await asyncio.gather(*(one(job) for job in jobs))
            await asyncio.sleep(2)

    async def close(self):
        tasks = list(self.tasks.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
