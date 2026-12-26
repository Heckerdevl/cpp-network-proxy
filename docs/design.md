# Design and data flow

```mermaid
flowchart LR
    C[Loopback client] --> A[Nonblocking listener]
    A --> Q[Bounded FIFO]
    Q --> W[Worker pool]
    W --> H[HTTP parser]
    H --> P[Rules and IPv4 policy]
    P -->|Denied| E[HTTP error]
    P -->|Validated address| K{Fresh cache hit?}
    K -->|Yes| C
    K -->|No or bypass| O[Origin socket]
    O -->|Streaming response| C
    E --> C
    W --> L[Serialized access log]
```

## Ownership and concurrency

The main thread polls the listener every 200 ms. Accepted sockets move into a bounded queue as unique pointers. A full queue diverts the new connection to the overload responder. Each worker owns at most one client and one origin socket. The queue mutex is released before network I/O. This limits thread creation and keeps the synchronous request lifecycle easy to follow. Slow peers occupy worker slots. No per-client fairness is promised. On SIGINT or SIGTERM the listener stops accepting, queued sockets are released and active workers finish under their deadlines before joining. The OS resolver can delay shutdown.

## Overload

Admission checks the waiting FIFO under its mutex. Active workers and the OS listen backlog are separate from this count. The same configured queue value is also passed to listen as its backlog hint. The kernel can refuse connections before the process accepts them.

A single extra responder thread handles only rejections. At most 32 rejected sockets wait and one is in service. They never enter the forwarding FIFO. The responder attempts a zero-length HTTP/1.1 503 Service Unavailable with Connection close and Retry-After of one second. The responder allows up to 25 ms for initial request bytes to reduce resets during client writes. It then uses a separate 25 ms send deadline including partial-write retries. It excludes responder queue wait and logging. The responder releases the socket before writing its individual log entry. An overload entry records the intended status and bytes accepted by send, without parsing the request.

If those 32 slots also fill, the listener tries the same fixed response using nonblocking sends, advancing on partial writes and stopping at the first error or would-block. There is no poll or disk write on this path. Both paths half-close and drain at most 16 immediately available 4 KiB reads. Peer disconnects and late uploads can still prevent delivery. Fallback events accumulate in a single counter drained by the responder into aggregate overload records with fallback_count, a dash for the peer and zero as a placeholder byte count. Count the events in each such record once by its multiplicity. Filesystem stalls can delay logs and shutdown.

## Shutdown statistics

The proxy prints one Stats line after the responder drains and all threads join. The queue mutex protects admission, peak and rejection counters. Workers use atomic terminal counts. Each connection carries at most one transaction.

- accepted counts nonblocking client sockets submitted to the pool.
- completed counts fully delivered cache responses and fully relayed origin responses, including origin error statuses.
- blocked counts policy denials with a successfully written local 403.
- overload counts every queue-full decision regardless of 503 delivery.
- failed covers everything else, including local request errors, upstream failures, interrupted responses, failed denial writes and queued sockets discarded on shutdown.
- peak_queue is the maximum number of waiting forwarding jobs.

At shutdown accepted equals completed plus blocked plus overload plus failed. These are server-side outcomes. A successful send does not prove that the peer received the bytes.

## One transaction

1. Accumulate CRLF headers up to 32 KiB, retaining any initial body bytes. Accept HTTP/1.0 or 1.1. Enforce one Host for 1.1 and match it against the absolute URI when present. Normalize default port 80, case and trailing dot.
2. Reject duplicate length, ambiguous framing, invalid authority and unsupported methods. Strip hop-by-hop fields, connection-nominated fields and proxy authentication. Regenerate Host, framing and Connection. The upstream request uses HTTP/1.1 origin form.
3. Match exact names and suffix rules before DNS. Resolve IPv4 once. Deny the whole request if any returned address matches the block file or built-in restricted ranges. Check the optional cache only after validation. On a miss connect directly to the checked address. IPv6 literals are rejected. Production allows TCP port 80 only. Explicit demo mode allows only the literal 127.0.0.1 and one specified high port, with the file rules still enforced.
4. Forward the declared request bytes, never trailing data. Relay the origin status and filtered headers. Stream a known-length body until complete, or forward close-delimited bytes until EOF. Preserve raw chunk framing for chunked responses and rely on upstream close. HEAD, 204 and 304 have no response payload. Backpressure is synchronous with 16 KiB transfer buffers.
5. Send FIN and drain a bounded amount of already queued input to reduce resets. Destructors release sockets on exceptions as well as success.

## Failures and privacy

400 covers malformed input, 403 policy, 408 client header deadline, 413 body limit, 417 Expect, 431 oversized headers, 501 unsupported operations, 502 origin or transfer failure and 504 deadline. After response headers are sent, a failure closes the stream and logs interrupted. The absolute deadline starts when the worker picks up the socket. It includes transfer time, so slow large transfers can time out. DNS runs synchronously and cannot be interrupted by the socket deadline.

The log mutex protects UTC time formatting, append and rotation. Workers reuse a single append stream, flush each record and close the stream before rotating. Use the built-in rotation mechanism. External file replacement while the proxy runs is unsupported. The log records the client endpoint, requested host and port, method, redacted target, HTTP version, action, status and wire bytes sent including headers. A dash marks unavailable metadata. IPs and hostnames are sensitive operational metadata. Keep logs private and use trusted dedicated log paths. The proxy does not record paths, queries, header values or payloads. It cannot protect secrets sent over plaintext HTTP. Never use it for sensitive browsing.

The IPv4 policy is conservative, not a substitute for network isolation. It denies private, loopback, carrier-grade NAT, link-local, benchmarking, documentation, multicast, reserved and selected platform addresses. A public IP can still route internally on custom networks. Only run on a trusted host with controlled DNS and egress.

## Shared response cache

Caching is opt-in per process. All workers share one cache. Rules and the IPv4 policy run on every request, including a cache hit. A miss connects using the same validated address list without a second resolution.

```mermaid
flowchart TD
    A[Parse and validate] --> B[Check name, port and every resolved IP]
    B -->|denied| C[403]
    B -->|allowed| D{Eligible GET?}
    D -->|no| E[Forward normally]
    D -->|yes| F{Fresh entry?}
    F -->|yes| G[Pin immutable response, update LRU]
    G --> H[Send updated Age and body]
    F -->|no| I[Forward and stream]
    I --> J{Eligible headers and space?}
    J -->|yes| K[Capture while streaming]
    K --> L{Complete, fresh, same generation?}
    L -->|yes| M[Publish and evict as needed]
    J -->|no| N[No insertion]
    L -->|no| N
    E -->|successful POST| O[Invalidate target and advance generation]
```

### Supported HTTP subset

- A key concatenates the lowercased host without its trailing dot, decimal port including the default 80, and the exact origin-form path and query. Absolute and origin forms converge. A missing path becomes `/`. The key stays in memory and never enters the log.
- Eligible GET request fields are Host, User-Agent, Accept, Accept-Language, Accept-Encoding and simple close or keep-alive connection fields. Everything else bypasses both read and fill, including Cookie, authorization fields, conditional headers, Range, Pragma, request Cache-Control and body framing. An only-if-cached request gets 504 without contacting an origin because this subset does not support that directive. HEAD and POST bypass the cache.
- Only status 200 with an explicit single Content-Length and valid positive Cache-Control freshness can enter. An unquoted decimal s-maxage takes precedence over max-age. Public, must-revalidate, proxy-revalidate and no-transform are accepted. Other directives, duplicate fields, invalid Age or Date, Set-Cookie, Vary, content encoding, content ranges, chunked and close-delimited bodies prevent storage. The response field allowlist is in `freshness` in src/http.cpp. Expires alone is insufficient. There is no heuristic freshness, revalidation, stale serving, compression or request coalescing.
- Age starts at the larger of apparent age from the origin Date (IMF-fixdate) and the origin Age plus upstream request delay. Missing Age and missing Date contribute zero to their respective components. A steady clock adds residence time. Hits regenerate a single Age field in whole seconds. At the lifetime boundary the entry is unusable. Expiration is lazy on lookup or eviction.
- A fill follows the streaming path and commits only after the declared bytes have been relayed. Truncation, parse errors, a failed client write or observed extra bytes prevent publication. Content-Length defines the end of the response. The proxy does not wait for delayed bytes after a complete response or validate application payload semantics.
- A POST returning 2xx or 3xx removes the matching key as soon as the origin status is known. Location or Content-Location causes a conservative full flush. Each successful POST advances a global generation so older outstanding fills cannot reintroduce stale data. Unrelated in-flight fills may also be discarded. Already pinned responses can finish. Writes made outside the proxy are invisible until expiry.

### Storage and synchronization

```mermaid
flowchart LR
    M[unordered_map keyed by URI] -->|iterator| L[list ordered MRU to LRU]
    M -->|shared ownership| V[Immutable headers and body]
    R[Worker sending a hit] -->|temporary reference| V
    F[Worker filling a miss] -->|RAII byte reservation| P[Pending budget]
    F -->|publish under mutex| M
```

One mutex protects the index, LRU list, generation, byte reservations and counters. Lookup moves a list node to the front with splice. The tail supplies the next victim. Lookup, insertion and each eviction take average O(1) index operations for bounded keys. Hashing depends on key length. Inserting an object that displaces k entries costs O(k) plus object construction. A full flush costs O(n). Socket I/O and resolution run outside the lock. Worker references keep evicted objects alive until sends finish.

The storage budget charges body length, stored header length, two key copies and a 256-byte metadata allowance per entry. A hard 4,096-entry ceiling also bounds metadata. Object size limits body bytes. Pending fills share a separate reservation budget equal to cache_max_bytes, released by RAII even on exceptions. A worker holds at most one candidate or pinned response. Evicted entries still pinned by workers, allocator overhead, buckets, normal request headers, thread stacks and socket buffers are outside the resident byte counter. The configured budget is not a process memory ceiling. Oversized or unreserved responses stream with the existing 16 KiB transfer buffer.

### Cache shutdown counters

The second summary line reports hits, misses, bypasses, evictions, expired, bytes and hit_ratio. Hits and misses count fresh and unsuccessful eligible lookups. A miss may return an uncacheable or oversized response. Bypasses count allowed transactions skipped before lookup, including disabled caching. Policy denials and queue rejections never reach the cache. Evictions count fresh victims removed for capacity. Expired counts stale removals. POST invalidations count as neither. Bytes is current charged resident storage, including unvisited stale entries. Hit ratio is hits divided by hits plus misses, reported as zero without lookups. These counters describe cache decisions independently of delivery success.
