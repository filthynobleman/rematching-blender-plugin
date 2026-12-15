# SPDX-License-Identifier: MIT
"""
Pure Python implementation of the Diskify cut (fallback of the native
library, native/src/diskify.cpp, which produces bit-identical results).

    "Diskify: a Combinatorial Approach to the Computation of Cut Networks on
    Surfaces", reference implementation: https://github.com/filthynobleman/comb-uv

The input is a polygon mesh. Given triangles, the pipeline is the one of the
reference ``Diskify`` application with the geodesic metric:

    0. non-manifold preprocessing: edges with more than two faces are pre-cut
       (made boundary) and vertices with several face fans are duplicated; if
       the faces around a pre-cut edge stay connected around its endpoint, the
       pre-cut is extended to the next edge of the face at that endpoint, until
       they separate;
    1. manifold mesh topology and face orientation fix (manifoldmesh.cpp);
    2. dual graph, one node per face, weighted by the exact geodesic distance
       between adjacent barycenters (graph.cpp GeodesicDistance for two
       triangles; unfolding about the shared edge otherwise), optionally
       blended with the isophotic distance (angle between face normals);
    3. Voronoi decomposition with farthest point sampling (sampler.cpp);
    4. split every region that is not a topological disk (MakeAllDisks);
    5. cut network (CutToDisk), weighting region boundaries by edge length
       (normalized by the mean edge length) or by the angular metric
       1 / mean(|K| + |H|) of the edge endpoints;
    6. the cut, as igl::cut_mesh: vertices are duplicated where cut edges
       separate their face fans.

The result gives, for every corner of every input face, the id of the output
vertex it belongs to; output_source maps output vertices to input vertices.
"""

import heapq
import math

import numpy as np

try:
    from .core_py import _uniform_index, _MaxHeap
except ImportError:                      # imported as a plain module (tests)
    from core_py import _uniform_index, _MaxHeap

__all__ = ["diskify", "DiskifyResult", "CUT_LENGTH", "CUT_ANGULAR"]

_INF = math.inf
_TIE_BREAK = 1e-6
CUT_LENGTH = 0
CUT_ANGULAR = 1


def _seqsum(values):
    s = 0.0
    for i, v in enumerate(values):
        s = v if i == 0 else s + v
    return s


def _sub(a, b):
    return [a[0] - b[0], a[1] - b[1], a[2] - b[2]]


def _cross(a, b):
    return [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]]


def _dot(a, b):
    return (a[0] * b[0] + a[1] * b[1]) + a[2] * b[2]


def _norm(a):
    return math.sqrt((a[0] * a[0] + a[1] * a[1]) + a[2] * a[2])


def _corner_angle(x, y, z):
    """igl::internal_angles: angle at y of the triangle (x, y, z)."""
    v1 = _sub(x, y)
    v2 = _sub(z, y)
    n1, n2 = _norm(v1), _norm(v2)
    u1 = [v1[0] / n1, v1[1] / n1, v1[2] / n1]
    u2 = [v2[0] / n2, v2[1] / n2, v2[2] / n2]
    return 2.0 * math.atan(_norm(_sub(u1, u2)) / _norm([u1[0] + u2[0], u1[1] + u2[1], u1[2] + u2[2]]))


def _angle(n1, n2):
    return math.atan2(_norm(_cross(n1, n2)), _dot(n1, n2))


def _key(a, b):
    return (a, b) if a < b else (b, a)


def _slot_order(n):
    """Order in which the reference visits the edges of a triangle
    (opposite vertex 0, 1, 2 = edges 1, 2, 0), extended to polygons."""
    return [(1 + m) % n for m in range(n)]


class _UnionFind:
    def __init__(self, n):
        self.p = list(range(n))

    def find(self, x):
        p = self.p
        r = x
        while p[r] != r:
            r = p[r]
        while p[x] != r:
            p[x], x = r, p[x]
        return r

    def union(self, a, b):
        a, b = self.find(a), self.find(b)
        if a != b:
            if a < b:
                self.p[b] = a
            else:
                self.p[a] = b


def _fan_ids(F, offsets, n_vertices, blocked):
    """Group corners (offsets[f] + s) into fans, connected across edges with
    exactly two incident face sides that are not in `blocked`. The fan with
    the smallest corner keeps the vertex index, the others are appended.
    Returns (corner -> new vertex, new vertex -> old vertex)."""
    n_corners = offsets[-1]
    uf = _UnionFind(n_corners)
    sides = {}
    for f, t in enumerate(F):
        n = len(t)
        for s in range(n):
            sides.setdefault(_key(t[s], t[(s + 1) % n]), []).append((f, s))
    corner_vertex_old = [0] * n_corners
    for f, t in enumerate(F):
        for s, v in enumerate(t):
            corner_vertex_old[offsets[f] + s] = v
    for key, hs in sides.items():
        if len(hs) != 2 or key in blocked:
            continue
        (f1, s1), (f2, s2) = hs
        n1, n2 = len(F[f1]), len(F[f2])
        c1 = (offsets[f1] + s1, offsets[f1] + (s1 + 1) % n1)
        c2 = (offsets[f2] + s2, offsets[f2] + (s2 + 1) % n2)
        for x in c1:
            for y in c2:
                if corner_vertex_old[x] == corner_vertex_old[y]:
                    uf.union(x, y)
    root = [uf.find(c) for c in range(n_corners)]
    fans = sorted({(corner_vertex_old[c], root[c]) for c in range(n_corners)})
    index, source = {}, list(range(n_vertices))
    prev = None
    for v, r in fans:
        if v != prev:
            index[(v, r)] = v
            prev = v
        else:
            index[(v, r)] = len(source)
            source.append(v)
    return [index[(corner_vertex_old[c], root[c])] for c in range(n_corners)], source


def _offsets(F):
    off = [0]
    for t in F:
        off.append(off[-1] + len(t))
    return off


# -----------------------------------------------------------------------------
#   Manifold mesh (manifoldmesh.cpp, mesh.cpp), generalized to polygons
# -----------------------------------------------------------------------------

class _ManifoldMesh:
    """Face f has slots s = edges (F[f][s], F[f][s+1])."""

    def __init__(self, V, F):
        self.V = V
        self.F = [list(t) for t in F]
        nF = len(F)
        emap = {}
        self.T2E = []
        for t in self.F:
            n = len(t)
            row = []
            for s in range(n):
                k = _key(t[s], t[(s + 1) % n])
                e = emap.get(k)
                if e is None:
                    e = len(emap)
                    emap[k] = e
                row.append(e)
            self.T2E.append(row)
        self.E = [None] * len(emap)
        for k, e in emap.items():
            self.E[e] = k
        self.EL = [_norm(_sub(V[a], V[b])) for a, b in self.E]
        self.E2T = [[-1, -1] for _ in range(len(self.E))]
        for f in range(nF):
            for e in self.T2E[f]:
                if self.E2T[e][0] == -1:
                    self.E2T[e][0] = f
                else:
                    self.E2T[e][1] = f
        self.T2T = []
        for f in range(nF):
            row = []
            for e in self.T2E[f]:
                t = self.E2T[e][0]
                if t == f:
                    t = self.E2T[e][1]
                row.append(t)
            self.T2T.append(row)
        self.NF, self.A, self.B = [], [], []
        for t in self.F:
            n = len(t)
            p0 = V[t[0]]
            nrm = None
            for k in range(1, n - 1):
                c = _cross(_sub(V[t[k]], p0), _sub(V[t[k + 1]], p0))
                nrm = c if nrm is None else [nrm[0] + c[0], nrm[1] + c[1], nrm[2] + c[2]]
            r = _norm(nrm)
            self.NF.append([0.0, 0.0, 0.0] if r == 0 else [nrm[0] / r, nrm[1] / r, nrm[2] / r])
            if n == 3:
                self.A.append([_corner_angle(V[t[(k + 2) % 3]], V[t[k]], V[t[(k + 1) % 3]])
                               for k in range(3)])
            else:
                self.A.append(None)
            b = list(V[t[0]])
            for k in range(1, n):
                p = V[t[k]]
                b = [b[0] + p[0], b[1] + p[1], b[2] + p[2]]
            self.B.append([b[0] / n, b[1] / n, b[2] / n])

    def flip(self, f):
        t = self.F[f]
        n = len(t)
        if n == 3:                          # as dfy::ManifoldMesh::FlipTriangle
            t[0], t[1] = t[1], t[0]
            self.A[f][0], self.A[f][1] = self.A[f][1], self.A[f][0]
            for row in (self.T2E[f], self.T2T[f]):
                row[1], row[2] = row[2], row[1]
        else:                               # reverse the polygon, keeping t[0]
            self.F[f] = [t[(n - i) % n] for i in range(n)]
            for name in ("T2E", "T2T"):
                old = getattr(self, name)[f]
                getattr(self, name)[f] = [old[(n - 1 - i) % n] for i in range(n)]
        nf = self.NF[f]
        self.NF[f] = [-nf[0], -nf[1], -nf[2]]

    def fix_face_orientation(self):
        nF = len(self.F)
        if nF == 0:
            return
        fixed = [False] * nF
        Q = [0]
        qi = 0
        while qi < len(Q):
            cur = Q[qi]
            qi += 1
            if fixed[cur]:
                continue
            fixed[cur] = True
            n = len(self.F[cur])
            order = _slot_order(n)
            flags = []
            for s in order:
                nxt = self.T2T[cur][s]
                if nxt < 0:
                    continue
                tc = self.F[cur]
                cur_e = (tc[s], tc[(s + 1) % n])
                tn = self.F[nxt]
                m = len(tn)
                nxt_e = None
                for k in _slot_order(m):
                    if self.T2T[nxt][k] == cur:
                        nxt_e = (tn[k], tn[(k + 1) % m])
                if cur_e == nxt_e:
                    flags.append(s)
                Q.append(nxt)
            for s in flags:
                self.flip(self.T2T[cur][s])
        center = [0.0, 0.0, 0.0]
        for b in self.B:
            center = [center[0] + b[0], center[1] + b[1], center[2] + b[2]]
        center = [c / nF for c in center]
        s = 0
        for b, nf in zip(self.B, self.NF):
            s += 1 if _dot(_sub(b, center), nf) < 0 else -1
        if s < 0:
            return
        for f in range(nF):
            self.flip(f)

    def euler(self):
        nv = len({v for t in self.F for v in t})
        return nv - len(self.E) + len(self.F)

    def _shared_slot(self, i, j):
        s_found = None
        for s in _slot_order(len(self.F[i])):
            if self.T2T[i][s] == j:
                s_found = s
        return s_found

    def geodesic_distance(self, i, j):
        """Exact distance between the barycenters of two adjacent faces on
        their unfolding (graph.cpp GeodesicDistance for two triangles)."""
        si = self._shared_slot(i, j)
        sj = self._shared_slot(j, i)
        ti, tj = self.F[i], self.F[j]
        if len(ti) == 3 and len(tj) == 3:
            theta = self.A[i][si] + self.A[j][(sj + 1) % 3]
            a = self.EL[self.T2E[i][(si + 2) % 3]]
            b = self.EL[self.T2E[j][(sj + 1) % 3]]
            x = a * a + b * b - 2 * a * b * math.cos(theta)
            if x < 0 or x != x:
                return _norm(_sub(self.B[i], self.B[j]))
            return math.sqrt(x) / 3.0
        V = self.V
        P = V[ti[si]]
        e = _sub(V[ti[(si + 1) % len(ti)]], P)
        le = _norm(e)
        if not le > 0:
            return _norm(_sub(self.B[i], self.B[j]))
        u = [e[0] / le, e[1] / le, e[2] / le]
        xy = []
        for b in (self.B[i], self.B[j]):
            d = _sub(b, P)
            x = _dot(d, u)
            xy.append((x, _norm([d[0] - x * u[0], d[1] - x * u[1], d[2] - x * u[2]])))
        dx = xy[0][0] - xy[1][0]
        dy = xy[0][1] + xy[1][1]
        return math.sqrt(dx * dx + dy * dy)

    def angular_weights(self):
        """1 / (0.5 (c(v1) + c(v2))) with c = |gaussian| + |mean| curvature
        (igl::gaussian_curvature, cotmatrix, Voronoi massmatrix, area weighted
        normals), on the fan triangulation of the faces; 0 on boundary edges."""
        V = self.V
        nV = len(V)
        K = [2.0 * math.pi] * nV
        LV = [[0.0, 0.0, 0.0] for _ in range(nV)]
        mass = [0.0] * nV
        N = [[0.0, 0.0, 0.0] for _ in range(nV)]
        for t in self.F:
            for k in range(1, len(t) - 1):
                tri = (t[0], t[k], t[k + 1])
                P = [V[v] for v in tri]
                for c in range(3):
                    K[tri[c]] -= _corner_angle(P[(c + 2) % 3], P[c], P[(c + 1) % 3])
                l2 = [_dot(_sub(P[1], P[2]), _sub(P[1], P[2])),
                      _dot(_sub(P[2], P[0]), _sub(P[2], P[0])),
                      _dot(_sub(P[0], P[1]), _sub(P[0], P[1]))]
                ll = [math.sqrt(x) for x in l2]
                a, b, c = sorted(ll, reverse=True)
                arg = (a + (b + c)) * (c - (a - b)) * (c + (a - b)) * (a + (b - c))
                dbl = 2.0 * 0.25 * math.sqrt(arg) if arg >= 0 else 0.0
                fn = _cross(_sub(P[1], P[0]), _sub(P[2], P[0]))
                fa = _norm(fn)
                if fa > 0:
                    for v in tri:
                        N[v] = [N[v][0] + fa * (fn[0] / fa), N[v][1] + fa * (fn[1] / fa),
                                N[v][2] + fa * (fn[2] / fa)]
                if not dbl > 0:
                    continue
                for e in range(3):
                    C = (l2[(e + 1) % 3] + l2[(e + 2) % 3] - l2[e]) / dbl / 4.0
                    s, d = tri[(e + 1) % 3], tri[(e + 2) % 3]
                    ds = _sub(V[d], V[s])
                    LV[s] = [LV[s][0] + C * ds[0], LV[s][1] + C * ds[1], LV[s][2] + C * ds[2]]
                    LV[d] = [LV[d][0] - C * ds[0], LV[d][1] - C * ds[1], LV[d][2] - C * ds[2]]
                cos = [(ll[2] * ll[2] + ll[1] * ll[1] - ll[0] * ll[0]) / (ll[1] * ll[2] * 2.0),
                       (ll[0] * ll[0] + ll[2] * ll[2] - ll[1] * ll[1]) / (ll[2] * ll[0] * 2.0),
                       (ll[1] * ll[1] + ll[0] * ll[0] - ll[2] * ll[2]) / (ll[0] * ll[1] * 2.0)]
                bary = [cos[q] * ll[q] for q in range(3)]
                bs = (bary[0] + bary[1]) + bary[2]
                part = [bary[q] / bs * dbl * 0.5 for q in range(3)]
                quads = [(part[1] + part[2]) * 0.5, (part[2] + part[0]) * 0.5, (part[0] + part[1]) * 0.5]
                for q in range(3):
                    if cos[q] < 0:
                        quads = [0.125 * dbl] * 3
                        quads[q] = 0.25 * dbl
                for q in range(3):
                    mass[tri[q]] += quads[q]
        curv = []
        for v in range(nV):
            ln = _norm(N[v])
            nv = [N[v][0] / ln, N[v][1] / ln, N[v][2] / ln] if ln > 0 else [0.0, 0.0, 0.0]
            if mass[v] > 0:
                hn = [-LV[v][0] / mass[v], -LV[v][1] / mass[v], -LV[v][2] / mass[v]]
                H = _dot(hn, nv)
            else:
                H = 0.0
            curv.append(abs(K[v]) + abs(H))
        w = []
        for e, (a, b) in enumerate(self.E):
            if self.E2T[e][1] == -1:
                w.append(0.0)
                continue
            den = 0.5 * (curv[a] + curv[b])
            w.append(1.0 / den if den != 0 else _INF)
        return w


# -----------------------------------------------------------------------------
#   Graphs (graph.cpp)
# -----------------------------------------------------------------------------

class _Graph:
    def __init__(self, n, adj):
        self.n = n
        self.adj = adj

    @staticmethod
    def from_edges(edges, weights, n=None):
        m = {}
        nn = 0
        for (a, b), w in zip(edges, weights):
            if a == b:
                nn = max(nn, a + 1)
                continue
            m.setdefault((a, b), w)
            m.setdefault((b, a), w)
            nn = max(nn, a + 1, b + 1)
        if n is not None:
            nn = n
        adj = [[] for _ in range(nn)]
        for (a, b) in sorted(m):
            adj[a].append((b, m[(a, b)]))
        return _Graph(nn, adj)

    def components(self):
        cc = [-1] * self.n
        cur = 0
        for root in range(self.n):
            if cc[root] >= 0:
                continue
            Q = [root]
            qi = 0
            while qi < len(Q):
                x = Q[qi]
                qi += 1
                if cc[x] >= 0:
                    continue
                cc[x] = cur
                for y, _ in self.adj[x]:
                    Q.append(y)
            cur += 1
        return cc

    def subgraph(self, nodes):
        inv = {v: i for i, v in enumerate(nodes)}
        return _Graph(len(nodes), [[(inv[u], w) for u, w in self.adj[v] if u in inv] for v in nodes])

    def max_span_tree(self):
        mst = []
        if self.n == 0:
            return mst
        visited = [False] * self.n
        Q = [(-0.0, 0, 1)]                 # (-w, -node, -parent), parent -1
        while Q:
            _, nnode, npar = heapq.heappop(Q)
            node, parent = -nnode, -npar
            if visited[node]:
                continue
            visited[node] = True
            if parent != -1:
                mst.append((node, parent))
            for i, wi in self.adj[node]:
                heapq.heappush(Q, (-wi, -i, -node))
        return mst


class _Sampler:
    def __init__(self, G, seed=0):
        self.G = G
        first = _uniform_index(seed, G.n)
        self.samples = [first]
        self.part = [0] * G.n
        self.dist = self._dijkstra(first)
        self.dist[first] = -1.0
        self.heap = _MaxHeap(self.dist)

    def _dijkstra(self, src):
        adj = self.G.adj
        dist = [_INF] * self.G.n
        dist[src] = 0.0
        Q = [(0.0, src)]
        while Q:
            W, cur = heapq.heappop(Q)
            if W > dist[cur]:
                continue
            for nb, w in adj[cur]:
                nd = W + w
                if dist[nb] <= nd:
                    continue
                dist[nb] = nd
                heapq.heappush(Q, (nd, nb))
        return dist

    def farthest(self):
        return self.heap.top()[0]

    def add_sample(self, s):
        k = len(self.samples)
        dist, part, adj, heap = self.dist, self.part, self.G.adj, self.heap
        dist[s] = -1.0
        part[s] = k
        Q = [(-1.0, s)]
        while Q:
            W, cur = heapq.heappop(Q)
            if W > dist[cur]:
                continue
            if W < -heap.keys[heap.perm[cur]]:
                heap.set_key(cur, W)
            W = max(0.0, W)
            for nb, w in adj[cur]:
                nd = W + w
                if dist[nb] <= nd:
                    continue
                dist[nb] = nd
                heapq.heappush(Q, (nd, nb))
                part[nb] = k
        self.samples.append(s)


# -----------------------------------------------------------------------------
#   Regions (region.cpp, segmentation.cpp)
# -----------------------------------------------------------------------------

def _region_sets(M, faces):
    verts, edges = set(), set()
    for f in faces:
        verts.update(M.F[f])
        edges.update(M.T2E[f])
    return verts, edges


def _make_all_disks(M, G, parts, sub_samples, max_passes=100000):
    nF = len(M.F)
    regions = [[] for _ in range(max(parts) + 1)] if nF else []
    for f in range(nF):
        regions[parts[f]].append(f)
    for _ in range(max_passes):
        changes = False
        new_parts = list(parts)
        rid = 0
        while rid < len(regions):
            faces = regions[rid]
            vs, es = _region_sets(M, faces)
            if len(vs) + len(faces) - len(es) == 1:
                rid += 1
                continue
            changes = True
            SG = G.subgraph(faces)
            cc = SG.components()
            ncc = max(cc) + 1 if cc else 0
            n_regs = len(regions)
            if ncc > 1:
                for i, f in enumerate(faces):
                    new_parts[f] = rid if cc[i] == 0 else n_regs + cc[i] - 1
                n_new = ncc - 1
            else:
                S = _Sampler(SG)
                while len(S.samples) < min(sub_samples, SG.n):
                    S.add_sample(S.farthest())
                for i, f in enumerate(faces):
                    p = S.part[i]
                    new_parts[f] = rid if p == 0 else n_regs + p - 1
                n_new = len(S.samples) - 1
            regions.extend([] for _ in range(n_new))
            regions[rid] = []
            for f in faces:
                regions[new_parts[f]].append(f)
            rid += 1
        parts = new_parts
        if not changes:
            break
    return regions


def _cut_to_disk(M, regions, edge_weights):
    nE = len(M.E)
    rverts, redges, vreg = [], [], {}
    for r, faces in enumerate(regions):
        vs, es = _region_sets(M, faces)
        rverts.append(vs)
        redges.append(es)
        for v in vs:
            vreg.setdefault(v, []).append(r)
    pairs = set()
    for rs in vreg.values():
        for a in range(len(rs)):
            for b in range(a + 1, len(rs)):
                pairs.add(_key(rs[a], rs[b]))
    ecut = [0] * nE
    edge_cut, reg_edges, weights = [], [], []
    for i, j in sorted(pairs):
        vij = rverts[i] & rverts[j]
        eij = sorted(redges[i] & redges[j])
        chi = len(vij) - len(eij)
        if chi == 0:
            continue
        for e in eij:
            ecut[e] = 2
        if chi == 1:
            reg_edges.append((i, j))
            weights.append(_seqsum([edge_weights[e] for e in eij]))
            for e in eij:
                ecut[e] = 1
            continue
        v2e = {}
        for k, e in enumerate(eij):
            for v in M.E[e]:
                slot = v2e.setdefault(v, [-1, -1])
                if slot[0] == -1:
                    slot[0] = k
                else:
                    slot[1] = k
        e2e = [tuple(v2e[v]) for v in sorted(v2e) if v2e[v][0] != -1 and v2e[v][1] != -1]
        if not e2e:
            edge_cut.extend(eij)
            continue
        ecc = _Graph.from_edges(e2e, [1.0] * len(e2e)).components()
        chains = [[] for _ in range(max(chi, max(ecc) + 1))]
        for k in range(len(ecc)):
            chains[ecc[k]].append(eij[k])
        lens = [_seqsum([edge_weights[e] for e in ch]) for ch in chains]
        best, best_len = 0, lens[0]
        for k in range(len(chains)):
            if lens[k] <= best_len:
                continue
            best, best_len = k, lens[k]
        reg_edges.append((i, j))
        weights.append(best_len)
        for e in chains[best]:
            ecut[e] = 1
    for a, b in _Graph.from_edges(reg_edges, weights).max_span_tree():
        for e in redges[a] & redges[b]:
            ecut[e] -= 1
    edge_cut.extend(e for e in range(nE) if ecut[e] > 0)
    return sorted(set(edge_cut))


def _open_closed_spheres(M, cut_edges):
    """Safeguard (not in the reference): a closed genus 0 part with no cut
    edge (two disk regions glued along one loop, skipped by CutToDisk) gets a
    slit along the first two edges of its first face."""
    nF = len(M.F)
    comp = [-1] * nF
    is_cut = [False] * len(M.E)
    for e in cut_edges:
        is_cut[e] = True
    extra = []
    for root in range(nF):
        if comp[root] >= 0:
            continue
        comp[root] = root
        Q = [root]
        qi = 0
        while qi < len(Q):
            f = Q[qi]
            qi += 1
            for g in M.T2T[f]:
                if g >= 0 and comp[g] < 0:
                    comp[g] = root
                    Q.append(g)
        verts, edges = _region_sets(M, Q)
        if len(verts) - len(edges) + len(Q) != 2:
            continue
        if any(M.E2T[e][1] == -1 or is_cut[e] for e in edges):
            continue
        extra += [M.T2E[root][0], M.T2E[root][1]]
    return sorted(set(cut_edges) | set(extra))


# -----------------------------------------------------------------------------
#   Public entry point
# -----------------------------------------------------------------------------

class DiskifyResult:
    __slots__ = ("corner_ids", "output_source", "num_regions", "num_cut_edges", "was_disk")


def _as_polygons(faces, face_sizes):
    if face_sizes is None:
        F = np.asarray(faces, dtype=np.int64).reshape(-1, 3).tolist()
    else:
        flat = np.asarray(faces, dtype=np.int64).ravel().tolist()
        sizes = np.asarray(face_sizes, dtype=np.int64).ravel().tolist()
        F, o = [], 0
        for n in sizes:
            F.append(flat[o:o + n])
            o += n
        if o != len(flat):
            raise ValueError("face sizes do not match the face vertex list")
    return F


def diskify(vertices, faces, face_sizes=None, num_samples=5, sub_samples=5,
            isophotic_weight=0.0, cut_metric=CUT_LENGTH, seed=0, progress=None):
    """Cut a polygon mesh into topological disks with the Diskify algorithm.

    vertices (n, 3); faces: (m, 3) triangles, or a flat list of face vertices
    with face_sizes giving the number of vertices of every face. cut_metric:
    CUT_LENGTH or CUT_ANGULAR. Returns DiskifyResult: corner_ids (one per input
    corner, in input order) and output_source (input vertex of every output
    vertex)."""
    V = np.ascontiguousarray(vertices, dtype=np.float64).reshape(-1, 3)
    nV = len(V)
    Fin = _as_polygons(faces, face_sizes)
    for t in Fin:
        for v in t:
            if v < 0 or v >= nV:
                raise ValueError("face index out of range")
    res = DiskifyResult()
    res.num_regions = 0
    res.num_cut_edges = 0
    res.was_disk = False

    def report(x):
        if progress is not None:
            progress(min(max(x, 0.0), 1.0))

    Vl = V.tolist()
    valid = [len(t) >= 3 and len(set(t)) == len(t) for t in Fin]
    Fv = [t for t, ok in zip(Fin, valid) if ok]
    off = _offsets(Fv)

    # 0. non-manifold preprocessing -------------------------------------------
    counts = {}
    for t in Fv:
        n = len(t)
        for s in range(n):
            k = _key(t[s], t[(s + 1) % n])
            counts[k] = counts.get(k, 0) + 1
    precut = {k for k, c in counts.items() if c > 2}
    while True:
        cv, source = _fan_ids(Fv, off, nV, precut)
        uses = {}
        for f, t in enumerate(Fv):
            n = len(t)
            for s in range(n):
                k = _key(t[s], t[(s + 1) % n])
                if k in precut:
                    mk = _key(cv[off[f] + s], cv[off[f] + (s + 1) % n])
                    uses.setdefault((k, mk), []).append((f, s))
        shared = sorted(km for km, u in uses.items() if len(u) > 1)
        if not shared:
            break
        # extend the pre-cut to the next edge of the extra faces at the
        # smaller endpoint, then recompute the fans
        k, _ = shared[0]
        for f, s in uses[shared[0]][1:]:
            t = Fv[f]
            n = len(t)
            if t[s] == k[0]:
                precut.add(_key(t[(s - 1) % n], t[s]))
            else:
                precut.add(_key(t[(s + 1) % n], t[(s + 2) % n]))
    MF = [[cv[off[f] + s] for s in range(len(t))] for f, t in enumerate(Fv)]
    MV = [Vl[s] for s in source]
    report(0.05)

    # 1. manifold mesh ---------------------------------------------------------
    M = _ManifoldMesh(MV, MF)
    M.fix_face_orientation()
    cut_edges = []
    if MF and M.euler() == 1:
        res.was_disk = True
    elif MF:
        # 2. dual graph ---------------------------------------------------------
        nT = len(MF)
        dual = sorted({_key(i, t) for i in range(nT) for t in M.T2T[i] if t >= 0})
        w = [M.geodesic_distance(i, j) for i, j in dual]
        t = float(min(max(isophotic_weight, 0.0), 1.0))
        if t > 0.0 and w:
            mean = _seqsum(w) / len(w)
            iso = [_angle(M.NF[i], M.NF[j]) for i, j in dual]
            rel = [x / mean if mean > 0.0 else x for x in w]
            if t >= 1.0:
                w = [a + _TIE_BREAK * r for a, r in zip(iso, rel)]
            else:
                w = [(1.0 - t) * r + t * a for a, r in zip(iso, rel)]
        G = _Graph.from_edges(dual, w, n=nT)
        report(0.15)

        # 3. Voronoi decomposition ----------------------------------------------
        S = _Sampler(G, seed)
        target = min(max(2, int(num_samples)), G.n)
        while len(S.samples) < target:
            S.add_sample(S.farthest())
        report(0.3)

        # 4. disks ------------------------------------------------------------------
        regions = _make_all_disks(M, G, S.part, max(2, int(sub_samples)))
        res.num_regions = len(regions)
        report(0.7)

        # 5. cut network ------------------------------------------------------------
        if cut_metric == CUT_ANGULAR:
            ew = M.angular_weights()
        else:
            mean_len = _seqsum(M.EL) / len(M.EL) if M.EL else 1.0
            ew = [x / mean_len if mean_len > 0 else x for x in M.EL]
        cut_edges = _open_closed_spheres(M, _cut_to_disk(M, regions, ew))
    res.num_cut_edges = len(cut_edges)

    # 6. the cut ---------------------------------------------------------------
    cut_keys = {M.E[e] for e in cut_edges}
    cv2, out_src = _fan_ids(MF, off, len(source), cut_keys)
    out_source = [source[v] for v in out_src]
    corner_ids = []
    extra = {}
    k = 0
    for f, t in enumerate(Fin):
        if valid[f]:
            corner_ids.extend(cv2[off[k]: off[k + 1]])
            k += 1
        else:
            for v in t:
                if v not in extra:
                    extra[v] = len(out_source)
                    out_source.append(v)
                corner_ids.append(extra[v])
    res.corner_ids = np.asarray(corner_ids, dtype=np.int64)
    res.output_source = np.asarray(out_source, dtype=np.int64)
    report(1.0)
    return res
