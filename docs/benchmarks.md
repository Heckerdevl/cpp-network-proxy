# Native Windows loopback benchmark

Run from the project root after rebuilding the Release executable.

```powershell
python benchmarks/benchmark.py
```

Use Python 3.11+ on Windows with local TCP access. The script launches a hidden console so a Ctrl+C event reaches only the benchmark and its own proxy. Wait for completion before starting another run. Each invocation replaces the local report in `.work/benchmarks-queues/run.txt` and checkpoints raw timings, status codes and memory counters to `.work/benchmarks-queues/results.json` after each completed configuration. Check for exit code zero before using the complete results.

## Optional cache and logging measurements

Run the following from the project root on Windows after building. The scripts use isolated consoles and controlled loopback origins. Each script replaces its own run.txt and results.json under `.work/cache-benchmark` or `.work/timeout-study`.

```powershell
python benchmarks/cache_benchmark.py
python benchmarks/benchmark.py --focus
```

These measurements use the same Windows machine, compiler and Release flags as the original benchmark below. Final executable SHA-256 `f56f4c1321ab6f82df9308f4995a3b0eedf0fc59be27bf7a9fc9d6fb57b39827`. Defaults are now eight workers, 64 waiting slots, a 10 s active transaction timeout and caching disabled.

### Cold and warm requests

Six fresh proxy processes ran in off/on, on/off, off/on order. Every process used 8 workers, queue 64, eight sequential clients in parallel, a new TCP connection per GET and an 8 s client deadline. Each client fetched four distinct keys once and then repeated them eight times. The cold phase therefore had 32 different targets and the warm phase 256 requests per process. Disabled runs used the same sequence. The local Python origin waited a requested 5 ms per response and served a tagged 16 KiB body with Content-Length and public max-age of 300 seconds. Each client validated status and every byte through EOF. All 1,728 attempts succeeded.

| Cache | Phase | Requests | Mean ms | P95 ms | Requests/s | Origin requests |
|---|---|---:|---:|---:|---:|---:|
| Disabled | Cold | 96 | 18.533 | 30.659 | 323.86 | 96 |
| Enabled | Cold | 96 | 17.416 | 30.932 | 345.13 | 96 |
| Disabled | Warm | 768 | 19.456 | 32.366 | 379.73 | 768 |
| Enabled | Warm | 768 | 3.540 | 5.106 | 2232.05 | 0 |

Throughput divides the pooled count by summed phase wall times. Latencies use pooled samples and nearest-rank P95. The peak Windows process working set across three trials was 6.07 MiB disabled and 6.27 MiB enabled. Each enabled process reported 536,044 charged bytes at shutdown. Working set and logical cache accounting measure different things.

Disabled runs bypassed all 864 requests. Enabled runs recorded 96 misses and 768 hits, a hit ratio of 88.89% overall and 100% warm. Origin requests fell from 864 to 96 (88.89%). There were no evictions or expirations. All keys fit and stayed fresh. The test deliberately repeats public responses and adds origin delay. It does not model general hit rates, external networks or production capacity. Small cold timing differences do not establish a cache benefit.

### Logging regression found during testing

Before changing the logger, the same three-pair workload measured 92.63 warm requests/s disabled and 28.35 enabled (mean 85.000 and 278.135 ms). A separate instrumented pair measured cumulative worker time over 288 transactions per mode. With caching enabled, 73.75 worker-seconds went to logging including mutex wait and 0.60 to service through half-close. Disabled measurements were 18.95 and 4.76 worker-seconds respectively. Overlapping worker times exceed elapsed time. Logging reopened the file twice per transaction inside the lock. The final build keeps one stream open, flushes each entry and closes before rotation. Both modes improved on rerun. Scheduling and filesystem conditions were uncontrolled.

### Historical 16-worker timeouts

The prior queue study recorded 16 small and four large timed requests at 8,000?8,011 ms, plus 12 warm-up timeouts. Its 90 server rejection decisions matched 58 observed 503s plus 32 timeouts including warm-ups. The old data lacks per-request correlation. The shared client and origin event loop, transport, responder scheduling and resource contention cannot be separated retrospectively.

The focus command repeats 50 clients with a direct baseline and queues 32, 64 and 32 on separate 16-worker processes. Each row has 300 timed 1 KiB and 150 timed 512 KiB requests across three batches per size. The client and worker deadlines stay at 8 and 10 seconds. The client now reports the last observed phase and local port when available on timeout. A scheduled 10 ms callback measures maximum event-loop delay beyond that interval. Origin counts and delay include 100 warm-ups per row. Outcome columns exclude warm-ups.

| Build | Route / queue | Verified 200 | 503 | Timeout | Transport | Origin count | Max loop delay ms |
|---|---|---:|---:|---:|---:|---:|---:|
| Previous | Direct | 450 | 0 | 0 | 0 | 550 | 11.45 |
| Previous | 32 first | 353 | 97 | 0 | 0 | 449 | 1378.78 |
| Previous | 64 | 450 | 0 | 0 | 0 | 550 | 33.24 |
| Previous | 32 repeat | 367 | 83 | 0 | 0 | 463 | 26.26 |
| Final, cache off | Direct | 450 | 0 | 0 | 0 | 550 | 11.73 |
| Final, cache off | 32 first | 432 | 18 | 0 | 0 | 528 | 20.96 |
| Final, cache off | 64 | 450 | 0 | 0 | 0 | 550 | 43.12 |
| Final, cache off | 32 repeat | 432 | 18 | 0 | 0 | 528 | 30.31 |

Each origin count matched the corresponding server completion count with warm-ups included. The previous build already completed the focused repeats without timeouts. The event-loop stall and measured logging contention are possible contributors under load. Neither explains the historical failures conclusively. These isolated runs also omit the long sequence of earlier configurations from the full matrix. The cause remains unresolved.

## Historical overload study

The full script reruns the original matrix and adds queue sizes 64 and 128 at eight workers. It runs direct first, then eight workers with queues 32, 64 and 128, followed by two, four and sixteen workers with queue 32. Each process uses timeout 10. The same origin, payloads, concurrency levels, warm-up counts, three trials, timing and integrity rules described below apply. The final saturation check expects explicit 503 responses. Original results remain below for comparison.

A 503 counts separately when the client reads the expected close, retry and zero-length headers and an empty body through EOF. Transport counts socket errors or incomplete header reads. Timeout counts client deadlines. Other covers unexpected HTTP statuses or invalid content. All four are excluded from successful throughput and latency. Memory is the Windows peak process working set sampled after the final batch. Server shutdown statistics include warm-ups and count rejection decisions independently of delivery.

### Before and after at 50 clients

Eight workers and a 10 s timeout. Each row combines 300 small and 150 large attempts for outcome counts only. Rates and P95 are separate for each payload and use successful transactions. Peak memory and queue occupancy span the whole process, including warm-ups.

| Build / queue | Forwarded | HTTP 503 | Transport | Timeouts | 1 KiB req/s | 1 KiB P95 ms | 512 KiB MiB/s | 512 KiB P95 ms | Peak MiB | Peak waiting |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Original / 32 | 319 | 0 | 131 | 0 | 73.0 | 458.60 | 27.81 | 622.55 | 5.55 | unmeasured |
| Revised / 32 | 351 | 99 | 0 | 0 | 37.1 | 652.96 | 20.41 | 583.13 | 5.57 | 32 |
| Revised / 64 | 450 | 0 | 0 | 0 | 73.4 | 727.80 | 38.73 | 605.48 | 5.57 | 50 |
| Revised / 128 | 450 | 0 | 0 | 0 | 82.4 | 625.14 | 38.87 | 630.75 | 5.55 | 50 |

**Recommendation for this 50-client burst workload** use 8 workers, queue 64 and timeout 10. It was the smallest tested queue that forwarded every attempt. At 50 clients it raised successful throughput over 32 slots for both payloads, with comparable measured working set. Its small-response P95 increased by 74.84 ms and large-response P95 by 22.35 ms. The smaller queue rejected 22% of the 450 attempts, so its successful latency excludes those clients. For workloads through 25 clients, 32 slots remained sufficient in these tests.

The 128-slot run had the best small-response rate at 50 clients. Both larger queues peaked at 50 waiting connections. The test never exercised the extra 64 slots, so the timing differences cannot establish a benefit from that extra capacity. The larger limit would allow more waiting sockets during sustained overload. This recommendation was adopted in the subsequent cache phase. A larger queue cannot increase worker capacity and the worker deadline excludes queue wait.

At the original 32-slot bound, missing responses became explicit retryable responses in the revised eight-worker run. Successful small-response throughput at 50 clients fell from 73.0 to 37.1 req/s and successful large-response throughput from 27.81 to 20.41 MiB/s. These are separate runs under uncontrolled system load. Additional rejection processing, logging and the timing of subsequent client requests can affect performance. The measurements do not isolate their individual costs.

### Validation and limitations

The revised Release executable had SHA-256 `9e4d059d24a871cda61da90f4f25083839b52dae37678b831f4eaef22233b1b1`. The machine and compiler were the same as in the original experiment. All 2,250 timed direct attempts passed. Of 13,500 timed proxy attempts, 13,055 forwarded intact, 425 returned explicit 503, 20 timed out and none had transport or integrity errors. The three forced saturation checks returned 12 of 12 expected 503s (0.93 to 17.84 ms), completed all 15 admitted requests including recovery probes and reached exactly two waiting jobs. All seven proxy processes exited cleanly and their counters balanced.

| Workers / queue | Accepted incl. warm-ups | Completed | Overload | Peak waiting | Peak MiB | Final handles |
|---|---:|---:|---:|---:|---:|---:|
| 8 / 32 | 2460 | 2340 | 120 | 32 | 5.57 | 90 |
| 8 / 64 | 2460 | 2460 | 0 | 50 | 5.57 | 89 |
| 8 / 128 | 2460 | 2460 | 0 | 50 | 5.55 | 88 |
| 2 / 32 | 2460 | 2275 | 185 | 32 | 5.28 | 72 |
| 4 / 32 | 2460 | 2305 | 155 | 32 | 5.36 | 78 |
| 16 / 32 | 2460 | 2370 | 90 | 32 | 5.80 | 115 |

All timed client timeouts occurred with 16 workers and 50 clients. That process counted 90 overloads including warm-ups. Clients observed 46 timed 503s and 12 warm-up 503s, plus 20 timed and 12 warm-up timeouts. No per-connection correlation was recorded, so individual timeout causes remain unresolved. Server counters track decisions and local sends, not client receipt. Large-response rates also dropped sharply during this last configuration. Direct 1 KiB throughput at 50 clients differed substantially between runs (129.4 originally versus 1520.3 now). Avoid causal or production-capacity estimates from these sequential localhost samples.

### 1 KiB responses

|Workers|Queue|Clients|OK|503|Transport|Timeout|Other|Req/s|Mean ms|Median ms|P95 ms|P99 ms|MiB/s|
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
|direct|-|1|300|0|0|0|0|1337.9|0.75|0.7|1.08|1.64|1.31|
|direct|-|5|300|0|0|0|0|1362.4|3.63|3.27|6.13|8.46|1.33|
|direct|-|10|300|0|0|0|0|1549.2|6.31|6.45|7.5|7.98|1.51|
|direct|-|25|300|0|0|0|0|1519.9|15.2|16.17|18.47|20.86|1.48|
|direct|-|50|300|0|0|0|0|1520.3|27.27|27.14|38.65|41.31|1.48|
|8|32|1|300|0|0|0|0|84.5|11.83|11.82|26.67|32.0|0.08|
|8|32|5|300|0|0|0|0|77.5|62.93|62.43|82.3|86.82|0.08|
|8|32|10|300|0|0|0|0|70.7|135.46|131.83|186.44|214.13|0.07|
|8|32|25|300|0|0|0|0|75.0|291.79|319.2|399.4|419.46|0.07|
|8|32|50|231|69|0|0|0|37.1|416.99|511.45|652.96|686.43|0.04|
|8|64|1|300|0|0|0|0|76.5|13.07|13.17|28.33|32.64|0.07|
|8|64|5|300|0|0|0|0|75.2|64.81|62.84|94.4|115.47|0.07|
|8|64|10|300|0|0|0|0|79.6|119.66|124.31|141.02|147.35|0.08|
|8|64|25|300|0|0|0|0|79.0|277.78|309.52|335.96|345.01|0.08|
|8|64|50|300|0|0|0|0|73.4|509.42|623.84|727.8|744.57|0.07|
|8|128|1|300|0|0|0|0|79.6|12.55|13.43|28.97|32.97|0.08|
|8|128|5|300|0|0|0|0|83.1|58.47|59.18|77.12|84.89|0.08|
|8|128|10|300|0|0|0|0|75.9|123.93|124.74|157.91|174.35|0.07|
|8|128|25|300|0|0|0|0|79.9|274.42|302.17|336.93|349.13|0.08|
|8|128|50|300|0|0|0|0|82.4|455.57|587.25|625.14|636.77|0.08|
|2|32|1|300|0|0|0|0|74.5|13.42|13.83|29.87|34.4|0.07|
|2|32|5|300|0|0|0|0|76.1|64.1|62.48|89.57|115.64|0.07|
|2|32|10|300|0|0|0|0|79.4|120.2|122.19|152.68|201.24|0.08|
|2|32|25|300|0|0|0|0|80.4|274.6|300.99|355.72|369.05|0.08|
|2|32|50|197|103|0|0|0|50.6|503.69|590.04|836.77|866.29|0.05|
|4|32|1|300|0|0|0|0|78.7|12.71|12.7|27.55|34.75|0.08|
|4|32|5|300|0|0|0|0|85.0|57.33|58.0|75.73|83.16|0.08|
|4|32|10|300|0|0|0|0|82.7|115.04|118.86|141.79|156.74|0.08|
|4|32|25|300|0|0|0|0|80.9|272.45|301.76|334.11|343.46|0.08|
|4|32|50|217|83|0|0|0|51.6|362.79|448.45|503.13|514.36|0.05|
|16|32|1|300|0|0|0|0|83.0|12.05|12.46|27.01|37.67|0.08|
|16|32|5|300|0|0|0|0|87.2|54.88|55.51|76.91|83.34|0.09|
|16|32|10|300|0|0|0|0|87.8|108.45|110.15|137.2|145.28|0.09|
|16|32|25|300|0|0|0|0|90.0|241.78|270.47|288.49|300.71|0.09|
|16|32|50|240|44|0|16|0|12.1|1073.74|466.33|4172.69|4335.82|0.01|

### 512 KiB responses

|Workers|Queue|Clients|OK|503|Transport|Timeout|Other|Req/s|Mean ms|Median ms|P95 ms|P99 ms|MiB/s|
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
|direct|-|1|150|0|0|0|0|288.1|3.46|3.33|5.22|6.07|144.04|
|direct|-|5|150|0|0|0|0|255.7|19.21|17.04|30.86|35.18|127.87|
|direct|-|10|150|0|0|0|0|227.8|41.61|39.85|56.51|57.87|113.91|
|direct|-|25|150|0|0|0|0|211.2|98.07|102.44|138.63|166.18|105.62|
|direct|-|50|150|0|0|0|0|320.9|91.38|92.03|143.6|149.39|160.45|
|8|32|1|150|0|0|0|0|56.2|17.8|12.31|26.41|321.24|28.09|
|8|32|5|150|0|0|0|0|66.3|53.01|48.16|81.85|353.28|33.16|
|8|32|10|150|0|0|0|0|60.6|112.23|114.95|156.99|438.57|30.29|
|8|32|25|150|0|0|0|0|63.4|241.87|277.38|375.57|665.73|31.68|
|8|32|50|120|30|0|0|0|40.8|292.68|273.7|583.13|692.55|20.41|
|8|64|1|150|0|0|0|0|54.2|18.43|12.97|29.3|318.94|27.12|
|8|64|5|150|0|0|0|0|78.3|58.02|56.96|84.64|330.65|39.17|
|8|64|10|150|0|0|0|0|63.1|113.07|123.13|148.04|448.57|31.57|
|8|64|25|150|0|0|0|0|71.9|218.08|254.03|340.26|627.29|35.95|
|8|64|50|150|0|0|0|0|77.5|320.5|329.37|605.48|650.48|38.73|
|8|128|1|150|0|0|0|0|54.7|18.29|11.55|31.83|343.69|27.33|
|8|128|5|150|0|0|0|0|72.6|55.29|47.9|81.68|374.49|36.28|
|8|128|10|150|0|0|0|0|81.3|109.19|118.36|140.24|150.39|40.66|
|8|128|25|150|0|0|0|0|70.6|205.93|232.88|310.76|595.88|35.3|
|8|128|50|150|0|0|0|0|77.7|325.66|332.02|630.75|705.16|38.87|
|2|32|1|150|0|0|0|0|56.4|17.74|12.35|31.65|325.5|28.18|
|2|32|5|150|0|0|0|0|51.3|81.83|66.27|346.84|384.46|25.64|
|2|32|10|150|0|0|0|0|69.9|116.74|124.5|149.38|160.45|34.96|
|2|32|25|150|0|0|0|0|76.6|248.52|295.25|337.63|354.9|38.31|
|2|32|50|100|50|0|0|0|39.0|455.63|460.93|857.04|970.45|19.49|
|4|32|1|150|0|0|0|0|45.5|21.98|13.77|31.38|327.37|22.74|
|4|32|5|150|0|0|0|0|70.9|60.62|51.33|90.73|391.77|35.44|
|4|32|10|150|0|0|0|0|77.5|108.36|109.53|166.04|422.49|38.75|
|4|32|25|150|0|0|0|0|66.2|238.84|285.89|331.87|614.31|33.12|
|4|32|50|106|44|0|0|0|55.7|289.85|296.0|551.77|594.27|27.86|
|16|32|1|150|0|0|0|0|8.4|118.41|111.48|210.95|301.34|4.22|
|16|32|5|150|0|0|0|0|8.6|560.16|558.63|705.63|750.96|4.29|
|16|32|10|150|0|0|0|0|9.0|1002.75|1098.16|1157.91|1172.59|4.52|
|16|32|25|150|0|0|0|0|7.3|2581.32|2950.88|4018.85|4170.43|3.65|
|16|32|50|144|2|0|4|0|6.4|1656.45|1303.69|4288.53|4676.04|3.2|

## Original benchmark

### Environment and method

- Intel Core i5-12450H, 12 logical processors, 7.68 GiB OS-visible physical memory, Windows 11 x64 build 26300, CPython 3.15.3.
- Existing `build-windows/proxy.exe`, LLVM-MinGW Clang 23.1.8, C++17, CMake Release with `-O3 -DNDEBUG` and static compiler runtimes. Binary SHA-256 `280326af92402d372ac1d561ed69a16dcd43cc5a59b5249ea61fb522304c405f`.
- One Python asyncio loop drives clients and a controlled HTTP origin on 127.0.0.1. Direct runs come first, followed by a fresh proxy per worker count in ascending order. The proxy uses demo mode pinned to that origin, a 32-entry queue, a 10 s deadline and normal access logging in a temporary directory. No external targets.
- Each client issues sequential HTTP/1.1 GETs with a new TCP connection per request, origin-form path, explicit Host and connection close. Each configuration starts with max(10, clients) warm-ups excluded from the tables. Three timed batches follow, each with 100 requests for 1 KiB or 50 for 512 KiB, split evenly among clients. The client timeout is 8 s.
- Successful responses must have status 200, the expected Content-Length, a matching 16-byte hexadecimal request ID and exactly the expected remaining bytes through EOF. The origin writes the larger body in up to 64 KiB chunks. MiB/s counts verified body bytes divided by total timed batch duration, including connection setup and validation. This measures end-to-end delivery, without isolating time to first byte.
- Req/s uses successful completions over the sum of three wall times including failed attempts. Latency covers connection setup through validation for successful requests only. Mean and median pool individual timings. P95 and P99 use nearest rank. Failed requests appear separately, so a fast rejection cannot improve the reported latency distribution by counting as a fast success.

### Results and recommendation

For this workload, start with **8 workers and queue 32** for up to 25 simultaneous clients. At 25 clients, 8 workers delivered 74.0 small requests/s with 374.75 ms P95 versus 67.2/s and 521.66 ms for the default 4. Large transfers reached 27.58 versus 15.99 MiB/s. At 25 clients, 16 workers improved large-response P95 to 471.80 ms from 606.81 ms with 8, but delivered slightly lower throughput. These were the original measurements before overload handling.

| Route | Timed OK | Failed | Peak working set MiB | Handle range after batches | Final handles |
|---|---:|---:|---:|---:|---:|
| Direct | 2250 | 0 | n/a | n/a | n/a |
| 2 workers | 2099 | 151 | 5.26 | 69-69 | 69 |
| 4 workers | 2110 | 140 | 5.34 | 75-76 | 75 |
| 8 workers | 2119 | 131 | 5.55 | 87-91 | 87 |
| 16 workers | 2137 | 113 | 5.88 | 111-123 | 111 |

#### Correctness and limits

- All 7,200 timed proxy requests through 25 clients succeeded. Across all levels, 8,465 of 9,000 timed proxy requests succeeded. No checked response had a wrong ID, length or body. The 535 failures occurred at 50 clients, with 534 incomplete header reads and one connection reset. Separately, 100 of 840 proxy warm-ups failed. All 210 direct warm-ups succeeded.
- In three separate saturation checks with two workers and queue size two, the origin held two requests open while two more waited. All 12 additional attempts closed before a complete HTTP header arrived (0.44-2.36 ms). All 12 held or waiting requests completed on release and all three follow-up requests succeeded. In `src/main.cpp`, `Pool::submit` returns when full, dropping the socket without an HTTP 503 or worker access log. This confirms a client-visible overload limitation. Individual failures in the main matrix were not instrumented inside the proxy.
- The Windows peak working set covers the proxy process lifetime through its final measurement, including warm-ups. Handle counts sampled 100 ms after each configuration showed no sustained growth. All five proxy processes exited with code zero after Ctrl+C, their ports refused connections, origin handlers drained and temporary directories were removed. This short run cannot rule out slow leaks.
- Each request incurs a TCP connection, plus an upstream connection on the proxy path. Workers also serialize access-log writes. The queue limit was observable under pressure. The relative costs of logging, socket handling and scheduling were not profiled.
- The client and origin share a single event loop and CPU time with the proxy. Run order was fixed and system load uncontrolled. For example, direct 1 KiB throughput at 10 clients varied from about 84 to 139 requests/s across batches. Some large transfers measured faster through the proxy than directly. These runs cannot establish a proxy speedup. Short batches, especially one request per client at 50 clients for the larger payload, make tail estimates noisy. Use these figures for local comparison only.

### 1 KiB responses

|Workers|Clients|OK|Failed|Req/s|Mean ms|Median ms|P95 ms|P99 ms|MiB/s|
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
|direct|1|300|0|215.5|4.63|4.48|6.57|8.78|0.21|
|direct|5|300|0|211.6|23.32|22.86|31.42|52.67|0.21|
|direct|10|300|0|104.8|93.28|91.13|146.66|273.82|0.1|
|direct|25|300|0|135.5|170.04|159.93|312.9|325.09|0.13|
|direct|50|300|0|129.4|309.64|294.71|498.93|518.72|0.13|
|2|1|300|0|25.6|39.06|27.63|100.75|191.75|0.02|
|2|5|300|0|33.5|145.67|148.2|231.13|262.21|0.03|
|2|10|300|0|42.3|225.22|221.61|349.79|423.97|0.04|
|2|25|300|0|35.5|640.37|569.14|1580.4|1663.09|0.03|
|2|50|197|103|34.6|713.14|773.49|1091.71|1175.94|0.03|
|4|1|300|0|38.9|25.67|23.42|51.47|76.24|0.04|
|4|5|300|0|45.0|108.72|104.83|184.13|283.26|0.04|
|4|10|300|0|62.0|153.97|150.38|219.5|244.82|0.06|
|4|25|300|0|67.2|323.23|328.51|521.66|551.42|0.07|
|4|50|202|98|54.0|460.94|488.48|648.75|689.41|0.05|
|8|1|300|0|56.0|17.84|16.69|36.88|50.02|0.05|
|8|5|300|0|38.1|127.41|109.32|269.5|605.41|0.04|
|8|10|300|0|69.1|138.56|132.07|205.77|223.6|0.07|
|8|25|300|0|74.0|294.53|329.29|374.75|385.15|0.07|
|8|50|204|96|73.0|344.93|399.59|458.6|473.96|0.07|
|16|1|300|0|49.8|20.07|18.41|47.83|55.54|0.05|
|16|5|300|0|38.8|125.96|133.09|166.46|196.99|0.04|
|16|10|300|0|51.5|185.12|186.47|263.69|285.15|0.05|
|16|25|300|0|62.1|350.58|383.97|469.62|499.42|0.06|
|16|50|203|97|67.8|373.24|436.88|509.31|527.47|0.07|

### 512 KiB responses

|Workers|Clients|OK|Failed|Req/s|Mean ms|Median ms|P95 ms|P99 ms|MiB/s|
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
|direct|1|150|0|36.6|27.27|23.78|43.56|143.15|18.32|
|direct|5|150|0|46.8|105.01|101.42|157.18|182.0|23.4|
|direct|10|150|0|35.5|265.75|228.71|584.61|647.92|17.75|
|direct|25|150|0|41.7|511.29|476.68|900.17|913.0|20.85|
|direct|50|150|0|63.2|463.96|462.03|731.26|754.99|31.6|
|2|1|150|0|17.1|58.48|44.9|149.28|357.32|8.55|
|2|5|150|0|23.0|205.88|203.52|297.43|498.55|11.51|
|2|10|150|0|23.8|387.78|424.59|501.21|706.8|11.88|
|2|25|150|0|20.2|926.38|1093.07|1296.68|1503.67|10.1|
|2|50|102|48|18.4|930.4|881.75|1798.75|2025.14|9.19|
|4|1|150|0|35.4|28.25|14.67|41.05|326.02|17.69|
|4|5|150|0|73.2|62.01|59.93|89.77|316.75|36.6|
|4|10|150|0|39.7|224.18|233.5|322.08|348.99|19.83|
|4|25|150|0|32.0|549.73|550.44|933.72|1065.64|15.99|
|4|50|108|42|25.6|721.43|720.15|1247.44|1318.23|12.8|
|8|1|150|0|48.8|20.45|13.99|33.58|320.49|24.41|
|8|5|150|0|72.8|56.19|53.03|81.53|376.98|36.42|
|8|10|150|0|79.9|108.2|108.49|148.12|428.61|39.95|
|8|25|150|0|55.2|351.04|370.73|606.81|626.14|27.58|
|8|50|115|35|55.6|381.38|376.07|622.55|635.68|27.81|
|16|1|150|0|27.2|36.8|26.08|77.17|332.93|13.58|
|16|5|150|0|58.1|81.47|79.11|105.43|124.65|29.04|
|16|10|150|0|54.1|168.49|168.88|236.79|257.75|27.06|
|16|25|150|0|52.2|356.64|411.2|471.8|501.55|26.09|
|16|50|134|16|55.5|501.35|499.86|775.56|811.95|27.74|
