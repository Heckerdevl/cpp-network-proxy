"""Offline integration suite. No external destinations or real credentials."""
import os, socket, subprocess, sys, tempfile, threading, time, unittest
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

binary = Path(sys.argv.pop(1)).resolve()
host = '127.0.0.1'
gate = threading.Event()
barrier = threading.Barrier(4, timeout=3)


class Origin(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        if self.path == '/sync':
            barrier.wait()
        if self.path == '/stream':
            self.send_response(200)
            self.send_header('Content-Length', str(1 + 128*65536))
            self.end_headers()
            self.wfile.write(b'A')
            if gate.wait(3):
                for _ in range(128):
                    self.wfile.write(b'x'*65536)
            return
        if self.path == '/chunk':
            self.wfile.write(b'HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n2\r\nok\r\n0\r\n\r\n')
            return
        data = self.path.encode()
        if self.command == 'POST':
            data = self.rfile.read(int(self.headers['Content-Length']))
        if 'X-Local' in self.headers:
            data = b'bad'
        self.send_response(200)
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(data)

    do_POST = do_HEAD = do_GET


def port():
    with socket.socket() as s:
        s.bind((host, 0))
        return s.getsockname()[1]


def launch(directory, target=0, rules='blocked.test\n*.blocked.test\n127.0.0.2\n'):
    p = port()
    root = Path(directory)
    (root/'rules').write_text(rules)
    (root/'cfg').write_text(f'port={p}\nrules=rules\nlog=access\nworkers=4\ntimeout=5\n')
    args = [binary, 'cfg']
    if target:
        args += ['--demo-port', str(target)]
    proc = subprocess.Popen(args, cwd=root, stdout=subprocess.PIPE, text=True)
    if 'Listening' not in proc.stdout.readline():
        raise RuntimeError('Startup failed')
    return proc, p


def stop(proc):
    proc.terminate()
    proc.wait(8)
    proc.stdout.close()
    if os.name != 'nt':
        assert proc.returncode == 0


def raw(data, p=None):
    with socket.create_connection((host, p or proxy), 6) as s:
        s.sendall(data)
        return s.makefile('rb').read()


def curl(path, *args):
    return subprocess.check_output(['curl', '-qsS', '--max-time', '8', '--noproxy', '',
                                    '-x', f'http://{host}:{proxy}', *args,
                                    f'http://{host}:{origin.server_port}{path}'])


def setUpModule():
    global tmp, origin, proxy, process, authority
    tmp = tempfile.TemporaryDirectory()
    origin = ThreadingHTTPServer((host, 0), Origin)
    threading.Thread(target=origin.serve_forever, daemon=True).start()
    authority = f'{host}:{origin.server_port}'.encode()
    process, proxy = launch(tmp.name, origin.server_port)


def tearDownModule():
    stop(process)
    origin.shutdown()
    origin.server_close()
    print('Sample records:')
    lines = (Path(tmp.name)/'access').read_text().splitlines()
    for status in (200, 403, 400):
        print(next(line for line in lines if f'status={status} ' in line))
    tmp.cleanup()


class Proxy(unittest.TestCase):
    def test_absolute(self):
        self.assertEqual(curl('/hello?q=1'), b'/hello?q=1')

    def test_block(self):
        with tempfile.TemporaryDirectory() as d:
            proc, p = launch(d)
            try:
                for h in ['BLOCKED.TEST.', 'a.blocked.test', '127.0.0.2', '10.1.1.1',
                          '169.254.169.254', '127.0.0.1', '192.168.0.1', '100.64.0.1']:
                    self.assertIn(b'403 Forbidden', raw(f'GET / HTTP/1.1\r\nHost: {h}\r\n\r\n'.encode(), p))
            finally:
                stop(proc)
        with tempfile.TemporaryDirectory() as d:
            proc, p = launch(d, origin.server_port, host+'\n')
            try:
                self.assertIn(b'403', raw(b'GET / HTTP/1.1\r\nHost: '+authority+b'\r\n\r\n', p))
            finally:
                stop(proc)

    def test_chunked_response(self):
        self.assertEqual(curl('/chunk'), b'ok')

    def test_concurrent(self):
        with ThreadPoolExecutor(4) as pool:
            self.assertEqual(list(pool.map(curl, ['/sync']*4)), [b'/sync']*4)

    def test_disconnect(self):
        for _ in range(16):
            with socket.create_connection((host, proxy)) as s:
                s.sendall(b'GET /')
        self.assertEqual(curl('/alive'), b'/alive')

    def test_failure(self):
        with tempfile.TemporaryDirectory() as d:
            unused = port()
            proc, p = launch(d, unused)
            try:
                self.assertIn(b'502 Bad Gateway', raw(f'GET / HTTP/1.1\r\nHost: {host}:{unused}\r\n\r\n'.encode(), p))
            finally:
                stop(proc)

    def test_head(self):
        self.assertIn(b'Content-Length: 5', curl('/head', '-I'))

    def test_invalid_config(self):
        with tempfile.TemporaryDirectory() as d:
            for bad in ['workers=0', 'port=65536', 'listen=0.0.0.0', 'foo=yes', 'port=2\nport=3']:
                (Path(d)/'cfg').write_text('rules=rules\nlog=log\n'+bad)
                (Path(d)/'rules').write_text('')
                self.assertNotEqual(subprocess.run([binary, 'cfg'], cwd=d, capture_output=True, timeout=3).returncode, 0)

    def test_logging(self):
        curl('/private-marker', '-H', 'X-Test: header-marker')
        raw(b'GET / HTTP/1.1\r\nHost: blocked.test\r\n\r\n')
        time.sleep(.1)
        log = (Path(tmp.name)/'access').read_text()
        self.assertIn('action=allowed status=200 bytes=', log)
        self.assertIn('action=blocked status=403', log)
        self.assertNotIn('marker', log)

    def test_malformed(self):
        for h in [b'Bad', b'GET / HTTP/1.1', b'GET / HTTP/1.1\r\nHost: a\r\nHost: b',
                  b'POST / HTTP/1.1\r\nHost: a\r\nContent-Length: -2',
                  b'POST / HTTP/1.1\r\nHost: a\r\nContent-Length: 1\r\nTransfer-Encoding: chunked']:
            self.assertIn(b'400 Bad Request', raw(h+b'\r\n\r\n'))

    def test_origin_form(self):
        self.assertTrue(raw(b'GET /ok HTTP/1.1\r\nHost: '+authority+
                            b'\r\nConnection: X-Local\r\nX-Local: test\r\n\r\n').endswith(b'/ok'))

    def test_post(self):
        self.assertEqual(curl('/', '--data-binary', 'test=abc'), b'test=abc')
        with socket.create_connection((host, proxy), 6) as s:
            for part in [b'POST / HTTP/1.1\r\nHo', b'st: '+authority+b'\r\nContent-Length: 4\r\n\r\na', b'\0bcEXTRA']:
                s.sendall(part)
                time.sleep(.02)
            self.assertTrue(s.makefile('rb').read().endswith(b'a\0bc'))

    def test_stream(self):
        with socket.create_connection((host, proxy), 6) as s:
            s.sendall(b'GET /stream HTTP/1.1\r\nHost: '+authority+b'\r\n\r\n')
            reader = s.makefile('rb')
            while reader.readline() not in (b'\r\n', b''):
                pass
            self.assertEqual(reader.read(1), b'A')
            gate.set()
            self.assertEqual(len(reader.read()), 8388608)


if __name__ == '__main__':
    unittest.main(verbosity=2)
