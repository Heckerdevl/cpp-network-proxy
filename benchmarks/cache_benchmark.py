"""Paired native Windows loopback measurements. Run python benchmarks/cache_benchmark.py."""
import asyncio as aio
import ctypes as ct
import json
import math
from pathlib import Path
import signal
import statistics
import subprocess
import sys
import tempfile
from benchmark import CLOCK, HOST, ROOT, KERNEL, check, counters, start, stop

OUTPUT = ROOT / ".work/cache-benchmark"
DATA = [f"{key:04d}".encode().ljust(16384, b"x") for key in range(32)]


class Origin:
    count = 0

    async def handle(self, reader, writer):
        try:
            head = await reader.readuntil(b"\r\n\r\n")
            key = int(head.split()[1][1:])
            self.count += 1
            await aio.sleep(.005)
            writer.write(b"HTTP/1.1 200 OK\r\nCache-Control: public, max-age=300\r\n"
                         b"Content-Length: 16384\r\nConnection: close\r\n\r\n" + DATA[key])
            await writer.drain()
        finally:
            writer.close()


async def batch(port, target, repeats):
    async def client(index):
        timings = []
        for _ in range(repeats):
            for key in range(index, len(DATA), 8):
                started = CLOCK()
                async with aio.timeout(8):
                    reader, writer = await aio.open_connection(HOST, port)
                    try:
                        writer.write(f"GET /{key} HTTP/1.1\r\nHost: {HOST}:{target}\r\n"
                                     "Connection: close\r\n\r\n".encode())
                        await writer.drain()
                        head, body = (await reader.read()).split(b"\r\n\r\n", 1)
                        check(head.startswith(b"HTTP/1.1 200 ") and body == DATA[key], key)
                    finally:
                        writer.close()
                timings.append((CLOCK() - started) * 1000)
        return timings

    begin = CLOCK()
    groups = await aio.gather(*(client(i) for i in range(8)))
    return dict(seconds=CLOCK()-begin, ms=sum(groups, []))


async def trial(enabled):
    origin = Origin()
    server = await aio.start_server(origin.handle, HOST, 0, backlog=128)
    target = server.sockets[0].getsockname()[1]
    cache = {}
    async with server:
        with tempfile.TemporaryDirectory(dir=OUTPUT) as tmp:
            proc, port = start(Path(tmp), 8, 64, target, f"cache_enabled={str(enabled).lower()}\n")
            try:
                cold = await batch(port, target, 1)
                check(origin.count == 32, "Unexpected cold origin count")
                warm = await batch(port, target, 8)
                memory = counters(proc)
            finally:
                stats = await stop(proc, port, cache)
    check(stats["completed"] == 288 and stats["accepted"] == 288, stats)
    check(origin.count == (32 if enabled else 288), origin.count)
    check(cache["hits"] == 288 - origin.count, cache)
    check(cache["misses"] == (32 if enabled else 0), cache)
    return dict(enabled=enabled, cold=cold, warm=warm, origin=origin.count,
                memory=memory, stats=stats, cache=cache)


async def main():
    runs = []
    for mode in (False, True, True, False, False, True):
        runs.append(await trial(mode))
        (OUTPUT/"results.json").write_text(json.dumps(runs))
    for enabled in (False, True):
        group = [run for run in runs if run["enabled"] == enabled]
        print("enabled", enabled, "origin", sum(r["origin"] for r in group),
              "peak MiB", max(r["memory"]["peakMiB"] for r in group), group[0]["cache"])
        for phase in ("cold", "warm"):
            times = sorted(t for r in group for t in r[phase]["ms"])
            rate = len(times) / sum(r[phase]["seconds"] for r in group)
            print(phase, len(times), "mean", round(statistics.mean(times), 3),
                  "p95", round(times[math.ceil(len(times)*.95)-1], 3), "rps", round(rate, 2))


if __name__ == "__main__":
    OUTPUT.mkdir(parents=True, exist_ok=True)
    if sys.argv[1:] != ["--isolated"]:
        info = subprocess.STARTUPINFO()
        info.dwFlags = subprocess.STARTF_USESHOWWINDOW
        with (OUTPUT/"run.txt").open("w") as log:
            code = subprocess.call([sys.executable, "-u", __file__, "--isolated"],
                                   creationflags=subprocess.CREATE_NEW_CONSOLE,
                                   startupinfo=info, stdout=log, stderr=log)
        print((OUTPUT/"run.txt").read_text())
        sys.exit(code)
    check(KERNEL.GetConsoleProcessList((ct.c_ulong * 2)(), 2) == 1, "Need private console")
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    aio.run(main())
