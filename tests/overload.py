"""Offline overload checks. Pass the proxy executable as the first argument."""
import ctypes
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HOST = "127.0.0.1"
BINARY = Path(sys.argv.pop(1)).resolve()


class Origin(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        if self.path == "/hold":
            self.server.arrived.set()
            if not self.server.release.wait(8):
                return
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"ok")


def interrupt(proc):
    if os.name == "nt":
        if not ctypes.windll.kernel32.GenerateConsoleCtrlEvent(0, 0):
            raise ctypes.WinError()
    else:
        proc.send_signal(signal.SIGINT)


def exercise(shutdown=False):
    with ExitStack() as stack:
        tmp = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        server = stack.enter_context(ThreadingHTTPServer((HOST, 0), Origin))
        server.arrived = threading.Event()
        server.release = threading.Event()
        threading.Thread(target=server.serve_forever, daemon=True).start()
        stack.callback(server.shutdown)
        with socket.socket() as sock:
            sock.bind((HOST, 0))
            port = sock.getsockname()[1]
        (tmp/"rules").write_text("blocked.test\n")
        (tmp/"cfg").write_text(f"port={port}\nworkers=1\nqueue=2\ntimeout=10\n"
                               "rules=rules\nlog=access\n")
        proc = subprocess.Popen([BINARY, "cfg", "--demo-port", str(server.server_port)],
                                cwd=tmp, stdout=subprocess.PIPE, text=True)

        def send(path, raw=None):
            client = stack.enter_context(socket.create_connection((HOST, port), 4))
            if path == "private-marker":
                time.sleep(.005)  # Exercise clients still preparing their first write.
            client.sendall(raw or f"GET /{path} HTTP/1.1\r\nHost: {HOST}:{server.server_port}"
                           "\r\nX-Test: private-marker\r\n\r\n".encode())
            return client

        def read(client):
            with client.makefile("rb") as stream:
                return stream.read()

        try:
            if "Listening" not in proc.stdout.readline():
                raise RuntimeError("Proxy startup failed")
            held = send("hold")
            if not server.arrived.wait(4):
                raise RuntimeError("Origin never received held request")
            queued = [send("queued") for _ in range(2)]
            rejected = [read(send("private-marker")) for _ in range(4)]
            if shutdown:
                interrupt(proc)
                for client in queued:
                    try:
                        if read(client):
                            raise AssertionError("Queued request ran during shutdown")
                    except (ConnectionAbortedError, ConnectionResetError):
                        pass
            server.release.set()
            replies = [read(held)]
            if not shutdown:
                replies.extend(read(client) for client in queued)
                replies.append(read(send("recovered")))
                replies.append(read(send("", b"GET / HTTP/1.1\r\nHost: blocked.test\r\n\r\n")))
                replies.append(read(send("", b"Bad\r\n\r\n")))
                interrupt(proc)
            if proc.wait(12) != 0:
                raise RuntimeError("Unclean shutdown")
            summary = proc.stdout.readline().split()
            if not summary or summary[0] != "Stats":
                raise AssertionError(summary)
            stats = dict(item.split("=") for item in summary[1:])
            return rejected, replies, (tmp/"access").read_text(), stats
        finally:
            server.release.set()
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            proc.stdout.close()


class Overload(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rejected, cls.replies, cls.log, cls.stats = exercise()

    def test_503(self):
        for reply in self.rejected:
            self.assertEqual(reply, b"HTTP/1.1 503 Service Unavailable\r\n"
                             b"Connection: close\r\nRetry-After: 1\r\nContent-Length: 0\r\n\r\n")

    def test_logging(self):
        self.assertEqual(self.log.count("action=overload status=503 bytes="), 4)
        self.assertNotIn("private-marker", self.log)

    def test_capacity(self):
        self.assertEqual(self.stats["peak_queue"], "2")
        self.assertEqual(self.stats["overload"], "4")
        for reply in self.replies[:3]:
            self.assertTrue(reply.endswith(b"\r\n\r\nok"))

    def test_recovery(self):
        self.assertTrue(self.replies[3].endswith(b"\r\n\r\nok"))
        self.assertIn(b"403 Forbidden", self.replies[4])
        self.assertIn(b"400 Bad Request", self.replies[5])

    def test_stats(self):
        self.assertEqual(self.stats, dict(accepted="10", completed="4", blocked="1",
                                         overload="4", failed="1", peak_queue="2"))

    def test_shutdown_under_load(self):
        _, replies, _, stats = exercise(shutdown=True)
        self.assertTrue(replies[0].endswith(b"\r\n\r\nok"))
        self.assertEqual(stats, dict(accepted="7", completed="1", blocked="0",
                                     overload="4", failed="2", peak_queue="2"))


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

