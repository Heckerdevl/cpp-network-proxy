#pragma once
#ifdef _WIN32
#define NOMINMAX
#include <winsock2.h>
#include <ws2tcpip.h>
using Handle = SOCKET;
constexpr Handle invalid = INVALID_SOCKET;
#else
#include <arpa/inet.h>
#include <fcntl.h>
#include <netdb.h>
#include <poll.h>
#include <unistd.h>
using Handle = int;
constexpr Handle invalid = -1;
#endif
#include <algorithm>
#include <chrono>
#include <fstream>
#include <map>
#include <memory>
#include <set>
#include <sstream>
#include <stdexcept>
#include <string>
#include <vector>
using std::string;
struct Config {
  string listen = "127.0.0.1", log = "logs/access.log";
  int demo = 0, port = 8888, workers = 8, queue = 64, timeout = 10;
  bool cacheEnabled = false;
  size_t cacheBytes = 16777216, objectBytes = 524288;
  std::set<string> deny;
  bool blocked(string host) const;
};
string lower(string s);
string trim(string s);
bool validHost(string s);
int number(string s, int max, int min = 1);
Config load(string path);
struct Socket {
  Handle fd;
  explicit Socket(Handle h) : fd(h) {}
  Socket(const Socket &) = delete;
  ~Socket();
  void nonblocking();
  bool ready(bool writing, int ms);
  int read(char *data, int length);
  void sendAll(const string &data, size_t *total = nullptr);
};
using Ptr = std::unique_ptr<Socket>;
extern thread_local std::chrono::steady_clock::time_point deadline;
using Addresses = std::unique_ptr<addrinfo, decltype(&freeaddrinfo)>;
Addresses resolveAllowed(const Config &, const string &, int);
Ptr connectTo(const Addresses &, int);
struct Record {
  string client, host = "-", method = "-", version = "-", action = "error";
  int status = 0;
  size_t bytes = 0;
};
class Cache;
void serve(Socket &, const Config &, Record &, Cache &);
