"""Windows loopback benchmark. Run with python benchmarks/benchmark.py."""
import asyncio as aio
import ctypes as ct
import itertools
import json
import math
from pathlib import Path
import signal
import socket
import statistics
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
EXE = ROOT / "build-windows/proxy.exe"
HOST = "127.0.0.1"
CLOCK = time.perf_counter
IDS = itertools.count()
BODIES = {size: b"x" * (size - 16) for size in (1024, 524288)}
KERNEL = ct.windll.kernel32


def check(ok, message):
    if not ok:
        raise RuntimeError(message)


class Origin:
    def __init__(self):
        self.active = 0
        self.requests = 0
        self.arrived = aio.Queue()
        self.release = aio.Event()
        self.release.set()

    async def handle(self, reader, writer):
        self.active += 1
        try:
            head = await aio.wait_for(reader.readuntil(b"\r\n\r\n"), 5)
            self.requests += 1
            _, size, tag = head.split(b" ")[1].split(b"/")
            size = int(size)
            if not self.release.is_set():
                self.arrived.put_nowait(tag)
                await self.release.wait()
            writer.write(f"HTTP/1.1 200 OK\r\nContent-Length: {size}\r\n"
                         "Connection: close\r\n\r\n".encode() + tag)
            body = memoryview(BODIES[size])
            for pos in range(0, len(body), 65536):
                writer.write(body[pos:pos+65536])
                await writer.drain()
        except (OSError, aio.IncompleteReadError, TimeoutError):
            pass
        finally:
            writer.close()
            self.active -= 1


async def fetch(port, target, size, trace):
    reader, writer = await aio.open_connection(HOST, port)
    try:
        trace["phase"] = "write"
        trace["peer"] = writer.get_extra_info("sockname")[1]
        tag = f"{next(IDS):016x}".encode()
        writer.write(f"GET /{size}/".encode() + tag +
                     f" HTTP/1.1\r\nHost: {HOST}:{target}\r\nConnection: close\r\n\r\n".encode())
        await writer.drain()
        trace["phase"] = "headers"
        head = await reader.readuntil(b"\r\n\r\n")
        trace["phase"] = head.split()[1].decode()
        if head.startswith(b"HTTP/1.1 503 "):
            if (b"Connection: close\r\n" in head and b"Retry-After: 1\r\n" in head
                    and b"Content-Length: 0\r\n" in head and not await reader.read()):
                return "503"
            return "integrity"
        if not head.startswith(b"HTTP/1.1 200 "):
            return head.split(b" ")[1].decode()
        data = await reader.read()
        if (f"Content-Length: {size}\r\n".encode() not in head or
                data[:16] != tag or memoryview(data)[16:] != BODIES[size]):
            return "integrity"
        return "ok"
    finally:
        writer.close()


async def request(port, target, size):
    start = CLOCK()
    trace = {"phase": "connect"}
    try:
        result = await aio.wait_for(fetch(port, target, size, trace), 8)
    except TimeoutError:
        print("timeout", trace, flush=True)
        result = "timeout"
    except (OSError, aio.IncompleteReadError):
        result = "transport"
    return result, (CLOCK() - start) * 1000


async def batch(port, target, size, clients, count):
    async def client():
        return [await request(port, target, size) for _ in range(count // clients)]
    start = CLOCK()
    groups = await aio.gather(*(client() for _ in range(clients)))
    elapsed = CLOCK() - start
    return elapsed, sum(groups, [])


async def measure(port, target, workers, queue, clients, size):
    _, warm = await batch(port, target, size, clients, max(10, clients))
    trials = []
    for _ in range(3):
        seconds, samples = await batch(port, target, size, clients, 100 if size == 1024 else 50)
        trials.append(dict(seconds=seconds, samples=samples))
    samples = [s for trial in trials for s in trial["samples"]]
    times = sorted(t for status, t in samples if status == "ok")
    check(times, "No successful responses")
    rate = len(times) / sum(t["seconds"] for t in trials)
    outcomes = [s for s, _ in samples]
    counts = [outcomes.count(s) for s in ("503", "transport", "timeout")]
    row = [workers or "direct", queue or "-", clients, len(times), *counts,
           len(samples) - len(times) - sum(counts),
           round(rate, 1), round(statistics.mean(times), 2), round(statistics.median(times), 2),
           *(round(times[math.ceil(q*len(times))-1], 2) for q in (.95, .99)),
           round(rate * size / 2**20, 2)]
    print(size, *row, flush=True)
    return dict(size=size, row=row, warm=warm, trials=trials)


def start(folder, workers, queue, target, options=""):
    with socket.socket() as sock:
        sock.bind((HOST, 0))
        port = sock.getsockname()[1]
    (folder/"rules").write_text("")
    (folder/"cfg").write_text(f"listen={HOST}\nport={port}\nworkers={workers}\n"
                              f"queue={queue}\ntimeout=10\nrules=rules\nlog=access\n" + options)
    proc = subprocess.Popen([EXE, "cfg", "--demo-port", str(target)], cwd=folder,
                            stdout=subprocess.PIPE)
    if b"(local demo)" not in proc.stdout.readline():
        proc.kill()
        proc.wait()
        raise RuntimeError("Failed to start proxy")
    return proc, port


def counters(proc):
    class Memory(ct.Structure):
        _fields_ = [("cb", ct.c_ulong), ("faults", ct.c_ulong), ("peak", ct.c_size_t),
                    ("rest", ct.c_size_t * 7)]
    mem = Memory()
    handles = ct.c_ulong()
    handle = ct.c_void_p(int(proc._handle))
    check(KERNEL.K32GetProcessMemoryInfo(handle, ct.byref(mem), ct.sizeof(mem)), "Memory")
    check(KERNEL.GetProcessHandleCount(handle, ct.byref(handles)), "Handles")
    return dict(peakMiB=round(mem.peak / 2**20, 2), handles=handles.value)


async def stop(proc, port, cache_stats=None):
    try:
        check(KERNEL.GenerateConsoleCtrlEvent(0, 0), "Ctrl+C delivery")
        check(await aio.to_thread(proc.wait, 12) == 0, "Proxy exit")
        with socket.socket() as sock:
            sock.settimeout(4)
            check(await aio.to_thread(sock.connect_ex, (HOST, port)) == 10061, "Still listening")
        line = proc.stdout.readline().decode().strip()
        check(line.startswith("Stats "), line)
        if cache_stats is not None:
            cache_line = proc.stdout.readline().decode().strip()
            check(cache_line.startswith("Cache "), cache_line)
            cache_stats.update({k: float(v) for k, v in
                                (pair.split("=") for pair in cache_line.split()[1:])})
        print(line, flush=True)
        return {k: int(v) for k, v in (pair.split("=") for pair in line.split()[1:])}
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        proc.stdout.close()


async def overload(origin, port, target):
    origin.release.clear()
    def send():
        return aio.create_task(request(port, target, 1024))
    held = [send(), send()]
    try:
        for _ in held:
            await aio.wait_for(origin.arrived.get(), 3)
        queued = [send(), send()]
        await aio.sleep(.15)
        rejected = [await send() for _ in range(4)]
        check(all(s == "503"
                  for s, _ in rejected), str(rejected))
        check(not any(task.done() for task in held+queued), "Expected four pending")
    finally:
        origin.release.set()
    results = await aio.gather(*held, *queued)
    results.append(await send())
    check(all(s == "ok" for s, _ in results), str(results))
    return rejected


async def monitor(lags):
    while True:
        now = CLOCK()
        await aio.sleep(.01)
        lags.append(CLOCK() - now - .01)


async def main(output, focus):
    report = dict(runs=[], resources={}, overload=[], stats={})
    matrix = ((0, 0), (8, 32), (8, 64), (8, 128),
                           (2, 32), (4, 32), (16, 32), (-1, 2))
    if focus:
        matrix = ((0, 0), (16, 32), (16, 64), (16, 32))
    for index, (workers, queue) in enumerate(matrix):
        key = f"{workers}/{queue}"
        if focus:
            key += f"-{index}"
        origin = Origin()
        lags = []
        timer = aio.create_task(monitor(lags)) if focus else None
        server = await aio.start_server(origin.handle, HOST, 0, backlog=128)
        target = server.sockets[0].getsockname()[1]
        async with server, aio.timeout(360):
            with tempfile.TemporaryDirectory(dir=output) as tmp:
                port = target
                if workers:
                    proc, port = start(Path(tmp), max(workers, 2), queue, target)
                try:
                    if workers < 0:
                        for _ in range(3):
                            report["overload"].append(await overload(origin, port, target))
                        print(report["overload"], flush=True)
                    else:
                        for size in BODIES:
                            for clients in ((50,) if focus else (1, 5, 10, 25, 50)):
                                run = await measure(port, target, workers, queue, clients, size)
                                report["runs"].append(run)
                                if workers:
                                    await aio.sleep(.1)
                                    run["resources"] = counters(proc)
                        if workers:
                            report["resources"][key] = counters(proc)
                            print(key, counters(proc), flush=True)
                    check(origin.active == 0, "Origin still busy")
                finally:
                    if timer:
                        timer.cancel()
                        print(key, "origin", origin.requests, "max lag ms", round(max(lags)*1000, 2))
                    if workers:
                        stats = await stop(proc, port)
                        report["stats"][key] = stats
                        check(stats["peak_queue"] <= queue, stats)
                        check(stats["accepted"] == sum(stats[k] for k in
                              ("completed", "blocked", "overload", "failed")), stats)
        (output/"results.json").write_text(json.dumps(report))
    for size in BODIES:
        print(f"\n## {size // 1024} KiB responses\n")
        print("|Workers|Queue|Clients|OK|503|Transport|Timeout|Other|Req/s|Mean ms|Median ms|P95 ms|P99 ms|MiB/s|")
        print("|---|" + "---:|"*13)
        for run in report["runs"]:
            if run["size"] == size:
                print("|" + "|".join(map(str, run["row"])) + "|")


if __name__ == "__main__":
    focus = "--focus" in sys.argv
    if focus:
        sys.argv.remove("--focus")
    output = ROOT / (".work/timeout-study" if focus else ".work/benchmarks-queues")
    output.mkdir(parents=True, exist_ok=True)
    if sys.argv[1:] != ["--isolated"]:
        # Separate console confines the Ctrl+C broadcast to this benchmark.
        info = subprocess.STARTUPINFO()
        info.dwFlags = subprocess.STARTF_USESHOWWINDOW
        with (output/"run.txt").open("w") as log:
            args = [sys.executable, "-u", __file__, "--isolated"]
            code = subprocess.call(args + (["--focus"] if focus else []),
                                   creationflags=subprocess.CREATE_NEW_CONSOLE,
                                   startupinfo=info, stdout=log, stderr=log)
        print((output/"run.txt").read_text())
        sys.exit(code)
    check(KERNEL.GetConsoleProcessList((ct.c_ulong * 2)(), 2) == 1, "Need private console")
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    aio.run(main(output, focus))

