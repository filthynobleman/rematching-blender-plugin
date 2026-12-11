# SPDX-License-Identifier: MIT
"""Procedural test meshes (NumPy only), including degenerate and non-manifold cases."""

import numpy as np


def icosphere(subdiv=3):
    t = (1.0 + 5 ** 0.5) / 2.0
    V = [(-1, t, 0), (1, t, 0), (-1, -t, 0), (1, -t, 0), (0, -1, t), (0, 1, t), (0, -1, -t),
         (0, 1, -t), (t, 0, -1), (t, 0, 1), (-t, 0, -1), (-t, 0, 1)]
    F = [(0, 11, 5), (0, 5, 1), (0, 1, 7), (0, 7, 10), (0, 10, 11), (1, 5, 9), (5, 11, 4),
         (11, 10, 2), (10, 7, 6), (7, 1, 8), (3, 9, 4), (3, 4, 2), (3, 2, 6), (3, 6, 8),
         (3, 8, 9), (4, 9, 5), (2, 4, 11), (6, 2, 10), (8, 6, 7), (9, 8, 1)]
    V = [np.array(v, float) / np.linalg.norm(v) for v in V]
    for _ in range(subdiv):
        cache, F2 = {}, []

        def mid(a, b):
            k = (min(a, b), max(a, b))
            if k not in cache:
                m = V[a] + V[b]
                V.append(m / np.linalg.norm(m))
                cache[k] = len(V) - 1
            return cache[k]
        for a, b, c in F:
            ab, bc, ca = mid(a, b), mid(b, c), mid(c, a)
            F2 += [(a, ab, ca), (b, bc, ab), (c, ca, bc), (ab, bc, ca)]
        F = F2
    return np.array(V), np.array(F, dtype=np.int64)


def torus(nu=64, nv=24, R=1.0, r=0.35):
    u, v = np.meshgrid(np.arange(nu) * 2 * np.pi / nu, np.arange(nv) * 2 * np.pi / nv, indexing="ij")
    V = np.stack([(R + r * np.cos(v)) * np.cos(u), (R + r * np.cos(v)) * np.sin(u), r * np.sin(v)], -1).reshape(-1, 3)
    F = []
    for i in range(nu):
        for j in range(nv):
            a, b = i * nv + j, ((i + 1) % nu) * nv + j
            c, d = ((i + 1) % nu) * nv + (j + 1) % nv, i * nv + (j + 1) % nv
            F += [(a, b, c), (a, c, d)]
    return V, np.array(F, dtype=np.int64)


def grid(n=40, holes=True):
    x, y = np.meshgrid(np.linspace(0, 1, n), np.linspace(0, 1, n), indexing="ij")
    V = np.stack([x, y, 0.15 * np.sin(6 * x) * np.cos(5 * y)], -1).reshape(-1, 3)
    F = []
    for i in range(n - 1):
        for j in range(n - 1):
            if holes and 0.3 < i / n < 0.45 and 0.3 < j / n < 0.5:
                continue
            a, b, c, d = i * n + j, (i + 1) * n + j, (i + 1) * n + j + 1, i * n + j + 1
            F += [(a, b, c), (a, c, d)]
    return V, np.array(F, dtype=np.int64)


def merge(*meshes, offsets=None):
    Vs, Fs, base = [], [], 0
    for k, (V, F) in enumerate(meshes):
        off = np.zeros(3) if offsets is None else np.asarray(offsets[k], float)
        Vs.append(V + off)
        Fs.append(F + base)
        base += len(V)
    return np.vstack(Vs), np.vstack(Fs)


def noisy(V, F, scale=0.01, seed=1):
    rng = np.random.default_rng(seed)
    return V + scale * rng.standard_normal(V.shape), F


def non_manifold():
    """Two spheres glued at one vertex, a fin of three faces on an edge, a
    duplicated face, a degenerate face and an unreferenced vertex."""
    V1, F1 = icosphere(2)
    V2, F2 = icosphere(2)
    V2 = V2 + np.array([2.0, 0, 0])
    p = int(np.argmax(V1[:, 0]))
    q = int(np.argmin(V2[:, 0]))
    V2[q] = V1[p]
    V, F = merge((V1, F1), (V2, F2))
    F = np.where(F == len(V1) + q, p, F)                  # non-manifold vertex
    a, b = F[0, 0], F[0, 1]
    V = np.vstack([V, [[0, 0, 2.0]], [[5, 5, 5]]])         # fin apex + unreferenced
    F = np.vstack([F, [[a, b, len(V) - 2]], F[5:6], [[3, 3, 7]]])
    return V, F


def all_meshes():
    V, F = icosphere(3)
    yield "icosphere", V, F
    V, F = torus()
    yield "torus", V, F
    V, F = grid()
    yield "grid_with_hole", V, F
    yield "noisy_sphere", *noisy(*icosphere(3))
    yield "components", *merge(icosphere(2), torus(32, 12), grid(15, False),
                               offsets=[(0, 0, 0), (3, 0, 0), (0, 3, 0)])
    yield "non_manifold", *non_manifold()
    s = icosphere(3)
    yield "tiny_scale", s[0] * 1e-3, s[1]
