# SPDX-License-Identifier: MIT
"""
Pure Python / NumPy implementation of the ReMatching remeshing algorithm.
This is the fallback used when the native library is not available; the
native C++ implementation (native/src/remesh.cpp) produces bit-identical
results.

    F. Maggioli, D. Baieri, E. Rodolà, S. Melzi,
    "ReMatching: Low-Resolution Representations for Scalable Shape Correspondence"
    https://arxiv.org/abs/2305.09274
    Reference implementation: https://github.com/filthynobleman/rematching

Pipeline (as the reference ``Remesh`` application):
    1. manifold repair                      (clean.cpp MakeManifold)
    2. optional resampling                  (preprocess.cpp)
    3. geodesic Voronoi farthest point sampling (graph.cpp, voronoifps.cpp)
    4. flat-union refinement                (flatunion.cpp, regiondict.cpp)
    5. reconstruction                       (reconstruction.cpp)
    6. clean-up                             (clean.cpp CleanUp)

Besides the output mesh, the result describes how it relates to the input,
so that it can be rebuilt from a deforming input:
    * recipe_idx / recipe_w (n_out, 3): every output vertex is
      sum_k recipe_w[:, k] * input_vertex[recipe_idx[:, k]];
    * corner_rows (m_out, k): the rows given for the input triangles, carried
      to the output triangles and rotated together with their corners.

Floating point sums are always computed sequentially (never pairwise) so that
the native implementation can reproduce them exactly.
"""

import heapq
import math

import numpy as np

__all__ = ["remesh", "RemeshResult"]

_INF = math.inf


# -----------------------------------------------------------------------------
#   Small helpers
# -----------------------------------------------------------------------------

def _seqsum(x):
    """Sum in index order (numpy's sum is pairwise)."""
    return float(np.add.accumulate(x)[-1]) if len(x) else 0.0


def _norm3(d):
    """Row norms computed as sqrt((x*x + y*y) + z*z)."""
    return np.sqrt((d[:, 0] * d[:, 0] + d[:, 1] * d[:, 1]) + d[:, 2] * d[:, 2])


def _cross(a, b):
    return np.stack([a[:, 1] * b[:, 2] - a[:, 2] * b[:, 1],
                     a[:, 2] * b[:, 0] - a[:, 0] * b[:, 2],
                     a[:, 0] * b[:, 1] - a[:, 1] * b[:, 0]], axis=1)


def _double_area(V, F):
    if len(F) == 0:
        return np.zeros(0)
    return _norm3(_cross(V[F[:, 1]] - V[F[:, 0]], V[F[:, 2]] - V[F[:, 0]]))


def _edge_keys(a, b, n):
    lo = np.minimum(a, b).astype(np.int64)
    hi = np.maximum(a, b).astype(np.int64)
    return lo * np.int64(n) + hi


def _face_edge_keys(F, n):
    """Keys of the three edges of each face, edge j = (F[:, j], F[:, j+1])."""
    return np.stack([_edge_keys(F[:, 0], F[:, 1], n),
                     _edge_keys(F[:, 1], F[:, 2], n),
                     _edge_keys(F[:, 2], F[:, 0], n)], axis=1)


def _connected_components(n, a, b):
    """Labels in [0, #components), ordered by the smallest node of each
    component (vectorised hooking + pointer jumping)."""
    lab = np.arange(n, dtype=np.int64)
    if len(a) == 0:
        return lab, n
    a = np.asarray(a, dtype=np.int64)
    b = np.asarray(b, dtype=np.int64)
    while True:
        la = lab[a]
        lb = lab[b]
        m = np.minimum(la, lb)
        new = lab.copy()
        np.minimum.at(new, la, m)
        np.minimum.at(new, lb, m)
        np.minimum.at(new, a, m)
        np.minimum.at(new, b, m)
        while True:
            jumped = new[new]
            if np.array_equal(jumped, new):
                break
            new = jumped
        if np.array_equal(new, lab):
            break
        lab = new
    _, labels = np.unique(lab, return_inverse=True)
    labels = labels.reshape(-1)
    return labels, (int(labels.max()) + 1 if n > 0 else 0)


class _Mesh:
    """Triangle mesh with per-vertex recipes and per-face rows."""
    __slots__ = ("V", "Ri", "Rw", "F", "FA")

    def __init__(self, V, Ri, Rw, F, FA):
        self.V, self.Ri, self.Rw, self.F, self.FA = V, Ri, Rw, F, FA

    def take_vertices(self, idx):
        """Keep / duplicate vertices: new vertex i is old vertex idx[i]."""
        self.V, self.Ri, self.Rw = self.V[idx], self.Ri[idx], self.Rw[idx]

    def take_faces(self, idx_or_mask):
        self.F, self.FA = self.F[idx_or_mask], self.FA[idx_or_mask]

    def remove_unreferenced(self):
        used = np.zeros(len(self.V), dtype=bool)
        if len(self.F):
            used[self.F.ravel()] = True
        keep = np.nonzero(used)[0]
        remap = np.full(len(self.V), -1, dtype=np.int64)
        remap[keep] = np.arange(len(keep))
        self.take_vertices(keep)
        self.F = remap[self.F] if len(self.F) else self.F.reshape(0, 3)


def _merge_recipes(Ri, Rw, a, b):
    """Recipes of the midpoints of the edges (a, b): 0.5 * (R[a] + R[b]),
    merged by input vertex (at most 3 distinct ones)."""
    idx = np.concatenate([Ri[a], Ri[b]], axis=1)                 # (n, 6)
    w = np.concatenate([Rw[a], Rw[b]], axis=1) * 0.5
    order = np.argsort(idx, axis=1, kind="stable")
    idx = np.take_along_axis(idx, order, axis=1)
    w = np.take_along_axis(w, order, axis=1)
    out_i = np.repeat(idx[:, :1], 3, axis=1)
    out_w = np.zeros((len(idx), 3))
    for r in range(len(idx)):
        ui, uw = [], []
        for c in range(6):
            if ui and ui[-1] == idx[r, c]:
                uw[-1] += w[r, c]
            else:
                ui.append(idx[r, c])
                uw.append(w[r, c])
        sel = [(i, x) for i, x in zip(ui, uw) if x != 0.0][:3]
        if not sel:
            sel = [(ui[0], 0.0)]
        for c, (i, x) in enumerate(sel):
            out_i[r, c] = i
            out_w[r, c] = x
        for c in range(len(sel), 3):
            out_i[r, c] = sel[0][0]
    return out_i, out_w


# -----------------------------------------------------------------------------
#   Manifold repair and clean-up (clean.cpp)
# -----------------------------------------------------------------------------

def _repair_non_manifold_edges(M):
    """Keep only the two largest triangles around each edge shared by more."""
    if len(M.F) == 0:
        return
    keys = _face_edge_keys(M.F, len(M.V)).ravel()
    fids = np.repeat(np.arange(len(M.F)), 3)
    _, inv, cnt = np.unique(keys, return_inverse=True, return_counts=True)
    inv = inv.reshape(-1)
    if cnt.max() <= 2:
        return
    areas = _double_area(M.V, M.F)
    bad = cnt[inv] > 2
    k = inv[bad]
    f = fids[bad]
    order = np.lexsort((-areas[f], k))
    k = k[order]
    f = f[order]
    start = np.r_[0, np.nonzero(np.diff(k))[0] + 1]
    rank = np.arange(len(k)) - np.repeat(start, np.diff(np.r_[start, len(k)]))
    delete = np.zeros(len(M.F), dtype=bool)
    delete[f[rank >= 2]] = True
    M.take_faces(~delete)


def _repair_non_manifold_vertices(M):
    """Split vertices whose triangles form several fans; the fan with the
    smallest corner keeps the vertex, the others get copies."""
    F = M.F
    if len(F) == 0:
        return
    nF, nV = len(F), len(M.V)
    corner_v = F.ravel()
    j0 = np.array([0, 1, 2])
    j1 = np.array([1, 2, 0])
    he_a = F[:, j0].ravel()
    he_b = F[:, j1].ravel()
    he_ca = (np.arange(nF)[:, None] * 3 + j0[None, :]).ravel()
    he_cb = (np.arange(nF)[:, None] * 3 + j1[None, :]).ravel()
    keys = _edge_keys(he_a, he_b, nV)
    order = np.argsort(keys, kind="stable")
    ks = keys[order]
    same = np.nonzero(ks[1:] == ks[:-1])[0]
    h1 = order[same]
    h2 = order[same + 1]
    ua, ub = [], []
    for x, y in ((he_ca, he_ca), (he_cb, he_cb), (he_ca, he_cb), (he_cb, he_ca)):
        c1 = x[h1]
        c2 = y[h2]
        m = corner_v[c1] == corner_v[c2]
        ua.append(c1[m])
        ub.append(c2[m])
    labels, _ = _connected_components(3 * nF, np.concatenate(ua), np.concatenate(ub))
    pair_keys = corner_v.astype(np.int64) * np.int64(3 * nF) + labels
    uniq, first, inv = np.unique(pair_keys, return_index=True, return_inverse=True)
    inv = inv.reshape(-1)
    fan_vertex = corner_v[first]
    is_first = np.r_[True, fan_vertex[1:] != fan_vertex[:-1]]
    if is_first.all():
        return
    new_index = np.empty(len(uniq), dtype=np.int64)
    new_index[is_first] = fan_vertex[is_first]
    extra = np.nonzero(~is_first)[0]
    new_index[extra] = nV + np.arange(len(extra))
    M.take_vertices(np.concatenate([np.arange(nV), fan_vertex[extra]]))
    M.F = new_index[inv].reshape(-1, 3)


def _make_manifold(M):
    _repair_non_manifold_edges(M)
    _repair_non_manifold_vertices(M)


def _remove_small_components(M, area_fraction):
    if len(M.F) == 0:
        return
    dbl = _double_area(M.V, M.F)
    tot = _seqsum(dbl)
    keys = _face_edge_keys(M.F, len(M.V)).ravel()
    fids = np.repeat(np.arange(len(M.F)), 3)
    order = np.argsort(keys, kind="stable")
    ks = keys[order]
    same = np.nonzero(ks[1:] == ks[:-1])[0]
    labels, nc = _connected_components(len(M.F), fids[order[same]], fids[order[same + 1]])
    c_area = np.bincount(labels, weights=dbl, minlength=nc)        # sequential
    c_count = np.bincount(labels, minlength=nc)
    c_delete = (c_area <= area_fraction * tot) | (c_count <= 3)
    if c_delete.all():
        c_delete[np.argmax(c_area)] = False                        # keep something
    M.take_faces(~c_delete[labels])
    M.remove_unreferenced()


def _remove_degeneracies(M, dist_threshold):
    M.remove_unreferenced()
    if len(M.V) == 0:
        return
    q = np.round(M.V / dist_threshold).astype(np.int64)
    _, first, inv = np.unique(q, axis=0, return_index=True, return_inverse=True)
    inv = inv.reshape(-1)
    M.take_vertices(first)
    M.F = inv[M.F]
    F = M.F
    M.take_faces((F[:, 0] != F[:, 1]) & (F[:, 1] != F[:, 2]) & (F[:, 2] != F[:, 0]))


def _clean_up(M, area_fraction, dist_threshold):
    _remove_degeneracies(M, dist_threshold)
    _make_manifold(M)
    if area_fraction > 0.0:
        _remove_small_components(M, area_fraction)
    else:
        M.remove_unreferenced()


# -----------------------------------------------------------------------------
#   Resampling (preprocess.cpp)
# -----------------------------------------------------------------------------

def _max_edge_length(V, F, output_size):
    avg_area = _seqsum(_double_area(V, F)) / (4.0 * output_size)
    return 2.0 * math.sqrt(avg_area / math.sqrt(3.0))


def _resample_mesh(M, max_edge_len, max_passes=64):
    """Split every edge longer than max_edge_len at its midpoint, repeatedly,
    with the face splitting patterns of rmt::ResampleMesh."""
    for _ in range(max_passes):
        V, F, FA = M.V, M.F, M.FA
        nV = len(V)
        if len(F) == 0:
            break
        a = F[:, [1, 2, 0]]          # opposite edge of vertex j: (F[j+1], F[j+2])
        b = F[:, [2, 0, 1]]
        keys = _edge_keys(a, b, nV)
        ukeys, inv = np.unique(keys.ravel(), return_inverse=True)
        inv = inv.reshape(-1)
        ua = ukeys // nV
        ub = ukeys % nV
        split = _norm3(V[ua] - V[ub]) > max_edge_len
        if not split.any():
            break
        mid_index = np.full(len(ukeys), -1, dtype=np.int64)
        mid_index[split] = nV + np.arange(int(split.sum()))
        sa, sb = ua[split], ub[split]
        Ri, Rw = _merge_recipes(M.Ri, M.Rw, sa, sb)
        V = np.vstack([V, 0.5 * (V[sa] + V[sb])])
        M.V, M.Ri, M.Rw = V, np.vstack([M.Ri, Ri]), np.vstack([M.Rw, Rw])
        NV = mid_index[inv].reshape(-1, 3)        # NewVerts[j]
        ns = (NV >= 0).sum(axis=1)
        newF = [F[ns == 0]]
        newA = [FA[ns == 0]]

        m = ns == 3
        if m.any():
            f, n = F[m], NV[m]
            newF += [n[:, [0, 1, 2]],
                     np.stack([n[:, 2], n[:, 1], f[:, 0]], 1),
                     np.stack([n[:, 0], n[:, 2], f[:, 1]], 1),
                     np.stack([n[:, 1], n[:, 0], f[:, 2]], 1)]
            newA += [FA[m]] * 4

        m = ns == 1
        if m.any():
            f, n, fa = F[m], NV[m], FA[m]
            j = np.argmax(n >= 0, axis=1)
            r = np.arange(len(f))
            fj, fj1, fj2 = f[r, j], f[r, (j + 1) % 3], f[r, (j + 2) % 3]
            nj = n[r, j]
            newF += [np.stack([fj, fj1, nj], 1), np.stack([fj2, fj, nj], 1)]
            newA += [fa, fa]

        m = ns == 2
        if m.any():
            f, n, fa = F[m], NV[m], FA[m]
            r = np.arange(len(f))
            j2 = np.argmin(n >= 0, axis=1)
            j0 = (j2 + 1) % 3
            j1 = (j2 + 2) % 3
            f0, f1, f2 = f[r, j0], f[r, j1], f[r, j2]
            n0, n1 = n[r, j0], n[r, j1]
            newF.append(np.stack([n1, n0, f2], 1))
            newA.append(fa)
            e0 = _norm3(V[f0] - V[n0])
            e1 = _norm3(V[f1] - V[n1])
            c = e1 < e0
            newF += [np.stack([f0, f1, np.where(c, n1, n0)], 1),
                     np.stack([np.where(c, f1, f0), n0, n1], 1)]
            newA += [fa, fa]
        M.F = np.concatenate(newF).astype(np.int64)
        M.FA = np.concatenate(newA)


# -----------------------------------------------------------------------------
#   Edge weights (graph.cpp, plus the isophotic extension)
# -----------------------------------------------------------------------------

def _vertex_normals(V, F):
    """Unit vertex normals: area-weighted sum of the incident face normals,
    normalized. If the sum vanishes, the normal of the largest incident face
    (smallest index on ties) is used, or +Z if all incident faces are
    degenerate. Unreferenced vertices get +Z."""
    fn = _cross(V[F[:, 1]] - V[F[:, 0]], V[F[:, 2]] - V[F[:, 0]])   # |fn| = 2 * area
    N = np.zeros_like(V)
    for j in range(3):
        np.add.at(N, F[:, j], fn)
    ln = _norm3(N)
    bad = ~(ln > 0.0)
    if bad.any():
        fa = _norm3(fn)
        cv = F.ravel()                       # corner order: face-major
        cf = np.repeat(np.arange(len(F)), 3)
        order = np.lexsort((cf, -fa[cf], cv))
        cv_s = cv[order]
        first = np.r_[True, cv_s[1:] != cv_s[:-1]]
        best = np.full(len(V), -1, dtype=np.int64)
        best[cv_s[first]] = cf[order][first]
        for v in np.nonzero(bad)[0]:
            f = best[v]
            N[v] = fn[f] if (f >= 0 and fa[f] > 0.0) else (0.0, 0.0, 1.0)
        ln = _norm3(N)
    N = N / ln[:, None]
    return N / _norm3(N)[:, None]


def _isophotic_distance(N, a, b):
    """Angle (radians) between the unit normals of the edge endpoints."""
    na, nb = N[a], N[b]
    s = _norm3(_cross(na, nb)).tolist()
    c = ((na[:, 0] * nb[:, 0] + na[:, 1] * nb[:, 1]) + na[:, 2] * nb[:, 2]).tolist()
    return np.array([math.atan2(y, x) for y, x in zip(s, c)])


_TIE_BREAK = 1e-6


def _build_adjacency(V, F, isophotic_weight=0.0):
    """Adjacency lists [(neighbour, weight), ...].

    t = isophotic_weight; L = edge length, Lm = mean edge length:
        t == 0      : L                      (reference implementation)
        0 < t < 1   : (1 - t) * L / Lm + t * angle
        t == 1      : angle + 1e-6 * L / Lm  (ties broken by length)"""
    n = len(V)
    a = np.concatenate([F[:, 0], F[:, 1], F[:, 2], F[:, 1], F[:, 2], F[:, 0]]).astype(np.int64)
    b = np.concatenate([F[:, 1], F[:, 2], F[:, 0], F[:, 0], F[:, 1], F[:, 2]]).astype(np.int64)
    keys = np.unique(a * n + b)
    a = keys // n
    b = keys % n
    w = _norm3(V[a] - V[b])            # same operation order as Eigen's norm()
    t = float(min(max(isophotic_weight, 0.0), 1.0))
    if t > 0.0:
        mean_len = _seqsum(w) / len(w) if len(w) else 0.0
        w_rel = w / mean_len if mean_len > 0.0 else w
        iso = _isophotic_distance(_vertex_normals(V, F), a, b)
        if t >= 1.0:
            w = iso + _TIE_BREAK * w_rel
        else:
            w = (1.0 - t) * w_rel + t * iso
    counts = np.bincount(a, minlength=n)
    bounds = np.r_[0, np.cumsum(counts)].tolist()
    pairs = list(zip(b.tolist(), w.tolist()))
    return [pairs[bounds[i]:bounds[i + 1]] for i in range(n)]


# -----------------------------------------------------------------------------
#   Voronoi farthest point sampling (voronoifps.cpp, cut::MinHeap)
# -----------------------------------------------------------------------------

class _MT19937:
    """std::mt19937."""

    def __init__(self, seed):
        mt = [0] * 624
        mt[0] = seed & 0xFFFFFFFF
        for i in range(1, 624):
            mt[i] = (1812433253 * (mt[i - 1] ^ (mt[i - 1] >> 30)) + i) & 0xFFFFFFFF
        self.mt = mt
        self.index = 624

    def __call__(self):
        mt = self.mt
        if self.index >= 624:
            for i in range(624):
                y = (mt[i] & 0x80000000) | (mt[(i + 1) % 624] & 0x7FFFFFFF)
                mt[i] = mt[(i + 397) % 624] ^ (y >> 1) ^ (0x9908B0DF if y & 1 else 0)
            self.index = 0
        y = mt[self.index]
        self.index += 1
        y ^= y >> 11
        y ^= (y << 7) & 0x9D2C5680
        y ^= (y << 15) & 0xEFC60000
        y ^= y >> 18
        return y & 0xFFFFFFFF


def _uniform_index(seed, n):
    """std::uniform_int_distribution<int>(0, n - 1) of libstdc++ (Lemire)."""
    eng = _MT19937(seed)
    product = eng() * n
    low = product & 0xFFFFFFFF
    if low < n:
        threshold = (0x100000000 - n) % n
        while low < threshold:
            product = eng() * n
            low = product & 0xFFFFFFFF
    return product >> 32


class _MaxHeap:
    """cut::MinHeap used as a max-heap; sift rules and ties as the original."""
    __slots__ = ("keys", "ids", "perm")

    def __init__(self, keys):
        self.keys, self.ids, self.perm = [], [], []
        for k in keys:
            self.perm.append(len(self.keys))
            self.ids.append(len(self.keys))
            self.keys.append(-k)
            self._move_up(len(self.keys) - 1)

    def _move_up(self, element):
        keys, ids, perm = self.keys, self.ids, self.perm
        v = perm[element]
        kv, iv = keys[v], ids[v]
        while v != 0:
            p = (v - 1) >> 1
            if keys[p] < kv:
                break
            keys[v] = keys[p]
            ids[v] = ids[p]
            perm[ids[v]] = v
            v = p
        keys[v], ids[v] = kv, iv
        perm[iv] = v

    def _move_down(self, element):
        keys, ids, perm = self.keys, self.ids, self.perm
        size = len(keys)
        v = perm[element]
        kv, iv = keys[v], ids[v]
        while True:
            u = (v << 1) + 1
            if u >= size:
                break
            if u < size - 1 and keys[u] > keys[u + 1]:
                u += 1
            if keys[u] > kv:
                break
            keys[v] = keys[u]
            ids[v] = ids[u]
            perm[ids[v]] = v
            v = u
        keys[v], ids[v] = kv, iv
        perm[iv] = v

    def top(self):
        return self.ids[0], -self.keys[0]

    def set_key(self, element, new_key):
        new_key = -new_key
        v = self.perm[element]
        old = self.keys[v]
        if new_key > old:
            self.keys[v] = new_key
            self._move_down(element)
        elif new_key < old:
            self.keys[v] = new_key
            self._move_up(element)


class _VoronoiFPS:
    def __init__(self, adjacency, seed=0):
        self.adj = adjacency
        n = len(adjacency)
        self.n = n
        first = _uniform_index(seed, n)
        self.samples = [first]
        self.is_sample = bytearray(n)
        self.is_sample[first] = 1
        self.part = [0] * n
        self.dist = self._dijkstra(first)
        self._heap = _MaxHeap(self.dist)

    def _dijkstra(self, src):
        adj = self.adj
        dist = [_INF] * self.n
        dist[src] = 0.0
        Q = [(0.0, src)]
        push, pop = heapq.heappush, heapq.heappop
        while Q:
            W, cur = pop(Q)
            if W > dist[cur]:
                continue
            for nb, w in adj[cur]:
                nd = W + w
                if dist[nb] <= nd:
                    continue
                dist[nb] = nd
                push(Q, (nd, nb))
        return dist

    def num_samples(self):
        return len(self.samples)

    def farthest_vertex(self):
        return self._heap.top()

    def add_sample(self, s):
        if self.is_sample[s]:
            return False
        k = len(self.samples)
        dist, part, adj = self.dist, self.part, self.adj
        heap = self._heap
        hkeys, hperm, set_key = heap.keys, heap.perm, heap.set_key
        push, pop = heapq.heappush, heapq.heappop
        dist[s] = 0.0
        part[s] = k
        Q = [(0.0, s)]
        while Q:
            W, cur = pop(Q)
            if W > dist[cur]:
                continue
            if W < -hkeys[hperm[cur]]:
                set_key(cur, W)
            for nb, w in adj[cur]:
                nd = W + w
                if dist[nb] <= nd:
                    continue
                dist[nb] = nd
                push(Q, (nd, nb))
                part[nb] = k
        self.samples.append(s)
        self.is_sample[s] = 1
        return True


# -----------------------------------------------------------------------------
#   Flat union refinement (flatunion.cpp, regiondict.cpp)
# -----------------------------------------------------------------------------

class _KeyCounter:
    def __init__(self, keys, weights):
        if len(keys):
            self.keys, inv = np.unique(keys, return_inverse=True)
            self.vals = np.bincount(inv.reshape(-1), weights=weights,
                                    minlength=len(self.keys)).astype(np.int64)
        else:
            self.keys = np.zeros(0, dtype=np.int64)
            self.vals = np.zeros(0, dtype=np.int64)

    def lookup(self, q):
        if len(self.keys) == 0:
            return np.zeros(len(q), dtype=np.int64)
        idx = np.clip(np.searchsorted(self.keys, q), 0, len(self.keys) - 1)
        return np.where(self.keys[idx] == q, self.vals[idx], 0)


def _sorted3(a, b, c):
    s = np.sort(np.stack([a, b, c], axis=1), axis=1)
    return s[:, 0], s[:, 1], s[:, 2]


def _flat_union_step(fps, F, E_int, V_int):
    """DetermineRegions + ComputeTopologies + FixIssues. Returns the sorted
    list of the new samples."""
    K = np.int64(fps.num_samples())
    P = np.asarray(fps.part, dtype=np.int64)
    D = np.asarray(fps.dist, dtype=np.float64)
    is_sample = np.frombuffer(bytes(fps.is_sample), dtype=np.uint8).astype(bool)
    samples = np.asarray(fps.samples, dtype=np.int64)

    # farthest vertex of each cell (first maximum met visiting the faces)
    fv = F.ravel()
    order = np.lexsort((np.arange(len(fv)), -D[fv], P[fv]))
    fv_sorted = fv[order]
    p_sorted = P[fv_sorted]
    first = np.r_[True, p_sorted[1:] != p_sorted[:-1]]
    farthest = samples.copy()
    cand = fv_sorted[first]
    good = D[cand] > 0.0
    farthest[P[cand[good]]] = cand[good]

    # adjacent cells and the break point of their boundary (face-major order)
    ea = F.ravel()
    eb = F[:, [1, 2, 0]].ravel()
    pa, pb = P[ea], P[eb]
    cross = pa != pb
    ea, eb, pa, pb = ea[cross], eb[cross], pa[cross], pb[cross]
    pair_keys = np.minimum(pa, pb) * K + np.maximum(pa, pb)
    bv = np.where(D[eb] > D[ea], eb, ea)
    if len(pair_keys):
        order = np.lexsort((-D[bv], pair_keys))
        pk_sorted = pair_keys[order]
        first = np.r_[True, pk_sorted[1:] != pk_sorted[:-1]]
        regions2 = pk_sorted[first]
        bound_break = bv[order][first]
    else:
        regions2 = np.zeros(0, dtype=np.int64)
        bound_break = np.zeros(0, dtype=np.int64)

    # triples of cells meeting at a face, with their midpoint candidates
    P0, P1, P2 = P[F[:, 0]], P[F[:, 1]], P[F[:, 2]]
    tri_mask = (P0 != P1) & (P1 != P2) & (P2 != P0)
    Ft = F[tri_mask]
    t0, t1, t2 = _sorted3(P0[tri_mask], P1[tri_mask], P2[tri_mask])
    tri_keys = (t0 * K + t1) * K + t2
    if len(Ft):
        dord = np.argsort(-D[Ft], axis=1, kind="stable")
        vs = np.take_along_axis(Ft, dord, axis=1)
        ns = ~is_sample[vs]
        has = ns.any(axis=1)
        mid = vs[np.arange(len(vs)), np.argmax(ns, axis=1)]
        mid_keys = tri_keys[has]
        mid_verts = mid[has]
        regions3 = np.unique(tri_keys)
    else:
        mid_keys = mid_verts = regions3 = np.zeros(0, dtype=np.int64)

    # Euler characteristic of the regions by inclusion-exclusion
    c1_keys, c1_w, c2_keys, c2_w = [], [], [], []
    pv = P[V_int]
    c1_keys.append(pv)
    c1_w.append(np.ones(len(pv)))
    qa, qb = P[E_int[:, 0]], P[E_int[:, 1]]
    c1_keys.append(qa)
    c1_w.append(-np.ones(len(qa)))
    d = qa != qb
    c1_keys.append(qb[d])
    c1_w.append(-np.ones(int(d.sum())))
    c2_keys.append(np.minimum(qa[d], qb[d]) * K + np.maximum(qa[d], qb[d]))
    c2_w.append(-np.ones(int(d.sum())))
    s0, s1, s2 = _sorted3(P0, P1, P2)
    d01 = s1 != s0
    d12 = s2 != s1
    c1_keys += [s0, s1[d01], s2[d12]]
    c1_w += [np.ones(len(s0)), np.ones(int(d01.sum())), np.ones(int(d12.sum()))]
    all3 = d01 & d12
    two = d01 ^ d12
    c2_keys += [s0[all3] * K + s1[all3], s0[all3] * K + s2[all3], s1[all3] * K + s2[all3]]
    c2_w += [np.ones(int(all3.sum()))] * 3
    c2_keys.append(s0[two] * K + s2[two])
    c2_w.append(np.ones(int(two.sum())))
    c3 = _KeyCounter((s0[all3] * K + s1[all3]) * K + s2[all3], np.ones(int(all3.sum())))
    c1 = np.bincount(np.concatenate(c1_keys), weights=np.concatenate(c1_w),
                     minlength=int(K)).astype(np.int64)
    c2 = _KeyCounter(np.concatenate(c2_keys), np.concatenate(c2_w))

    new_samples = set(farthest[np.nonzero(c1 != 1)[0]].tolist())
    if len(regions2):
        ra, rb = regions2 // K, regions2 % K
        chi2 = c1[ra] + c1[rb] - c2.lookup(regions2)
        new_samples.update(bound_break[chi2 != 1].tolist())
    if len(regions3):
        r0, r1, r2 = regions3 // (K * K), (regions3 // K) % K, regions3 % K
        chi3 = (c1[r0] + c1[r1] + c1[r2]
                - c2.lookup(r0 * K + r1) - c2.lookup(r0 * K + r2) - c2.lookup(r1 * K + r2)
                + c3.lookup(regions3))
        bad3 = regions3[chi3 != 1]
        if len(bad3) and len(mid_keys):
            new_samples.update(mid_verts[np.isin(mid_keys, bad3)].tolist())
    return sorted(v for v in new_samples if not fps.is_sample[v])


# -----------------------------------------------------------------------------
#   Reconstruction (reconstruction.cpp)
# -----------------------------------------------------------------------------

def _mesh_from_voronoi(M, fps):
    samples = np.asarray(fps.samples, dtype=np.int64)
    P = np.asarray(fps.part, dtype=np.int64)
    T = P[M.F]
    m = (T[:, 0] != T[:, 1]) & (T[:, 1] != T[:, 2]) & (T[:, 2] != T[:, 0])
    T, TA = T[m], M.FA[m]
    out = _Mesh(M.V[samples], M.Ri[samples], M.Rw[samples],
                np.zeros((0, 3), dtype=np.int64), TA[:0])
    if len(T) == 0:
        return out
    # rotate so that the smallest index comes first (keeps the orientation);
    # the face rows rotate with their corners
    r = np.argmin(T, axis=1)
    idx = (r[:, None] + np.arange(3)[None, :]) % 3
    T = np.take_along_axis(T, idx, axis=1)
    if TA.ndim == 2 and TA.shape[1] == 3:
        TA = np.take_along_axis(TA, idx, axis=1)
    K = np.int64(len(samples))
    okeys = (T[:, 0] * K + T[:, 1]) * K + T[:, 2]
    s0, s1, s2 = _sorted3(T[:, 0], T[:, 1], T[:, 2])
    ukeys = (s0 * K + s1) * K + s2
    _, first_o, cnt_o = np.unique(okeys, return_index=True, return_counts=True)
    u_of_o = ukeys[first_o]
    order = np.lexsort((-cnt_o, u_of_o))
    us = u_of_o[order]
    keep = np.r_[True, us[1:] != us[:-1]]
    chosen = np.sort(first_o[order[keep]])
    out.F, out.FA = T[chosen], TA[chosen]
    return out


# -----------------------------------------------------------------------------
#   Public entry point
# -----------------------------------------------------------------------------

class RemeshResult:
    __slots__ = ("vertices", "faces", "corner_rows", "recipe_idx", "recipe_w",
                 "num_samples", "iterations")

    def __init__(self, M, num_samples, iterations):
        self.vertices = M.V
        self.faces = M.F
        self.corner_rows = M.FA
        self.recipe_idx = M.Ri
        self.recipe_w = M.Rw
        self.num_samples = num_samples
        self.iterations = iterations


def remesh(vertices, faces, num_samples, *, corner_rows=None, resample=False,
           clean_small_components=True, area_fraction=1e-2,
           isophotic_weight=0.0, max_flat_union_iterations=200, seed=0,
           progress=None):
    """Remesh a triangle mesh with the ReMatching algorithm.

    vertices (n, 3) float, faces (m, 3) int. corner_rows: optional (m, 3)
    int array; each output triangle receives the row of the input triangle
    it comes from, rotated together with its corners. Returns RemeshResult.
    """
    V = np.ascontiguousarray(vertices, dtype=np.float64).reshape(-1, 3)
    F = np.ascontiguousarray(faces, dtype=np.int64).reshape(-1, 3)
    FA = (np.zeros((len(F), 3), dtype=np.int64) if corner_rows is None
          else np.asarray(corner_rows, dtype=np.int64).reshape(len(F), -1))
    nV0 = len(V)
    Ri = np.repeat(np.arange(nV0, dtype=np.int64)[:, None], 3, axis=1)
    Rw = np.zeros((nV0, 3))
    Rw[:, 0] = 1.0
    M = _Mesh(V, Ri, Rw, F, FA)

    def report(x):
        if progress is not None:
            progress(min(max(x, 0.0), 1.0))

    if len(F):
        good = (F[:, 0] != F[:, 1]) & (F[:, 1] != F[:, 2]) & (F[:, 2] != F[:, 0])
        M.take_faces(good)
    M.remove_unreferenced()
    if len(M.F) == 0 or len(M.V) < 3:
        return RemeshResult(M, len(M.V), 0)

    ext = M.V.max(axis=0) - M.V.min(axis=0)
    diag = math.sqrt((ext[0] * ext[0] + ext[1] * ext[1]) + ext[2] * ext[2])
    dist_threshold = 1e-4 * (diag if diag > 0 else 1.0)

    _make_manifold(M)
    report(0.02)
    num_samples = int(max(3, num_samples))
    if resample:
        _resample_mesh(M, _max_edge_length(M.V, M.F, num_samples))
    report(0.05)

    nV = len(M.V)
    ekeys, ecount = np.unique(_face_edge_keys(M.F, nV).ravel(), return_counts=True)
    E = np.stack([ekeys // nV, ekeys % nV], axis=1)
    boundary_edge = ecount == 1
    boundary_vertex = np.zeros(nV, dtype=bool)
    boundary_vertex[E[boundary_edge].ravel()] = True
    E_int = E[~boundary_edge]
    V_int = np.nonzero(~boundary_vertex)[0]

    fps = _VoronoiFPS(_build_adjacency(M.V, M.F, isophotic_weight), seed=seed)
    target = min(num_samples, nV)
    step = max(1, target // 50)
    while fps.num_samples() < target:
        v, d = fps.farthest_vertex()
        if v < 0 or d <= 0.0:
            break
        fps.add_sample(v)
        if fps.num_samples() % step == 0:
            report(0.05 + 0.6 * fps.num_samples() / target)
    report(0.65)

    iterations = 0
    while iterations < max_flat_union_iterations:
        iterations += 1
        new = _flat_union_step(fps, M.F, E_int, V_int)
        if not new:
            break
        for v in new:
            fps.add_sample(v)
        report(0.65 + 0.3 * (1.0 - 1.0 / (1.0 + iterations)))

    out = _mesh_from_voronoi(M, fps)
    _clean_up(out, area_fraction if clean_small_components else 0.0, dist_threshold)
    report(1.0)
    return RemeshResult(out, fps.num_samples(), iterations)
