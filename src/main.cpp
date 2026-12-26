#include "cache.hpp"
#include <atomic>
#include <condition_variable>
#include <cstdint>
#include <csignal>
#include <cstdio>
#include <ctime>
#include <deque>
#include <iomanip>
#include <iostream>
#include <mutex>
#include <thread>
static volatile std::sig_atomic_t stopping = 0;
static void stop(int) { stopping = 1; }
class Pool {
  struct Job {
    Ptr client;
    string peer;
  };
  Config cfg;
  Cache cache;
  std::deque<Job> jobs;
  std::deque<Job> rejections;
  std::condition_variable rejectWake;
  // Protected by mutex. Workers update terminal outcomes independently.
  std::uint64_t accepted = 0, rejected = 0, fallback = 0;
  size_t peak = 0;
  std::atomic<std::uint64_t> completed{0}, blocked{0}, failed{0};
  std::mutex mutex, logMutex;
  std::ofstream accessLog;
  std::condition_variable wake;
  std::vector<std::thread> threads;
  bool done = false;
  void log(const Record &r, std::uint64_t count = 0) {
    std::lock_guard<std::mutex> lock(logMutex);
    auto now = std::time(nullptr);
    // Avoid reopening the file twice per transaction under the log mutex.
    auto &file = accessLog;
    if (!file.is_open())
      file.open(cfg.log, std::ios::app | std::ios::ate);
    if (file && file.tellp() >= 1048576) {
      file.close();
      string old = cfg.log + ".1";
      std::remove(old.c_str());
      if (std::rename(cfg.log.c_str(), old.c_str())) {
        std::cerr << "Log rotation failed\n";
        return;
      }
      file.open(cfg.log, std::ios::app | std::ios::ate);
    }
    file << std::put_time(std::gmtime(&now), "%FT%TZ") << " client=" << r.client
         << " host=" << r.host << " request=\"" << r.method << " [redacted] "
         << r.version << "\" action=" << r.action << " status=" << r.status
         << " bytes=" << r.bytes;
    if (count)
      file << " fallback_count=" << count;
    file << std::endl;
    if (!file) {
      std::cerr << "Log write failed\n";
      if (file.is_open())
        file.close();
      file.clear();
    }
  }
  static void finish(Handle fd) {
    // Send FIN before closing, even if the client pipelined extra bytes.
    // Drain only what is already available, with a firm per-client cap.
#ifdef _WIN32
    shutdown(fd, SD_SEND);
#else
    shutdown(fd, SHUT_WR);
#endif
    char discard[4096];
    for (int i = 0; i < 16; i++) {
      if (recv(fd, discard, sizeof discard, 0) <= 0)
        break;
    }
  }
  inline static const string busy =
      "HTTP/1.1 503 Service Unavailable\r\nConnection: close\r\n"
      "Retry-After: 1\r\nContent-Length: 0\r\n\r\n";

  // Reserve no more sockets when the responder itself is saturated.
  static void rejectNow(Handle fd) {
    size_t sent = 0;
    while (sent < busy.size()) {
      int n = send(fd, busy.data() + sent, int(busy.size() - sent), 0);
      if (n <= 0)
        break;
      sent += n;
    }
    finish(fd);
  }
  void respond() {
    for (;;) {
      std::unique_lock<std::mutex> lock(mutex);
      rejectWake.wait(lock, [&] { return done || fallback || !rejections.empty(); });
      auto count = fallback;
      fallback = 0;
      Job j;
      if (!rejections.empty()) {
        j = std::move(rejections.front());
        rejections.pop_front();
      } else if (done && !count)
        return;
      lock.unlock();

      Record r;
      r.action = "overload";
      r.status = 503;
      r.client = "-";
      if (count)
        log(r, count);
      if (j.client) {
        r.client = j.peer;
        // Closing before the first request bytes arrive can reset a Windows
        // client mid-write. Only the responder waits, never the listener.
        j.client->ready(false, 25);
        deadline = std::chrono::steady_clock::now() + std::chrono::milliseconds(25);
        try {
          j.client->sendAll(busy, &r.bytes);
        } catch (int) {
          // A disconnected or stalled peer still counts as rejected.
        }
        finish(j.client->fd);
        j.client.reset();
        log(r);
      }
    }
  }
  void run() {
    for (;;) {
      std::unique_lock<std::mutex> lock(mutex);
      wake.wait(lock, [&] { return done || !jobs.empty(); });
      if (done)
        return;
      auto j = std::move(jobs.front());
      jobs.pop_front();
      lock.unlock();
      Record r;
      r.client = j.peer;
      deadline =
          std::chrono::steady_clock::now() + std::chrono::seconds(cfg.timeout);
      try {
        serve(*j.client, cfg, r, cache);
      } catch (...) {
        r.action = "interrupted";
      }
      finish(j.client->fd);
      if (r.action == "allowed")
        ++completed;
      else if (r.action == "blocked")
        ++blocked;
      else
        ++failed;
      log(r);
    }
  }

public:
  explicit Pool(Config c) : cfg(c), cache(cfg) {}
  void start() {
    threads.emplace_back(&Pool::respond, this);
    for (int i = 0; i < cfg.workers; i++)
      threads.emplace_back(&Pool::run, this);
  }
  void submit(Ptr p, string peer) {
    std::unique_lock<std::mutex> lock(mutex);
    ++accepted;
    if (jobs.size() >= size_t(cfg.queue)) {
      ++rejected;
      if (rejections.size() < 32)
        rejections.push_back({std::move(p), std::move(peer)});
      else
        ++fallback;
      lock.unlock();
      rejectWake.notify_one();
      if (p)
        rejectNow(p->fd);
      return;
    }
    jobs.push_back({std::move(p), std::move(peer)});
    peak = std::max(peak, jobs.size());
    wake.notify_one();
  }
  ~Pool() {
    {
      std::lock_guard<std::mutex> lock(mutex);
      done = true;
      failed += jobs.size();
      jobs.clear();
    }
    wake.notify_all();
    rejectWake.notify_one();
    for (auto &t : threads)
      t.join();
    std::cout << "Stats accepted=" << accepted << " completed=" << completed
              << " blocked=" << blocked << " overload=" << rejected
              << " failed=" << failed << " peak_queue=" << peak << std::endl;
    cache.summary(std::cout);
  }
};
static void listenLoop(Config c) {
  Socket server(socket(AF_INET, SOCK_STREAM, 0));
  if (server.fd == invalid)
    throw 502;
  server.nonblocking();
  sockaddr_in addr{};
  addr.sin_family = AF_INET;
  inet_pton(AF_INET, c.listen.c_str(), &addr.sin_addr);
  addr.sin_port = htons(c.port);
  if (bind(server.fd, (sockaddr *)&addr, sizeof addr) ||
      listen(server.fd, c.queue))
    throw 502;
  Pool pool(c);
  pool.start();
  std::cout << "Listening on " << c.listen << ":" << c.port
            << (c.demo ? " (local demo)" : "") << std::endl;
  while (!stopping) {
    if (!server.ready(false, 200))
      continue;
    sockaddr_in peer{};
#ifdef _WIN32
    int n = sizeof peer;
#else
    socklen_t n = sizeof peer;
#endif
    auto p = std::make_unique<Socket>(accept(server.fd, (sockaddr *)&peer, &n));
    if (p->fd == invalid)
      continue;
    p->nonblocking();
    char ip[INET_ADDRSTRLEN]{};
    inet_ntop(AF_INET, &peer.sin_addr, ip, sizeof ip);
    pool.submit(std::move(p),
                string(ip) + ":" + std::to_string(ntohs(peer.sin_port)));
  }
}
int main(int argc, char **argv) {
#ifdef _WIN32
  WSADATA w{};
  if (WSAStartup(MAKEWORD(2, 2), &w))
    return 1;
#else
  std::signal(SIGPIPE, SIG_IGN);
#endif
  std::signal(SIGINT, stop);
  std::signal(SIGTERM, stop);
  int result = 0;
  try {
    auto cfg = load(argc > 1 ? argv[1] : "config/server.conf");
    if (argc == 4 && string(argv[2]) == "--demo-port") {
      cfg.demo = number(argv[3], 65535, 1024);
      if (cfg.demo == cfg.port)
        throw 400;
    } else if (argc > 2)
      throw 400;
    listenLoop(cfg);
  } catch (...) {
    std::cerr << "Startup failed: check configuration, log path and listener\n";
    result = 1;
  }
#ifdef _WIN32
  WSACleanup();
#endif
  return result;
}
