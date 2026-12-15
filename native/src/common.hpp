// SPDX-License-Identifier: MIT
// Pieces shared by the native implementations (remesh.cpp, diskify.cpp).
#pragma once

#include <cstdint>
#include <vector>

namespace rm {
namespace common {

using i64 = int64_t;

struct MT19937 {
    uint32_t mt[624];
    int index;
    explicit MT19937(uint32_t seed) {
        mt[0] = seed;
        for (int i = 1; i < 624; ++i) mt[i] = 1812433253u * (mt[i - 1] ^ (mt[i - 1] >> 30)) + static_cast<uint32_t>(i);
        index = 624;
    }
    uint32_t operator()() {
        if (index >= 624) {
            for (int i = 0; i < 624; ++i) {
                const uint32_t y = (mt[i] & 0x80000000u) | (mt[(i + 1) % 624] & 0x7FFFFFFFu);
                mt[i] = mt[(i + 397) % 624] ^ (y >> 1) ^ ((y & 1u) ? 0x9908B0DFu : 0u);
            }
            index = 0;
        }
        uint32_t y = mt[index++];
        y ^= y >> 11;
        y ^= (y << 7) & 0x9D2C5680u;
        y ^= (y << 15) & 0xEFC60000u;
        y ^= y >> 18;
        return y;
    }
};

// std::uniform_int_distribution<int>(0, n - 1) as implemented by libstdc++
inline i64 uniform_index(uint32_t seed, i64 n) {
    MT19937 eng(seed);
    const uint64_t un = static_cast<uint64_t>(n);
    uint64_t product = static_cast<uint64_t>(eng()) * un;
    uint64_t low = product & 0xFFFFFFFFull;
    if (low < un) {
        const uint64_t threshold = (0x100000000ull - un) % un;
        while (low < threshold) {
            product = static_cast<uint64_t>(eng()) * un;
            low = product & 0xFFFFFFFFull;
        }
    }
    return static_cast<i64>(product >> 32);
}

// cut::MinHeap used as a max-heap (keys stored negated), same sift rules
struct MaxHeap {
    std::vector<double> keys;
    std::vector<i64> ids, perm;
    explicit MaxHeap(const std::vector<double> &k) {
        keys.reserve(k.size()); ids.reserve(k.size()); perm.reserve(k.size());
        for (double x : k) {
            perm.push_back(static_cast<i64>(keys.size()));
            ids.push_back(static_cast<i64>(keys.size()));
            keys.push_back(-x);
            move_up(static_cast<i64>(keys.size()) - 1);
        }
    }
    void move_up(i64 element) {
        i64 v = perm[element];
        const double kv = keys[v];
        const i64 iv = ids[v];
        while (v != 0) {
            const i64 p = (v - 1) >> 1;
            if (keys[p] < kv) break;
            keys[v] = keys[p]; ids[v] = ids[p]; perm[ids[v]] = v;
            v = p;
        }
        keys[v] = kv; ids[v] = iv; perm[iv] = v;
    }
    void move_down(i64 element) {
        const i64 size = static_cast<i64>(keys.size());
        i64 v = perm[element];
        const double kv = keys[v];
        const i64 iv = ids[v];
        while (true) {
            i64 u = (v << 1) + 1;
            if (u >= size) break;
            if (u < size - 1 && keys[u] > keys[u + 1]) ++u;
            if (keys[u] > kv) break;
            keys[v] = keys[u]; ids[v] = ids[u]; perm[ids[v]] = v;
            v = u;
        }
        keys[v] = kv; ids[v] = iv; perm[iv] = v;
    }
    double get_key(i64 element) const { return -keys[perm[element]]; }
    void set_key(i64 element, double new_key) {
        new_key = -new_key;
        const i64 v = perm[element];
        const double old = keys[v];
        if (new_key > old) { keys[v] = new_key; move_down(element); }
        else if (new_key < old) { keys[v] = new_key; move_up(element); }
    }
};

}  // namespace common
}  // namespace rm
