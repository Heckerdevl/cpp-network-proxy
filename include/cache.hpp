#pragma once
#include "proxy.hpp"
#include <cstdint>
#include <list>
#include <mutex>
#include <unordered_map>

class Cache {
public:
  using Clock = std::chrono::steady_clock;
  struct Entry {
    string headers, body;
    Clock::time_point generated;
    int lifetime = 0;
    size_t charge = 0;
    long long age() const {
      return std::chrono::duration_cast<std::chrono::seconds>(
          Clock::now() - generated).count();
    }
  };
  using Hit = std::shared_ptr<const Entry>;
  using Generation = std::uint64_t;
  explicit Cache(const Config &cfg) : limit(cfg.cacheBytes) {}
  Hit lookup(const string &, Generation &);
  void bypass();
  void invalidate(const string &, bool);
  void summary(std::ostream &);

  // A reservation survives partial reads, exceptions and abandoned fills.
  class Fill {
    Cache &owner;
    size_t reserved = 0;
  public:
    explicit Fill(Cache &cache) : owner(cache) {}
    Fill(const Fill &) = delete;
    ~Fill();
    bool reserve(size_t);
    void commit(const string &, Generation, std::shared_ptr<Entry>);
  };

private:
  using Order = std::list<string>;
  struct Node {
    Hit entry;
    Order::iterator position;
  };
  using Index = std::unordered_map<string, Node>;
  void erase(Index::iterator);
  const size_t limit;
  size_t used = 0, pending = 0;
  Generation generation = 0;
  std::uint64_t hits = 0, misses = 0, bypasses = 0, evictions = 0, expired = 0;
  std::mutex mutex;
  Order order;
  Index index;
};
