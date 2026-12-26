# Network Proxy

A C++17 HTTP forward proxy for local systems programming experiments. It accepts one GET, HEAD or POST per TCP connection, checks destination names and IPv4 addresses, streams the response and writes a redacted access record. The implementation uses Winsock on Windows and POSIX sockets on Linux.

**Verified on Windows** with 34 automated tests passing. Linux, Windows-hosted CI and Docker verification are configured in [GitHub Actions](.github/workflows/ci.yml). Hosted results are pending.

[Architecture](docs/design.md) / [Local demo](docs/demo.md) / [Benchmark history](docs/benchmarks.md) / [Sample log](docs/sample.log) / [Original Python project](https://github.com/Heckerdevl/Network_Proxy)

## Request lifecycle

```mermaid
flowchart TD
    Client[Loopback client] --> Listener[Nonblocking listener]
    Listener -->|Space available| Queue[Bounded FIFO]
    Listener -->|Full| Busy[Best-effort 503 with Retry-After]
    Queue --> Pool[Worker pool]
    Pool --> Parse[Parse headers and validate framing]
    Parse --> Policy[Check host, port and all resolved IPv4 addresses]
    Policy -->|Denied| Deny[403 Forbidden]
    Policy -->|Allowed| Cache{Fresh eligible cache hit?}
    Cache -->|Yes| Reply[Send response and close]
    Cache -->|No| Origin[Connect to validated address]
    Origin --> Stream[Stream response]
    Stream --> Reply
    Stream -->|Complete eligible GET| LRU[Shared LRU cache]
    LRU -.-> Cache
    Reply --> Log[Redacted access log]
    Busy --> Log
    Deny --> Log
```

1. The listener admits up to 64 waiting clients by default. Eight workers take requests from the FIFO. An additional responder handles overload with a bounded 32-socket queue and a nonblocking fallback. Excess clients may receive a 503 with a one-second retry delay or a disconnect.
2. A worker validates the request line, Host and message framing, strips hop-by-hop headers and applies filtering. The worker deadline starts at pickup. Queue wait is separate.
3. The proxy checks every IPv4 result before cache lookup or connection. On a miss it connects to a checked address without repeating DNS resolution. Responses stream in 16 KiB chunks.
4. The proxy closes the connection, logs the outcome and releases resources. Graceful shutdown prints connection totals, peak queue occupancy and cache statistics.

## Build and test

Run commands from the project root. Tests launch disposable loopback origins and proxy processes. They require Python 3 and curl on PATH. The native test suites use the Python standard library.

### Windows x64

Use PowerShell with `curl.exe` and `tar.exe`. Run setup once. It verifies pinned archive hashes and extracts LLVM-MinGW, CMake and Ninja under `.work/tools`. The build script restores the previous process PATH. No administrator access or WSL is required.

```powershell
powershell.exe -NoProfile -ExecutionPolicy RemoteSigned -File .\scripts\setup.ps1
powershell.exe -NoProfile -ExecutionPolicy RemoteSigned -File .\scripts\build.ps1
powershell.exe -NoProfile -ExecutionPolicy RemoteSigned -File .\scripts\test.ps1
powershell.exe -NoProfile -ExecutionPolicy RemoteSigned -File .\scripts\run.ps1
```

The verified Release setup used LLVM-MinGW 20261215 with Clang 23.1.8, CMake 4.5.2, Ninja 1.13.2, Python 3.15.3 and curl 8.23.0. The executable is `build-windows/proxy.exe`.

### Linux

Use a C++17 compiler, CMake 3.20+ for the commands below, a build tool such as Make, Python 3 and curl.

```sh
cmake -S . -B build -DCMAKE_BUILD_TYPE=Release -DCMAKE_CXX_STANDARD=17 -DCMAKE_CXX_EXTENSIONS=OFF
cmake --build build --parallel 2
ctest --test-dir build --no-tests=error --timeout 120 --verbose
./build/proxy config/server.conf
```

CTest registers three suites when CMake finds Python. The Windows test script invokes the same suites directly.

| Suite | Cases | Coverage |
|---|---:|---|
| [Integration](tests/test.py) | 13 | HTTP methods, filtering, malformed messages, concurrency, streaming, disconnects |
| [Overload](tests/overload.py) | 6 | Queue capacity, 503 responses, logs, recovery, counters, shutdown |
| [Cache and logging](tests/cache_test.py) | 15 | Freshness, eviction, bypass, integrity, concurrency, invalidation, log rotation |

## Local curl demo

Stop any existing instance with Ctrl+C. Use three terminals. The demo restricts forwarding to one local origin. The normal destination policy rejects loopback origins.

```powershell
# Terminal 1
python -m http.server 9000 --bind 127.0.0.1 --directory docs

# Terminal 2
.\build-windows\proxy.exe config/server.conf --demo-port 9000

# Terminal 3
curl.exe -q -i --noproxy unused.invalid -x http://127.0.0.1:8888 http://127.0.0.1:9000/design.md
curl.exe -q -I --noproxy unused.invalid -x http://127.0.0.1:8888 http://127.0.0.1:9000/design.md
curl.exe -q -i --noproxy unused.invalid -x http://127.0.0.1:8888 http://blocked.test/
```

Expect 200 with a body, 200 headers only, then 403. The unrelated bypass name keeps curl from skipping the proxy for localhost. On Linux substitute `python3`, `./build/proxy` and `curl`. The static origin supports GET and HEAD. The integration suite supplies a POST echo origin.

## Docker

With a Linux Docker engine and Python 3 on the host, run these commands from the root.

```sh
docker build --tag cpp-http-proxy:local .
python3 tests/docker_smoke.py
```

The multi-stage build compiles the C++ sources with GCC 14. The Debian runtime runs as UID and GID 65532. The smoke test uses a temporary container with networking disabled and a helper sharing only its network namespace. No host ports are published. See [Docker verification](docs/demo.md#docker-verification) for the manual checks and prerequisites.

## Configuration

The default listener is `127.0.0.1:8888`. Pass a configuration path as the first argument. Relative paths resolve from the working directory. Restart after editing [server.conf](config/server.conf).

| Key | Default | Constraint |
| --- | --- | --- |
| listen | 127.0.0.1 | IPv4 loopback only |
| port | 8888 | 1–65535, use an unprivileged port |
| workers | 8 | 1–64 |
| queue | 64 | 1–1024 waiting clients |
| timeout | 10 | 1–120 seconds per active transaction |
| cache_enabled | false | true or false |
| cache_max_bytes | 16777216 | 1 to 536870912 charged bytes |
| cache_max_object_bytes | 524288 | 1 to 8388608 body bytes, at most cache_max_bytes |
| rules | config/blocked.txt | readable rule file |
| log | logs/access.log | private file, rotates at approximately 1 MiB with one backup |

## Cache, filtering and logs

Caching is off by default. Set `cache_enabled=true` to share an in-memory LRU cache across workers. An unordered map indexes the recency list. Lookup, insertion and individual eviction take average constant time for bounded keys. A mutex protects metadata. Workers pin immutable entries and release the mutex before socket I/O.

Only complete, eligible GET responses with status 200, Content-Length and explicit max-age or s-maxage qualify. The proxy tracks Age and invalidates affected entries after successful POSTs. Credentials, cookies, conditional requests, Range, Vary, Set-Cookie and private or non-cacheable responses prevent reuse or storage. Pending fills have a separate budget. The configured storage limit excludes allocator overhead and pinned objects. See the [supported cache subset](docs/design.md#shared-response-cache).

Use [blocked.txt](config/blocked.txt) for exact names, wildcard subdomains and IPv4 addresses. A denied DNS answer blocks the entire request. Access logs include client and destination metadata, method, status, action and byte count. Targets, queries, headers and payloads are omitted. The log rotates at about 1 MiB with one backup. Protect logs and configuration files.

## Measured cache performance

In a controlled Windows loopback benchmark, warm throughput reached **5.88x** the disabled result, average warm latency was **81.8% lower**, and the origin received **88.9% fewer requests** across cold and warm phases.

| Metric | Cache disabled | Cache enabled |
|---|---:|---:|
| Cold mean latency | 18.533 ms | 17.416 ms |
| Cold P95 | 30.659 ms | 30.932 ms |
| Warm mean latency | 19.456 ms | 3.540 ms |
| Warm P95 | 32.366 ms | 5.106 ms |
| Warm requests/s | 379.73 | 2,232.05 |
| Origin requests | 864 | 96 |
| Peak working set | 6.07 MiB | 6.27 MiB |

Windows 11, Core i5-12450H, Release build, eight workers, 64 queue slots and eight clients. Each mode used three fresh processes, 96 cold requests and 768 repeated requests. The local Python origin served 16 KiB bodies with a requested 5 ms delay. All 32 keys fit and remained fresh. The enabled hit ratio was 88.89% overall and 100% warm. All 1,728 attempts succeeded.

This workload favors reuse. Timing depends on system load, logging and scheduling. It gives no production capacity estimate. Run `python benchmarks/cache_benchmark.py` on Windows to repeat it. The [full benchmark record](docs/benchmarks.md) preserves the queue studies, initial logging regression, methodology and unresolved historical timeouts.

## Security and limitations

- Use on a trusted local machine. Plain HTTP offers no confidentiality. Other local processes can reach the listener. There is no client authentication.
- Normal forwarding permits IPv4 HTTP on port 80 and excludes restricted networks. Keep host egress controls in place. Never expose the listener or use host networking for the container.
- No CONNECT, TLS interception, persistent connections, protocol upgrades or interim 1xx responses. Request bodies require Content-Length and are limited to 8 MiB. Chunked responses depend on upstream close.
- Synchronous DNS can outlast the transaction deadline. The cache has no revalidation or request coalescing. Use it only with origins that label shared responses correctly.

Future work includes cancellable DNS, explicit chunk decoding, cache revalidation and longer load tests with independent client and origin processes.
