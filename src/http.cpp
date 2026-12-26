#include "cache.hpp"
#include <ctime>
#include <iomanip>
namespace {
using Headers = std::vector<std::pair<string, string>>;
struct Message {
  string first, rest;
  Headers fields;
  string one(string key) const {
    string value;
    bool found = false;
    for (auto &h : fields)
      if (h.first == key) {
        if (found || h.second.empty())
          throw 400;
        found = true;
        value = h.second;
      }
    return value;
  }
};
Message header(Socket &socket) {
  Message m;
  string data;
  char buf[8192];
  size_t split;
  while ((split = data.find("\r\n\r\n")) == string::npos) {
    if (data.size() >= 32768)
      throw 431;
    int n = socket.read(buf, sizeof buf);
    if (!n)
      throw 400;
    data.append(buf, n);
  }
  if (split > 32764)
    throw 431;
  m.rest = data.substr(split + 4);
  size_t pos = 0;
  for (;;) {
    auto end = data.find("\r\n", pos);
    string line = data.substr(pos, end - pos);
    for (unsigned char c : line)
      if ((c < 32 && c != '\t') || c == 127)
        throw 400;
    if (pos == 0)
      m.first = line;
    else {
      auto k = line.find(':');
      string name = lower(line.substr(0, k));
      if (!k || k == string::npos ||
          name.find_first_not_of(
              "abcdefghijklmnopqrstuvwxyz0123456789!#$%&'*+-.^_|~") !=
              string::npos)
        throw 400;
      m.fields.emplace_back(name, trim(line.substr(k + 1)));
    }
    if (end == split)
      break;
    pos = end + 2;
  }
  return m;
}
string filtered(const Message &m, bool response, bool omitAge = false) {
  std::set<string> skip = {"connection",
                           "proxy-connection",
                           "proxy-authorization",
                           "proxy-authenticate",
                           "keep-alive",
                           "upgrade",
                           "te",
                           "trailer",
                           "content-length",
                           "transfer-encoding"};
  if (omitAge)
    skip.insert("age");
  if (!response)
    skip.insert("host");
  for (auto &h : m.fields)
    if (h.first == "connection") {
      std::istringstream words(lower(h.second));
      for (string key; getline(words, key, ',');)
        skip.insert(trim(key));
    }
  string out;
  for (auto &h : m.fields)
    if (!skip.count(h.first))
      out += h.first + ": " + h.second + "\r\n";
  return out;
}
struct Target {
  string host;
  int port = 80;
  explicit Target(string auth) {
    auto k = auth.find(':');
    host = lower(auth.substr(0, k));
    if (!host.empty() && host.back() == '.')
      host.pop_back();
    if (!validHost(host))
      throw 400;
    if (k != string::npos)
      port = number(auth.substr(k + 1), 65535);
  }
};
bool eligibleRequest(const Message &req) {
  // Unknown fields might carry credentials or select another representation.
  for (const auto &[name, value] : req.fields) {
    if (name == "host" || name == "user-agent" || name == "accept" ||
        name == "accept-language" || name == "accept-encoding")
      continue;
    if ((name == "connection" || name == "proxy-connection") &&
        (lower(value) == "close" || lower(value) == "keep-alive"))
      continue;
    return false;
  }
  return true;
}

// Accept only the IMF-fixdate form. Reformat to reject normalized invalid dates.
long long apparentAge(const string &value) {
  std::tm tm{};
  std::istringstream input(value);
  input.imbue(std::locale::classic());
  constexpr auto format = "%a, %d %b %Y %H:%M:%S GMT";
  if (!(input >> std::get_time(&tm, format)) || tm.tm_year < 70)
    throw 400;
#ifdef _WIN32
  auto date = _mkgmtime(&tm);
#else
  auto date = timegm(&tm);
#endif
  std::ostringstream canonical;
  canonical.imbue(std::locale::classic());
  canonical << std::put_time(&tm, format);
  if (date == -1 || canonical.str() != value)
    throw 400;
  return std::max<long long>(0, std::time(nullptr) - date);
}

bool freshness(const Message &res, Cache::Clock::time_point started,
               Cache::Entry &entry) {
  if (res.first.rfind("HTTP/1.1 200 ", 0) != 0 && res.first.rfind("HTTP/1.0 200 ", 0) != 0)
    return false;
  int maxAge = -1, shared = -1, age = 0;
  long long apparent = 0;
  std::set<string> seen;
  try {
    for (const auto &[name, value] : res.fields) {
      if (!seen.insert(name).second || value.empty())
        return false;
      if (name == "age")
        age = number(value, 999999999, 0);
      else if (name == "date")
        apparent = apparentAge(value);
      else if (name == "connection") {
        if (lower(value) != "close")
          return false;
      } else if (name != "cache-control" && name != "content-length" &&
                 name != "content-type" && name != "server" &&
                 name != "last-modified" && name != "etag" &&
                 name != "accept-ranges" && name != "expires")
        return false;
    }
    string control = lower(res.one("cache-control"));
    if (control.empty() || control.back() == ',')
      return false;
    std::istringstream fields(control);
    std::set<string> directives;
    for (string item; getline(fields, item, ',');) {
      item = trim(item);
      auto equal = item.find('=');
      string name = item.substr(0, equal);
      if (!directives.insert(name).second)
        return false;
      if (item == "public" || item == "must-revalidate" ||
          item == "proxy-revalidate" || item == "no-transform")
        continue;
      if (equal == string::npos || (name != "max-age" && name != "s-maxage"))
        return false;
      (name == "max-age" ? maxAge : shared) = number(item.substr(equal + 1), 999999999, 0);
    }
  } catch (int) {
    return false; // Unsupported metadata must not break forwarding.
  }
  entry.lifetime = shared >= 0 ? shared : maxAge;
  auto now = Cache::Clock::now();
  entry.generated = std::min(now - std::chrono::seconds(apparent),
                             started - std::chrono::seconds(age));
  return entry.lifetime > 0 && entry.age() < entry.lifetime;
}

struct Transaction {
  Cache &cache;
  string key;
  Cache::Generation stamp = 0;
  bool lookup = false;
  Cache::Clock::time_point started = Cache::Clock::now();
};

void transfer(Socket &from, Socket &to, string initial, long long left,
              size_t *count, string *capture = nullptr) {
  // A negative length means a close-delimited stream (also used for raw
  // chunks).
  char buf[16384];
  while (left != 0) {
    if (initial.empty()) {
      int n =
          from.read(buf, int(left < 0 ? sizeof buf
                                      : std::min<long long>(left, sizeof buf)));
      if (!n) {
        if (left > 0)
          throw 502;
        return;
      }
      initial.assign(buf, n);
    }
    if (left >= 0) {
      if (initial.size() > size_t(left))
        initial.resize(size_t(left));
      left -= initial.size();
    }
    if (capture)
      capture->append(initial);
    to.sendAll(initial, count);
    initial.clear();
  }
}
string reason(int status) {
  static const std::map<int, string> titles = {
      {400, "Bad Request"},        {403, "Forbidden"},
      {408, "Request Timeout"},    {413, "Payload Too Large"},
      {417, "Expectation Failed"}, {431, "Request Header Fields Too Large"},
      {501, "Not Implemented"},    {502, "Bad Gateway"},
      {504, "Gateway Timeout"}};
  return titles.at(status);
}
void relay(Socket &upstream, Socket &client, Record &log, Transaction &tx,
           const Config &cfg) {
  Message res = header(upstream);
  std::istringstream status(res.first);
  string version, code;
  status >> version >> code;
  if ((version != "HTTP/1.1" && version != "HTTP/1.0") || code.size() != 3)
    throw 502;
  int n = number(code, 599, 200);
  if (cfg.cacheEnabled && log.method == "POST" && n < 400) {
    bool related = std::any_of(res.fields.begin(), res.fields.end(), [](const auto &h) {
      return h.first == "location" || h.first == "content-location";
    });
    tx.cache.invalidate(tx.key, related);
  }
  string cl = res.one("content-length"),
         te = lower(res.one("transfer-encoding"));
  if (!te.empty() && (te != "chunked" || !cl.empty()))
    throw 502;
  string out = res.first + "\r\n" + filtered(res, true);
  long long size = -1;
  if (!cl.empty()) {
    if (cl.size() > 18 || cl.find_first_not_of("0123456789") != string::npos)
      throw 502;
    size = std::stoll(cl);
    if (n != 204)
      out += "Content-Length: " + cl + "\r\n";
  }
  if (te == "chunked" && n != 204)
    out += "Transfer-Encoding: chunked\r\n";
  Cache::Fill fill(tx.cache);
  std::shared_ptr<Cache::Entry> entry;
  if (tx.lookup && n == 200 && size >= 0 && size <= static_cast<long long>(cfg.objectBytes) &&
      res.rest.size() <= size_t(size)) {
    auto candidate = std::make_shared<Cache::Entry>();
    if (freshness(res, tx.started, *candidate)) {
      candidate->headers = res.first + "\r\n" + filtered(res, true, true) +
                           "Content-Length: " + cl + "\r\n";
      size_t charge = 256 + 2 * tx.key.size() + candidate->headers.size() + size_t(size);
      if (fill.reserve(charge)) {
        candidate->body.reserve(size_t(size));
        entry = std::move(candidate);
      }
    }
  }
  log.status = n;
  client.sendAll(out + "Connection: close\r\n\r\n", &log.bytes);
  if (log.method != "HEAD" && n != 204 && n != 304)
    transfer(upstream, client, std::move(res.rest), size, &log.bytes,
             entry ? &entry->body : nullptr);
  if (entry) {
    // Reject surplus bytes or a reset already visible at the framing boundary.
    char extra;
    if (!upstream.ready(false, 0) || recv(upstream.fd, &extra, 1, MSG_PEEK) == 0)
      fill.commit(tx.key, tx.stamp, std::move(entry));
  }
}
} // namespace
void serve(Socket &client, const Config &cfg, Record &log, Cache &cache) {
  bool upstreamPhase = false;
  try {
    Message req = header(client);
    std::istringstream start(req.first);
    string method, path, v;
    start >> method >> path >> v;
    if (req.first != method + " " + path + " " + v || path.empty() ||
        (v != "HTTP/1.1" && v != "HTTP/1.0") || method.empty() ||
        method.find_first_not_of("ABCDEFGHIJKLMNOPQRSTUVWXYZ") != string::npos)
      throw 400;
    if (method != "GET" && method != "HEAD" && method != "POST")
      throw 501;
    log.method = method;
    log.version = v;
    string host = req.one("host");
    if (host.empty() && v == "HTTP/1.1")
      throw 400;
    if (lower(path.substr(0, 7)) == "http://") {
      auto end = path.find_first_of("/?", 7);
      string authority = path.substr(7, end - 7);
      Target absolute(authority);
      if (!host.empty()) {
        Target h(host);
        if (h.host != absolute.host || h.port != absolute.port)
          throw 400;
      }
      host = authority;
      path = end == string::npos ? "/" : path.substr(end);
      if (path[0] == '?')
        path = "/" + path;
    }
    if (path[0] != '/' || path.find_first_of("#\\") != string::npos)
      throw 400;
    Target target(host);
    log.host = target.host + ":" + std::to_string(target.port);
    string cl = req.one("content-length");
    if (!req.one("transfer-encoding").empty())
      throw cl.empty() ? 501 : 400;
    if (!req.one("expect").empty())
      throw 417;
    if (cl.find_first_not_of("0123456789") != string::npos)
      throw 400;
    if (cl.size() > 9)
      throw 413;
    int size = cl.empty() ? 0 : number(cl, 999999999, 0);
    if (size > 8388608)
      throw 413;
    string out = method + " " + path + " HTTP/1.1\r\nHost: " + log.host +
                 "\r\n" + filtered(req, false);
    if (!cl.empty() || method == "POST")
      out += "Content-Length: " + std::to_string(size) + "\r\n";
    upstreamPhase = true;
    auto addresses = resolveAllowed(cfg, target.host, target.port);
    Transaction tx{cache, log.host + path};
    for (const auto &[name, value] : req.fields) {
      if (name == "cache-control" && lower(value).find("only-if-cached") != string::npos) {
        cache.bypass();
        throw 504;
      }
    }
    tx.lookup = cfg.cacheEnabled && method == "GET" && eligibleRequest(req);
    if (tx.lookup) {
      if (auto hit = cache.lookup(tx.key, tx.stamp)) {
        log.status = 200;
        client.sendAll(hit->headers + "Age: " + std::to_string(hit->age()) +
                           "\r\nConnection: close\r\n\r\n", &log.bytes);
        client.sendAll(hit->body, &log.bytes);
        log.action = "allowed";
        return;
      }
    } else
      cache.bypass();
    auto upstream = connectTo(addresses, target.port);
    upstream->sendAll(out + "Connection: close\r\n\r\n");
    transfer(client, *upstream, req.rest, size, nullptr);
    relay(*upstream, client, log, tx, cfg);
    log.action = "allowed";
  } catch (int e) {
    if (log.status) {
      log.action = "interrupted";
      return;
    }
    if (upstreamPhase && (e == 400 || e == 431))
      e = 502;
    if (!upstreamPhase && e == 504)
      e = 408;
    log.status = e;
    if (e == 403)
      log.action = "blocked";
    deadline = std::chrono::steady_clock::now() + std::chrono::seconds(1);
    client.sendAll("HTTP/1.1 " + std::to_string(e) + " " + reason(e) +
                       "\r\nContent-Length: 0\r\nConnection: close\r\n\r\n",
                   &log.bytes);
  }
}
