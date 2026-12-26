#include "cache.hpp"
#include <iomanip>

void Cache::erase(Index::iterator it) {
  used -= it->second.entry->charge;
  order.erase(it->second.position);
  index.erase(it);
}

Cache::Hit Cache::lookup(const string &key, Generation &stamp) {
  std::lock_guard<std::mutex> lock(mutex);
  stamp = generation;
  auto it = index.find(key);
  if (it != index.end()) {
    const auto &node = it->second;
    if (node.entry->age() < node.entry->lifetime) {
      order.splice(order.begin(), order, node.position);
      ++hits;
      return node.entry;
    }
    ++expired;
    erase(it);
  }
  ++misses;
  return {};
}

void Cache::invalidate(const string &key, bool related) {
  std::lock_guard<std::mutex> lock(mutex);
  ++generation; // Suppress outstanding fills that might predate the POST.
  if (related) {
    index.clear();
    order.clear();
    used = 0;
  } else {
    auto it = index.find(key);
    if (it != index.end())
      erase(it);
  }
}

void Cache::bypass() {
  std::lock_guard<std::mutex> lock(mutex);
  ++bypasses;
}

bool Cache::Fill::reserve(size_t bytes) {
  std::lock_guard<std::mutex> lock(owner.mutex);
  if (reserved || bytes > owner.limit - owner.pending)
    return false;
  owner.pending += bytes;
  reserved = bytes;
  return true;
}

Cache::Fill::~Fill() {
  if (reserved) {
    std::lock_guard<std::mutex> lock(owner.mutex);
    owner.pending -= reserved;
  }
}

void Cache::Fill::commit(const string &key, Generation stamp,
                         std::shared_ptr<Entry> entry) {
  std::lock_guard<std::mutex> lock(owner.mutex);
  if (!reserved || stamp != owner.generation || entry->age() >= entry->lifetime ||
      owner.index.count(key))
    return;
  entry->charge = reserved;
  while (owner.index.size() >= 4096 || reserved > owner.limit - owner.used) {
    auto victim = owner.index.find(owner.order.back());
    if (victim->second.entry->age() >= victim->second.entry->lifetime)
      ++owner.expired;
    else
      ++owner.evictions;
    owner.erase(victim);
  }
  owner.order.push_front(key);
  try {
    owner.index.emplace(key, Node{std::move(entry), owner.order.begin()});
  } catch (...) {
    owner.order.pop_front();
    throw;
  }
  owner.used += reserved;
}

void Cache::summary(std::ostream &out) {
  std::lock_guard<std::mutex> lock(mutex);
  out << "Cache hits=" << hits << " misses=" << misses
      << " bypasses=" << bypasses << " evictions=" << evictions
      << " expired=" << expired << " bytes=" << used
      << " hit_ratio=" << std::fixed << std::setprecision(6)
      << (hits + misses ? double(hits) / (hits + misses) : 0.0) << std::endl;
}
