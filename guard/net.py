"""Small JSON-over-HTTP helpers (standard library only) and the shared service clock."""
import http.client
import json
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class Client:
    """One keep-alive connection. A failed call raises OSError; the caller decides what a dead peer means."""
    def __init__(self, port, timeout=10):
        self.port, self.timeout, self.c = port, timeout, None

    def __call__(self, path, body=None):
        while True:
            fresh = self.c is None
            try:
                if fresh:
                    self.c = http.client.HTTPConnection('127.0.0.1', self.port, timeout=self.timeout)
                self.c.request('POST', path, json.dumps(body), {'Content-Type': 'application/json'})
                r = self.c.getresponse()
                code, data = r.status, json.loads(r.read())
                break
            except (OSError, http.client.HTTPException, ValueError) as e:
                self.close()
                if fresh:
                    raise OSError(str(e)) from None             # an old kept-open connection gets one more try, a new one does not
        if code != 200:
            raise OSError(f'{path} answered {code}: {data}')
        return data

    def close(self):
        if self.c:
            self.c.close()
        self.c = None


def serve(port, routes, pages=None):
    """routes: {path: function(body) -> JSON value}. Listens on this computer only."""
    class H(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'
        disable_nagle_algorithm = True

        def _out(self, code, data, kind='application/json'):
            self.send_response(code)
            self.send_header('Content-Type', kind)
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self):
            raw = self.rfile.read(int(self.headers.get('Content-Length', 0)))
            origin = self.headers.get('Origin')
            if origin and origin not in (f'http://127.0.0.1:{port}', f'http://localhost:{port}'):
                return self._out(403, b'{}')                            # another web page open on this computer
            fn = routes.get(self.path)
            if fn is None:
                return self._out(404, b'{}')
            try:
                self._out(200, json.dumps(fn(json.loads(raw or 'null'))).encode())
            except (KeyError, TypeError, ValueError, AssertionError) as e:
                self._out(400, json.dumps(dict(error=str(e))).encode())
            except OSError as e:
                self._out(503, json.dumps(dict(error=str(e))).encode())

        def do_GET(self):
            page = (pages or {}).get(self.path)
            self._out(200, page(), 'text/html; charset=utf-8') if page else self._out(404, b'{}')

        def log_message(self, *a):
            pass

    class S(ThreadingHTTPServer):
        daemon_threads, request_queue_size = True, 64

        def handle_error(self, request, client_address):
            pass                                                        # a peer that vanished mid-call is normal here
    return S(('127.0.0.1', port), H)


class Clock:
    """Service time. speed 1 = real time; a demo can run faster. Shared by all processes through run.json."""
    def __init__(self, t0, wall0, speed):
        self.t0, self.wall0, self.speed = t0, wall0, speed

    def now(self):
        return self.t0 + (time.time() - self.wall0) * self.speed
