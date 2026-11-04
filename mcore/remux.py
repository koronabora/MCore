"""Bounded, stream-copy Matroska output from verified torrent pieces.

Only standalone files are accepted. Disc navigation is a separate input adapter.
No GPU, full-file RAM buffer, or video encoder is involved.
"""
import asyncio
from contextlib import asynccontextmanager, AsyncExitStack
from pathlib import PurePosixPath
import re
import secrets
import time
import sys
import anyio

from .torrents import byte_range


DEMUXERS = {'.vob':'mpeg', '.mpg':'mpeg', '.mpeg':'mpeg',
            '.m2ts':'mpegts', '.mts':'mpegts', '.wmv':'asf', '.asf':'asf',
            '.flv':'flv', '.f4v':'mov', '.rm':'rm', '.rmvb':'rm', '.ogv':'ogg',
            '.3gp':'mov', '.mxf':'mxf', '.divx':'avi'}


def input_format(name):
    path = PurePosixPath(name.replace('\\', '/'))
    if any(p.lower() in ('video_ts', 'bdmv') for p in path.parts) or re.fullmatch(r'(?i)(?:VIDEO_TS|VTS_\d\d_\d)\.VOB', path.name):
        raise ValueError('Disc title or playlist selection is required')
    if path.suffix.lower() not in DEMUXERS:
        raise ValueError('Unsupported standalone remux input')
    return DEMUXERS[path.suffix.lower()]


@asynccontextmanager
async def verified_source(torrents, key, index, files=None, max_bytes=None):
    """Seekable loopback input; no sparse-file reads and no public credentials."""
    sizes = {i:torrents.file(key, i)[3] for i in (files if files is not None else [index])}
    if not sizes or any(size <= 0 for size in sizes.values()):
        raise ValueError('Empty source')
    token = '/'+secrets.token_hex(24)
    clients = set()
    remaining = [max_bytes]
    torrents.active[key] = torrents.active.get(key, 0)+1
    torrents.last_used[key] = time.monotonic()

    async def serve(reader, writer):
        task = asyncio.current_task()
        clients.add(task)
        try:
            raw = await asyncio.wait_for(reader.readuntil(b'\r\n\r\n'), 5)
            lines = raw.decode('ascii').split('\r\n')
            method, url, _ = lines[0].split(' ')
            target = index if url == token and files is None else None
            if files is not None and url.startswith(token+'/') and url[len(token)+1:].isdigit():
                target = int(url[len(token)+1:])
            if target not in sizes or method not in ('GET', 'HEAD'):
                writer.write(b'HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n')
                await writer.drain()
                return
            headers = dict(line.lower().split(':', 1) for line in lines[1:] if ':' in line)
            size = sizes[target]
            try:
                start, end, code = byte_range(headers.get('range', '').strip(), size)
            except ValueError:
                writer.write(f'HTTP/1.1 416 Range Not Satisfiable\r\nContent-Range: bytes */{size}\r\nContent-Length: 0\r\n\r\n'.encode())
                await writer.drain()
                return
            response = f'HTTP/1.1 {code} OK\r\nContent-Length: {end-start+1}\r\nAccept-Ranges: bytes\r\nConnection: close\r\n'
            if code == 206:
                response += f'Content-Range: bytes {start}-{end}/{size}\r\n'
            writer.write((response+'\r\n').encode())
            await writer.drain()
            if method == 'GET':
                async for chunk in torrents.stream(key, target, start, end):
                    if remaining[0] is not None:
                        remaining[0] -= len(chunk)
                        if remaining[0] < 0:
                            raise ValueError('Inspection byte budget exceeded')
                    writer.write(chunk)
                    await asyncio.wait_for(writer.drain(), 15)
        except (OSError, ValueError, TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
            pass
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except OSError:
                pass
            clients.discard(task)

    server = None
    try:
        server = await asyncio.start_server(serve, '127.0.0.1', 0, limit=8192)
        yield f'http://127.0.0.1:{server.sockets[0].getsockname()[1]}{token}'
    finally:
        if server:
            server.close()
            await server.wait_closed()
        pending = list(clients)
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        torrents.active[key] -= 1


class Busy(Exception):
    pass


@asynccontextmanager
async def bluray_source(path, playlist, position):
    token=secrets.token_hex(24)
    process=await asyncio.create_subprocess_exec(sys.executable,'-m','mcore.bluray_input',str(path),str(playlist),token,str(position),
        stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.DEVNULL)
    try:
        port=await asyncio.wait_for(process.stdout.readline(),100)
        if not port.strip().isdigit():
            raise ValueError('Blu-ray playlist could not be opened')
        yield f'http://127.0.0.1:{int(port)}/{token}'
    finally:
        with anyio.CancelScope(shield=True):
            if process.returncode is None:
                process.kill()
            await process.wait()


class Remux:
    def __init__(self, torrents, concurrency=1):
        self.torrents = torrents
        self.concurrency = concurrency
        self.sessions = set()

    async def open(self, key, index, position=0):
        if not 0 <= position <= 604800:
            raise ValueError('Invalid start time')
        info = self.torrents.file(key, index)[1]
        demuxer = input_format(info.files().file_path(index))
        if len(self.sessions) >= self.concurrency:
            raise Busy('Remux capacity busy')
        session = Session(self)
        self.sessions.add(session)
        try:
            await session.stack.enter_async_context(self.torrents.selective(key))
            url = await session.stack.enter_async_context(verified_source(self.torrents, key, index))
            return await self.launch(session, ['-protocol_whitelist','http,tcp','-f',demuxer], url, position)
        except BaseException:
            await session.close()
            raise

    async def dvd(self, context, title, position):
        if len(self.sessions) >= self.concurrency:
            raise Busy('Remux capacity busy')
        session = Session(self)
        self.sessions.add(session)
        try:
            path = await session.stack.enter_async_context(context)
            return await self.launch(session, ['-f','dvdvideo','-title',str(title),'-preindex','0','-trim','0'], str(path), position)
        except BaseException:
            await session.close()
            raise

    async def bluray(self, context, playlist, position):
        if len(self.sessions) >= self.concurrency:
            raise Busy('Remux capacity busy')
        session = Session(self)
        self.sessions.add(session)
        try:
            path = await session.stack.enter_async_context(context)
            url = await session.stack.enter_async_context(bluray_source(path,playlist,position))
            return await self.launch(session, ['-protocol_whitelist','http,tcp','-f','mpegts'], url, 0)
        except BaseException:
            await session.close()
            raise

    async def launch(self, session, options, source, position):
            args = ['ffmpeg', '-nostdin', '-hide_banner', '-loglevel', 'error',
                    '-threads', '1', '-fflags', '+genpts', *options]
            if position:
                args += ['-ss', str(position)]
            args += ['-i', source, '-map', '0:v:0', '-map', '0:a?', '-map', '0:s?',
                     '-c', 'copy', '-f', 'matroska', '-cluster_time_limit', '1000',
                     '-flush_packets', '1', '-live', '1', 'pipe:1']
            session.process = await asyncio.create_subprocess_exec(*args, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE)
            session.diagnostics = asyncio.create_task(session.read_errors())
            session.first = await asyncio.wait_for(session.process.stdout.read(65536), 45)
            if not session.first:
                await session.diagnostics
                raise ValueError('Remux input unavailable or incompatible with Matroska: '+session.error.decode(errors='replace'))
            return session

    async def close(self):
        with anyio.CancelScope(shield=True):
            await asyncio.gather(*(s.close() for s in list(self.sessions)))


class Session:
    def __init__(self, owner):
        self.owner = owner
        self.stack = AsyncExitStack()
        self.process = None
        self.first = b''
        self.error = b''
        self.diagnostics = None
        self.lock = asyncio.Lock()

    async def read_errors(self):
        while chunk := await self.process.stderr.read(4096):
            self.error = (self.error+chunk)[-4096:]

    async def chunks(self):
        try:
            yield self.first
            self.first = b''
            while chunk := await asyncio.wait_for(self.process.stdout.read(65536), 90):
                yield chunk
            if await self.process.wait():
                await self.diagnostics
                raise ValueError('Remux failed before completion: '+self.error.decode(errors='replace'))
        finally:
            await self.close()

    async def close(self):
        # StreamingResponse cancels its AnyIO scope on client disconnect.
        # Cleanup must still reap FFmpeg and close all loopback readers.
        with anyio.CancelScope(shield=True):
            await self._close()

    async def _close(self):
        async with self.lock:
            if self.process and self.process.returncode is None:
                try:
                    self.process.kill()
                except ProcessLookupError:
                    pass
                await self.process.wait()
            if self.diagnostics:
                await self.diagnostics
            await self.stack.aclose()
            self.owner.sessions.discard(self)
