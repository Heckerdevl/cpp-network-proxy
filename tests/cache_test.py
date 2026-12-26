"""Offline shared-cache tests. Pass the proxy binary as the first argument."""
import ctypes
import os
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HOST = "127.0.0.1"
BINARY = Path(sys.argv.pop(1)).resolve()


class Origin(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        with self.server.lock:
            self.server.count[self.path] += 1
            seq = self.server.count[self.path]
        if self.path == "/race" and seq == 1:
            self.server.started.set()
            self.server.release.wait(4)
        payload = (self.path + "-" + str(seq)).encode()
        if self.path.startswith("/obj"):
            payload = payload.ljust(1024, b"x")
        if self.path == "/big":
            payload = payload.ljust(1048576, b"x")
        if self.path == "/surplus":
            self.wfile.write(b"HTTP/1.1 200 OK\r\nCache-Control: max-age=120\r\n"
                             + f"Content-Length: {len(payload)}\r\n\r\n".encode()
                             + payload + b"extra")
            return
        if self.path == "/old":
            self.send_response_only(200)
            self.send_header("Date", "Sat, 01 Jan 2000 00:00:00 GMT")
        else:
            self.send_response(200)
        if self.path != "/implicit":
            self.send_header("Cache-Control", {
                "/expire": "max-age=6", "/nostore": "public, no-store, max-age=60",
                "/private": "private, max-age=60", "/nocache": "no-cache, max-age=60",
                "/stale": "max-age=60, s-maxage=0",
                "/broken": "max-age=1x",
            }.get(self.path, "public, max-age=120"))
        extras = {"/expire": ("Age", "4"), "/vary": ("Vary", "Accept-Encoding"),
                  "/cookie": ("Set-Cookie", "demo=1"), "/age": ("Age", "invalid"),
                  "/extra": ("Cache-Control", "private")}
        if self.path in extras:
            self.send_header(*extras[self.path])
        self.send_header("Content-Length", str(len(payload) + (self.path == "/partial")))
        self.end_headers()
        self.wfile.write(payload)

    def do_POST(self):
        self.send_response(204)
        self.end_headers()


def interrupt(proc):
    if os.name == "nt":
        if not ctypes.windll.kernel32.GenerateConsoleCtrlEvent(0, 0):
            raise ctypes.WinError()
    else:
        proc.send_signal(signal.SIGINT)


class CacheTests(unittest.TestCase):
    def setUp(self):
        work = Path(__file__).resolve().parents[1]/".work"
        work.mkdir(exist_ok=True)
        directory = tempfile.TemporaryDirectory(dir=work)
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.origin = ThreadingHTTPServer((HOST, 0), Origin)
        self.origin.count = Counter()
        self.origin.lock = threading.Lock()
        self.origin.started = threading.Event()
        self.origin.release = threading.Event()
        threading.Thread(target=self.origin.serve_forever, daemon=True).start()
        self.addCleanup(self.origin.server_close)
        self.addCleanup(self.origin.shutdown)
        self.auth = f"{HOST}:{self.origin.server_port}"
        with socket.socket() as sock:
            sock.bind((HOST, 0))
            self.port = sock.getsockname()[1]
        self.args = [BINARY, "cfg", "--demo-port", str(self.origin.server_port)]
        (self.root/"rules").write_text("blocked.test\n")
        self.base = f"port={self.port}\nrules=rules\nlog=access\n"

    def launch(self, options="cache_enabled=true\n"):
        (self.root/"cfg").write_text(self.base + options)
        self.proc = subprocess.Popen(self.args, cwd=self.root, stdout=subprocess.PIPE, text=True)
        self.addCleanup(self.finish)
        self.assertIn("Listening", self.proc.stdout.readline())

    def finish(self):
        if self.proc.poll() is not None:
            return
        try:
            interrupt(self.proc)
            self.assertEqual(self.proc.wait(12), 0)
            self.proc.stdout.readline()
            line = self.proc.stdout.readline()
            self.assertTrue(line.startswith("Cache "), line)
            stats = dict(item.split("=") for item in line.split()[1:])
            return {k: float(v) for k, v in stats.items()}
        finally:
            if self.proc.poll() is None:
                self.proc.kill()
                self.proc.wait()
            self.proc.stdout.close()

    def request(self, path="/a", headers="", method="GET", host=None, status=200):
        wire = f"{method} {path} HTTP/1.1\r\nHost: {host or self.auth}\r\n{headers}\r\n"
        with socket.create_connection((HOST, self.port), 5) as client:
            client.sendall(wire.encode())
            with client.makefile("rb") as stream:
                head, body = stream.read().split(b"\r\n\r\n", 1)
        self.assertEqual(int(head.split()[1]), status)
        return head, body

    def body(self, path="/a", **kw):
        return self.request(path, **kw)[1]

    def test_hits_and_key(self):
        self.launch()
        self.assertEqual(self.body("/a?q=1"), self.body("http://" + self.auth + "/a?q=1"))
        self.assertNotEqual(self.body("/a?q=2"), self.body("/a?q=1"))
        stats = self.finish()
        self.assertEqual((stats["hits"], stats["misses"], stats["hit_ratio"]), (2, 2, .5))

    def test_lru_and_memory(self):
        self.launch("cache_enabled=true\ncache_max_bytes=3200\ncache_max_object_bytes=1024\n")
        for key in "abacb":
            self.body("/obj" + key)
        self.assertEqual(self.origin.count, {"/obja": 1, "/objb": 2, "/objc": 1})
        stats = self.finish()
        self.assertEqual(stats["evictions"], 2)
        self.assertLessEqual(stats["bytes"], 3200)

    def test_expiration_and_age(self):
        self.launch()
        original = self.body("/expire")
        head, body = self.request("/expire")
        self.assertEqual(original, body)
        self.assertRegex(head, rb"\r\nAge: [45]\r\n")
        time.sleep(2.1)
        self.assertNotEqual(original, self.body("/expire"))
        self.assertEqual(self.finish()["expired"], 1)

    def test_oversized_stream(self):
        self.launch()
        self.assertEqual(len(self.body("/big")), 1048576)
        self.assertEqual(len(self.body("/big")), 1048576)
        self.assertEqual(self.origin.count["/big"], 2)
        self.assertEqual(self.finish()["bytes"], 0)

    def test_concurrent(self):
        self.launch()
        expected = self.body()
        with ThreadPoolExecutor(8) as pool:
            self.assertEqual(list(pool.map(self.body, ["/a"]*48)), [expected]*48)
        self.assertEqual(self.origin.count["/a"], 1)
        self.assertEqual(self.finish()["hits"], 48)

    def test_sensitive_and_unsupported(self):
        self.launch()
        public = self.body()
        for field in ["Cookie: demo=1", "Authorization: synthetic",
                      "Proxy-Authorization: synthetic", "Range: bytes=1-2",
                      "If-None-Match: demo", "Cache-Control: no-cache",
                      "Cache-Control: no-store", "X-Api-Key: synthetic"]:
            self.assertNotEqual(public, self.body(headers=field+"\r\n"))
        self.assertEqual(public, self.body())
        self.assertEqual(self.finish()["bypasses"], 8)

    def test_response_exclusions(self):
        self.launch()
        for path in ["/nostore", "/private", "/nocache", "/stale", "/broken",
                     "/implicit", "/cookie", "/vary", "/age", "/extra"]:
            self.assertNotEqual(self.body(path), self.body(path), path)
        self.assertEqual(self.finish()["bytes"], 0)

    def test_filter_before_lookup(self):
        self.launch()
        self.body()
        self.request(host="blocked.test", status=403)
        self.request(host=HOST + ":80", status=403)
        self.assertEqual(self.finish()["misses"], 1)

    def test_post_invalidation(self):
        self.launch()
        old = self.body()
        self.request(method="POST", status=204)
        self.assertNotEqual(old, self.body())

    def test_post_during_fill(self):
        self.launch()
        with ThreadPoolExecutor(1) as pool:
            future = pool.submit(self.body, "/race")
            self.assertTrue(self.origin.started.wait(3))
            self.request("/race", method="POST", status=204)
            self.origin.release.set()
            self.assertNotEqual(future.result(), self.body("/race"))

    def test_partial(self):
        self.launch()
        self.assertNotEqual(self.body("/partial"), self.body("/partial"))
        self.assertEqual(self.finish()["bytes"], 0)

    def test_disabled_default(self):
        self.launch("")
        self.assertNotEqual(self.body(), self.body())
        self.assertEqual(self.finish()["bypasses"], 2)

    def test_origin_date_and_extra_bytes(self):
        self.launch()
        for path in ["/old", "/surplus"]:
            self.assertNotEqual(self.body(path), self.body(path))
        self.assertEqual(self.finish()["bytes"], 0)

    def test_logging_rotation_and_hits(self):
        log = self.root/"access"
        log.write_bytes(b"x" * (1048576 - 10))
        self.launch()
        self.body()
        self.body()
        self.finish()
        self.assertEqual((self.root/"access.1").read_bytes().count(b"status=200"), 1)
        self.assertEqual(log.read_text().count("status=200"), 1)

    def test_bad_settings(self):
        for value in ["cache_enabled=yes", "cache_max_bytes=0", "cache_max_object_bytes=-1",
                      "cache_max_bytes=1024\ncache_max_object_bytes=1025"]:
            (self.root/"cfg").write_text(self.base + value)
            self.assertNotEqual(subprocess.run(self.args, cwd=self.root, capture_output=True,
                                               timeout=4).returncode, 0)


if __name__ == "__main__":
    if os.name == "nt":
        # Isolate the console-wide Ctrl+C event from the caller.
        if sys.argv[1:] != ["--isolated"]:
            info = subprocess.STARTUPINFO()
            info.dwFlags = subprocess.STARTF_USESHOWWINDOW
            run = subprocess.run([sys.executable, __file__, BINARY, "--isolated"],
                                 creationflags=subprocess.CREATE_NEW_CONSOLE,
                                 startupinfo=info, capture_output=True, text=True)
            print(run.stdout, run.stderr)
            sys.exit(run.returncode)
        sys.argv.pop()
        if ctypes.windll.kernel32.GetConsoleProcessList((ctypes.c_ulong * 2)(), 2) != 1:
            raise RuntimeError("Private console required")
        signal.signal(signal.SIGINT, signal.SIG_IGN)
    unittest.main(verbosity=2)

