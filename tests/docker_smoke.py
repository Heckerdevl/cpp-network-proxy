"""Verify the local runtime image without publishing a port or mounting the workspace."""
import subprocess
import sys
import time
from pathlib import Path

IMAGE = "cpp-http-proxy:local"
LIMITS = ["--cap-drop=ALL", "--security-opt=no-new-privileges", "--pids-limit=64",
          "--memory=128m"]


def docker(*args, stdin=None, timeout=60):
    return subprocess.run(["docker", *args], input=stdin, text=True, check=True,
                          stdout=subprocess.PIPE, timeout=timeout).stdout.strip()


def verify(condition, message):
    if not condition:
        raise RuntimeError(message)


def exercise():
    """Run inside a helper sharing only the proxy's isolated network namespace."""
    import http.client
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    class Origin(BaseHTTPRequestHandler):
        count = 0

        def do_GET(self):
            Origin.count += 1
            self.send_response(200)
            self.send_header("Cache-Control", "public, max-age=120")
            self.send_header("Content-Length", "5")
            self.end_headers()
            self.wfile.write(b"local")

    def get(authority):
        conn = http.client.HTTPConnection("127.0.0.1", 8888, timeout=5)
        try:
            conn.request("GET", f"http://{authority}/smoke?redaction-marker",
                         headers={"Host": authority})
            res = conn.getresponse()
            return res.status, res.read(), res.getheader("Age")
        finally:
            conn.close()

    with HTTPServer(("127.0.0.1", 9000), Origin) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            verify(get("127.0.0.1:9000")[:2] == (200, b"local"), "forwarding")
            status, body, age = get("127.0.0.1:9000")
            verify((status, body) == (200, b"local") and age is not None, "cache hit")
            verify(get("blocked.test")[0] == 403, "blocked host")
            verify(get("127.0.0.1:9001")[0] == 403, "wrong demo port")
            verify(Origin.count == 1, "unexpected origin traffic")
        finally:
            server.shutdown()
            thread.join()


def smoke():
    cfg = Path(__file__).with_name("docker.conf").resolve()
    user = docker("image", "inspect", "-f", "{{.Config.User}}", IMAGE)
    verify(user == "65532:65532", "unexpected runtime user")
    cid = docker("run", "-d", "--network=none", *LIMITS,
                 "--mount", f"type=bind,src={cfg},dst=/app/smoke.conf,readonly",
                 IMAGE, "smoke.conf", "--demo-port", "9000")
    try:
        for _ in range(40):
            if "Listening on 127.0.0.1:8888 (local demo)" in docker("logs", cid):
                break
            time.sleep(.25)
        else:
            raise RuntimeError("Listener failed to start")
        helper = Path(__file__).read_text(encoding="utf-8")
        docker("run", "--rm", "-i", "--network=container:" + cid, *LIMITS,
               "--user=65532:65532", "python:3.13-slim-bookworm", "python", "-",
               "--exercise", stdin=helper, timeout=180)
        access = docker("exec", cid, "cat", "/app/logs/access.log")
        verify(access.count("action=allowed status=200") == 2 and
               access.count("action=blocked status=403") == 2 and
               "redaction-marker" not in access, "access logging or redaction")
        docker("stop", "--time=20", cid)
        verify(docker("inspect", "-f", "{{.State.ExitCode}}", cid) == "0", "shutdown")
        logs = docker("logs", cid)
        verify("Stats accepted=4 completed=2 blocked=2 overload=0 failed=0" in logs, logs)
        verify("Cache hits=1 misses=1 bypasses=0" in logs, logs)
        print(logs)
    finally:
        docker("rm", "-f", cid)


if __name__ == "__main__":
    if sys.argv[1:] == ["--exercise"]:
        exercise()
    else:
        smoke()
