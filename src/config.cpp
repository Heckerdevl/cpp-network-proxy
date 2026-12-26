#include "proxy.hpp"
string lower(string s) {
  for (char &c : s)
    if (c >= 'A' && c <= 'Z')
      c += 32;
  return s;
}
string trim(string s) {
  auto i = s.find_first_not_of(" \t\r");
  return i == string::npos ? ""
                           : s.substr(i, s.find_last_not_of(" \t\r") - i + 1);
}
int number(string s, int max, int min) {
  if (s.empty() || s.size() > 9 ||
      s.find_first_not_of("0123456789") != string::npos)
    throw 400;
  int n = std::stoi(s);
  if (n < min || n > max)
    throw 400;
  return n;
}
bool validHost(string s) {
  if (s.empty() || s.size() > 253 || s.back() == '.')
    return false;
  std::istringstream in(s);
  for (string t; getline(in, t, '.');)
    if (t.empty() || t.size() > 63 || t.front() == '-' || t.back() == '-' ||
        t.find_first_not_of("abcdefghijklmnopqrstuvwxyz0123456789-") !=
            string::npos)
      return false;
  return true;
}
bool Config::blocked(string host) const {
  if (deny.count(host))
    return true;
  for (auto i = host.find('.'); i != string::npos; i = host.find('.', i + 1))
    if (deny.count("*" + host.substr(i)))
      return true;
  return false;
}
Config load(string path) {
  Config c;
  string rules = "config/blocked.txt", s;
  std::ifstream f(path);
  std::set<string> seen;
  if (!f)
    throw 400;
  while (getline(f, s)) {
    s = trim(s.substr(0, s.find('#')));
    if (s.empty())
      continue;
    auto p = s.find('=');
    string k = trim(s.substr(0, p)), v = trim(s.substr(p + 1));
    if (p == string::npos || v.empty() || !seen.insert(k).second)
      throw 400;
    if (k == "port")
      c.port = number(v, 65535);
    else if (k == "listen")
      c.listen = v;
    else if (k == "workers")
      c.workers = number(v, 64);
    else if (k == "queue")
      c.queue = number(v, 1024);
    else if (k == "timeout")
      c.timeout = number(v, 120);
    else if (k == "cache_enabled") {
      if (v != "true" && v != "false")
        throw 400;
      c.cacheEnabled = v == "true";
    } else if (k == "cache_max_bytes")
      c.cacheBytes = number(v, 536870912);
    else if (k == "cache_max_object_bytes")
      c.objectBytes = number(v, 8388608);
    else if (k == "rules")
      rules = v;
    else if (k == "log")
      c.log = v;
    else
      throw 400;
  }
  in_addr ip{};
  if (c.objectBytes > c.cacheBytes || !f.eof() || seen.empty() ||
      inet_pton(AF_INET, c.listen.c_str(), &ip) != 1 ||
      (ntohl(ip.s_addr) >> 24) != 127)
    throw 400;
  std::ifstream r(rules);
  if (!r)
    throw 400;
  while (getline(r, s)) {
    s = lower(trim(s.substr(0, s.find('#'))));
    if (s.empty())
      continue;
    if (s.back() == '.')
      s.pop_back();
    if (!validHost(s.rfind("*.", 0) == 0 ? s.substr(2) : s))
      throw 400;
    c.deny.insert(s);
  }
  if (!r.eof() || !std::ofstream(c.log, std::ios::app))
    throw 400;
  return c;
}
