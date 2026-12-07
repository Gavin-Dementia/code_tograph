#pragma once

// @math[double] Doubling:
//   y = 2x
inline int twice(int x) { return x * 2; }

template <typename T>
T clampv(T v, T lo, T hi) {
    return v < lo ? lo : (v > hi ? hi : v);
}
