#include "proxy.hpp"
#include <cerrno>
using namespace std::chrono;
thread_local steady_clock::time_point deadline;
Socket::~Socket() {
  if (fd == invalid)
    return;
#ifdef _WIN32
  closesocket(fd);
#else
  close(fd);
#endif
}
void Socket::nonblocking() {
#ifdef _WIN32
  u_long flag = 1;
  if (ioctlsocket(fd, FIONBIO, &flag))
    throw 502;
#else
  if (fcntl(fd, F_SETFL, O_NONBLOCK) < 0)
    throw 502;
#endif
}
bool Socket::ready(bool writing, int ms) {
#ifdef _WIN32
  WSAPOLLFD p{fd, short(writing ? POLLWRNORM : POLLRDNORM), 0};
  return WSAPoll(&p, 1, ms) > 0;
#else
  pollfd p{fd, short(writing ? POLLOUT : POLLIN), 0};
  return poll(&p, 1, ms) > 0;
#endif
}
static int remaining() {
  auto n = duration_cast<milliseconds>(deadline - steady_clock::now()).count();
  if (n <= 0)
    throw 504;
  return int(n);
}
static bool pending() {
#ifdef _WIN32
  int e = WSAGetLastError();
  return e == WSAEWOULDBLOCK || e == WSAEINPROGRESS || e == WSAEINTR;
#else
  return errno == EAGAIN || errno == EWOULDBLOCK || errno == EINPROGRESS ||
         errno == EINTR;
#endif
}
int Socket::read(char *buf, int len) {
  for (;;) {
    if (!ready(false, remaining()))
      throw 504;
    int n = recv(fd, buf, len, 0);
    if (n >= 0)
      return n;
    if (!pending())
      throw 502;
  }
}
void Socket::sendAll(const string &data, size_t *total) {
  size_t i = 0;
  while (i < data.size()) {
    if (!ready(true, remaining()))
      throw 504;
    int n = send(fd, data.data() + i, int(data.size() - i), 0);
    if (n < 0 && pending())
      continue;
    if (n <= 0)
      throw 502;
    i += n;
    if (total)
      *total += n;
  }
}
// Conservative IPv4 policy. Also exclude Azure's virtual platform address.
static bool restricted(unsigned long x) {
  unsigned a = x >> 24, b = (x >> 16) & 255, c = (x >> 8) & 255;
  return a == 0 || a == 10 || a == 127 || a >= 224 ||
         (a == 100 && b >= 64 && b <= 127) || (a == 169 && b == 254) ||
         (a == 172 && b >= 16 && b <= 31) ||
         (a == 192 && (b == 168 || (b == 0 && (c == 0 || c == 2)) ||
                       (b == 88 && c == 99))) ||
         (a == 198 && (b == 18 || b == 19 || (b == 51 && c == 100))) ||
         (a == 203 && b == 0 && c == 113) || x == 0xa83f8110;
}
Addresses resolveAllowed(const Config &cfg, const string &host, int port) {
  if (cfg.blocked(host))
    throw 403;
  if (cfg.demo) {
    if (host != "127.0.0.1" || port != cfg.demo)
      throw 403;
  } else if (port != 80 || host == "localhost" ||
             host.find('.') == string::npos)
    throw 403;
  addrinfo hints{}, *raw = nullptr;
  hints.ai_family = AF_INET;
  hints.ai_socktype = SOCK_STREAM;
  if (getaddrinfo(host.c_str(), nullptr, &hints, &raw))
    throw 502;
  Addresses list(raw, freeaddrinfo);
  // Validate every answer before dialing. Never re-resolve during connect.
  for (auto p = raw; p; p = p->ai_next) {
    auto ip = reinterpret_cast<sockaddr_in *>(p->ai_addr)->sin_addr;
    char text[INET_ADDRSTRLEN]{};
    if (!inet_ntop(AF_INET, &ip, text, sizeof text) || cfg.blocked(text) ||
        (!cfg.demo && restricted(ntohl(ip.s_addr))))
      throw 403;
  }
  return list;
}
Ptr connectTo(const Addresses &addresses, int port) {
  for (auto p = addresses.get(); p; p = p->ai_next) {
    auto dest = *reinterpret_cast<sockaddr_in *>(p->ai_addr);
    dest.sin_port = htons(port);
    auto s = std::make_unique<Socket>(socket(AF_INET, SOCK_STREAM, 0));
    if (s->fd == invalid)
      continue;
    s->nonblocking();
    if (connect(s->fd, reinterpret_cast<sockaddr *>(&dest), sizeof dest) == 0)
      return s;
    if (!pending())
      continue;
    if (!s->ready(true, remaining()))
      throw 504;
    int err = 0;
#ifdef _WIN32
    int len = sizeof err;
#else
    socklen_t len = sizeof err;
#endif
    if (!getsockopt(s->fd, SOL_SOCKET, SO_ERROR, reinterpret_cast<char *>(&err),
                    &len) &&
        !err)
      return s;
  }
  throw 502;
}
