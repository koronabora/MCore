"""Private byte-range bridge for an explicitly selected libbluray playlist.

Unlike FFmpeg's bluray protocol, this does not discard titles shorter than 180s.
Runs in a disposable child process so cancelled FUSE reads cannot retain handles.
"""
import ctypes as c
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import sys


def serve(path, playlist, token, position):
    lib=c.CDLL('libbluray.so.2')
    signatures={
        'bd_open':(c.c_void_p,[c.c_char_p,c.c_char_p]),
        'bd_close':(None,[c.c_void_p]),
        'bd_select_playlist':(c.c_int,[c.c_void_p,c.c_uint32]),
        'bd_get_title_size':(c.c_uint64,[c.c_void_p]),
        'bd_seek':(c.c_int64,[c.c_void_p,c.c_uint64]),
        'bd_seek_time':(c.c_int64,[c.c_void_p,c.c_uint64]),
        'bd_read':(c.c_int,[c.c_void_p,c.c_void_p,c.c_int]),
    }
    for name,(result,args) in signatures.items():
        function=getattr(lib,name); function.restype=result; function.argtypes=args
    handle=lib.bd_open(path.encode(),None)
    if not handle:
        raise ValueError('Blu-ray open failed')
    try:
        if lib.bd_select_playlist(handle,playlist)<=0:
            raise ValueError('Blu-ray playlist unavailable')
        offset=lib.bd_seek_time(handle,round(position*90000)) if position else 0
        if offset<0:
            raise ValueError('Blu-ray time seek failed')
        size=lib.bd_get_title_size(handle)-offset
        if not size:
            raise ValueError('Empty Blu-ray playlist')

        class Handler(BaseHTTPRequestHandler):
            def log_message(self,*args):
                pass

            def do_HEAD(self):
                self.respond(False)

            def do_GET(self):
                self.respond(True)

            def respond(self, body):
                from .torrents import byte_range
                self.connection.settimeout(15)
                if self.path!='/'+token:
                    self.send_error(403); return
                try:
                    start,end,code=byte_range(self.headers.get('Range',''),size)
                except ValueError:
                    self.send_error(416); return
                reader=None
                try:
                    if body:
                        reader=lib.bd_open(path.encode(),None)
                        if not reader or lib.bd_select_playlist(reader,playlist)<=0:
                            self.send_error(502); return
                    position=lib.bd_seek(reader,offset+start)-offset if body else start
                    if position<0 or position>start:
                        self.send_error(502); return
                    buffer=c.create_string_buffer(65536)
                    self.send_response(code)
                    self.send_header('Content-Length',str(end-start+1))
                    self.send_header('Accept-Ranges','bytes')
                    self.send_header('Connection','close')
                    if code==206:
                        self.send_header('Content-Range',f'bytes {start}-{end}/{size}')
                    self.end_headers()
                    while body and position<=end:
                        count=lib.bd_read(reader,buffer,min(65536,end-position+1))
                        if count<=0:
                            break
                        skip=max(0,start-position)
                        if skip<count:
                            self.wfile.write(buffer.raw[skip:count])
                        position+=count
                except OSError:
                    pass
                finally:
                    if reader:
                        lib.bd_close(reader)
                    self.close_connection=True

        with ThreadingHTTPServer(('127.0.0.1',0),Handler) as server:
            print(server.server_port,flush=True)
            server.serve_forever()
    finally:
        lib.bd_close(handle)


if __name__=='__main__':
    serve(sys.argv[1],int(sys.argv[2]),sys.argv[3],float(sys.argv[4]))
