// SPDX-License-Identifier: MIT
//
// Native implementation of the Diskify cut.
//
//   "Diskify: a Combinatorial Approach to the Computation of Cut Networks on
//   Surfaces", reference implementation: https://github.com/filthynobleman/comb-uv
//
// This file mirrors addon/rematching_remesh/diskify_py.py step by step (same
// orderings, tie rules and floating point evaluation order), so that both
// produce bit-identical results. Everything the reference code takes from
// Eigen and libigl is re-implemented with the C++17 standard library. The
// reference works on triangles; here faces can be polygons (for triangles the
// computation is the reference one).

#include "diskify.hpp"

#include <algorithm>
#include <array>
#include <cmath>
#include <iterator>
#include <limits>
#include <map>
#include <numeric>
#include <queue>
#include <set>
#include <stdexcept>
#include <utility>
#include <vector>

#include "common.hpp"

namespace rm {

namespace {

using i64 = int64_t;
using Face = std::vector<i64>;
using Key = std::pair<i64, i64>;
using V3 = std::array<double, 3>;
constexpr double kInf = std::numeric_limits<double>::infinity();
constexpr double kTieBreak = 1e-6;
constexpr double kPi = 3.14159265358979323846;

inline Key make_key(i64 a, i64 b) { return a < b ? Key{a, b} : Key{b, a}; }
inline V3 sub(const V3 &a, const V3 &b) { return {a[0] - b[0], a[1] - b[1], a[2] - b[2]}; }
inline V3 cross(const V3 &a, const V3 &b) {
    return {a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]};
}
inline double dot(const V3 &a, const V3 &b) { return (a[0] * b[0] + a[1] * b[1]) + a[2] * b[2]; }
inline double norm(const V3 &a) { return std::sqrt((a[0] * a[0] + a[1] * a[1]) + a[2] * a[2]); }

double seqsum(const std::vector<double> &x) {
    double s = 0.0;
    for (size_t i = 0; i < x.size(); ++i) s = (i == 0) ? x[0] : s + x[i];
    return s;
}

double corner_angle(const V3 &x, const V3 &y, const V3 &z) {     // igl::internal_angles
    const V3 v1 = sub(x, y), v2 = sub(z, y);
    const double n1 = norm(v1), n2 = norm(v2);
    const V3 u1 = {v1[0] / n1, v1[1] / n1, v1[2] / n1};
    const V3 u2 = {v2[0] / n2, v2[1] / n2, v2[2] / n2};
    const V3 s = {u1[0] + u2[0], u1[1] + u2[1], u1[2] + u2[2]};
    return 2.0 * std::atan(norm(sub(u1, u2)) / norm(s));
}

double angle_between(const V3 &a, const V3 &b) { return std::atan2(norm(cross(a, b)), dot(a, b)); }

// Order in which the reference visits the edges of a triangle (opposite
// vertex 0, 1, 2 = slots 1, 2, 0), extended to polygons.
inline int slot_at(int m, int n) { return (1 + m) % n; }

struct UnionFind {
    std::vector<i64> p;
    explicit UnionFind(i64 n) : p(static_cast<size_t>(n)) { std::iota(p.begin(), p.end(), i64(0)); }
    i64 find(i64 x) {
        i64 r = x;
        while (p[r] != r) r = p[r];
        while (p[x] != r) { const i64 nx = p[x]; p[x] = r; x = nx; }
        return r;
    }
    void unite(i64 a, i64 b) {
        a = find(a); b = find(b);
        if (a == b) return;
        if (a < b) p[b] = a; else p[a] = b;
    }
};

std::vector<i64> offsets_of(const std::vector<Face> &F) {
    std::vector<i64> off(F.size() + 1, 0);
    for (size_t f = 0; f < F.size(); ++f) off[f + 1] = off[f] + static_cast<i64>(F[f].size());
    return off;
}

// Fans of corners (off[f] + s) connected across edges with exactly two face
// sides that are not blocked. The fan with the smallest corner keeps the
// vertex index, the others are appended.
void fan_ids(const std::vector<Face> &F, const std::vector<i64> &off, i64 n_vertices,
             const std::set<Key> &blocked, std::vector<i64> &corner_vertex, std::vector<i64> &source) {
    const i64 n_corners = off.back();
    struct H { Key key; i64 f; i64 s; };
    std::vector<H> hs;
    hs.reserve(static_cast<size_t>(n_corners));
    std::vector<i64> cvold(static_cast<size_t>(n_corners));
    for (size_t f = 0; f < F.size(); ++f) {
        const i64 n = static_cast<i64>(F[f].size());
        for (i64 s = 0; s < n; ++s) {
            hs.push_back({make_key(F[f][s], F[f][(s + 1) % n]), static_cast<i64>(f), s});
            cvold[off[f] + s] = F[f][s];
        }
    }
    std::stable_sort(hs.begin(), hs.end(), [](const H &a, const H &b) { return a.key < b.key; });
    UnionFind uf(n_corners);
    for (size_t s = 0; s < hs.size();) {
        size_t e = s;
        while (e < hs.size() && hs[e].key == hs[s].key) ++e;
        if (e - s == 2 && blocked.count(hs[s].key) == 0) {
            const H &h1 = hs[s], &h2 = hs[s + 1];
            const i64 n1 = static_cast<i64>(F[h1.f].size()), n2 = static_cast<i64>(F[h2.f].size());
            const i64 c1[2] = {off[h1.f] + h1.s, off[h1.f] + (h1.s + 1) % n1};
            const i64 c2[2] = {off[h2.f] + h2.s, off[h2.f] + (h2.s + 1) % n2};
            for (i64 x : c1)
                for (i64 y : c2)
                    if (cvold[x] == cvold[y]) uf.unite(x, y);
        }
        s = e;
    }
    std::vector<Key> fans(static_cast<size_t>(n_corners));
    for (i64 c = 0; c < n_corners; ++c) fans[c] = {cvold[c], uf.find(c)};
    std::vector<Key> sorted_fans(fans);
    std::sort(sorted_fans.begin(), sorted_fans.end());
    sorted_fans.erase(std::unique(sorted_fans.begin(), sorted_fans.end()), sorted_fans.end());
    std::map<Key, i64> index;
    source.resize(static_cast<size_t>(n_vertices));
    std::iota(source.begin(), source.end(), i64(0));
    for (size_t u = 0; u < sorted_fans.size(); ++u) {
        if (u == 0 || sorted_fans[u].first != sorted_fans[u - 1].first) index[sorted_fans[u]] = sorted_fans[u].first;
        else { index[sorted_fans[u]] = static_cast<i64>(source.size()); source.push_back(sorted_fans[u].first); }
    }
    corner_vertex.resize(static_cast<size_t>(n_corners));
    for (i64 c = 0; c < n_corners; ++c) corner_vertex[c] = index[fans[c]];
}

// -----------------------------------------------------------------------------
//   Manifold mesh (manifoldmesh.cpp, mesh.cpp), generalized to polygons
// -----------------------------------------------------------------------------

struct ManifoldMesh {
    std::vector<V3> V;
    std::vector<Face> F;                     // slot s = edge (F[f][s], F[f][s+1])
    std::vector<Key> E;
    std::vector<double> EL;
    std::vector<std::vector<i64>> T2E, T2T;
    std::vector<std::array<i64, 2>> E2T;
    std::vector<V3> NF, B;
    std::vector<V3> A;                       // corner angles (triangles only)

    ManifoldMesh(const std::vector<V3> &verts, const std::vector<Face> &faces) : V(verts), F(faces) {
        const size_t nF = F.size();
        std::map<Key, i64> emap;
        T2E.resize(nF);
        for (size_t f = 0; f < nF; ++f) {
            const i64 n = static_cast<i64>(F[f].size());
            for (i64 s = 0; s < n; ++s) {
                const Key k = make_key(F[f][s], F[f][(s + 1) % n]);
                auto it = emap.find(k);
                i64 e;
                if (it == emap.end()) { e = static_cast<i64>(emap.size()); emap.emplace(k, e); }
                else e = it->second;
                T2E[f].push_back(e);
            }
        }
        E.resize(emap.size());
        for (const auto &kv : emap) E[kv.second] = kv.first;
        EL.resize(E.size());
        for (size_t e = 0; e < E.size(); ++e) EL[e] = norm(sub(V[E[e].first], V[E[e].second]));
        E2T.assign(E.size(), std::array<i64, 2>{-1, -1});
        for (size_t f = 0; f < nF; ++f)
            for (i64 e : T2E[f]) {
                if (E2T[e][0] == -1) E2T[e][0] = static_cast<i64>(f); else E2T[e][1] = static_cast<i64>(f);
            }
        T2T.resize(nF);
        for (size_t f = 0; f < nF; ++f)
            for (i64 e : T2E[f]) {
                i64 t = E2T[e][0];
                if (t == static_cast<i64>(f)) t = E2T[e][1];
                T2T[f].push_back(t);
            }
        NF.resize(nF);
        B.resize(nF);
        A.assign(nF, V3{0.0, 0.0, 0.0});
        for (size_t f = 0; f < nF; ++f) {
            const Face &t = F[f];
            const size_t n = t.size();
            const V3 &p0 = V[t[0]];
            V3 nrm{0.0, 0.0, 0.0};
            for (size_t k = 1; k + 1 < n; ++k) {
                const V3 c = cross(sub(V[t[k]], p0), sub(V[t[k + 1]], p0));
                if (k == 1) nrm = c;
                else nrm = {nrm[0] + c[0], nrm[1] + c[1], nrm[2] + c[2]};
            }
            const double r = norm(nrm);
            NF[f] = r == 0 ? V3{0.0, 0.0, 0.0} : V3{nrm[0] / r, nrm[1] / r, nrm[2] / r};
            if (n == 3)
                for (int k = 0; k < 3; ++k) A[f][k] = corner_angle(V[t[(k + 2) % 3]], V[t[k]], V[t[(k + 1) % 3]]);
            V3 b = V[t[0]];
            for (size_t k = 1; k < n; ++k) b = {b[0] + V[t[k]][0], b[1] + V[t[k]][1], b[2] + V[t[k]][2]};
            const double dn = static_cast<double>(n);
            B[f] = {b[0] / dn, b[1] / dn, b[2] / dn};
        }
    }

    void flip(i64 f) {
        Face &t = F[f];
        const i64 n = static_cast<i64>(t.size());
        if (n == 3) {                                 // dfy::ManifoldMesh::FlipTriangle
            std::swap(t[0], t[1]);
            std::swap(A[f][0], A[f][1]);
            std::swap(T2E[f][1], T2E[f][2]);
            std::swap(T2T[f][1], T2T[f][2]);
        } else {                                      // reverse, keeping t[0]
            Face nt(t.size());
            std::vector<i64> ne(t.size()), nn(t.size());
            for (i64 i = 0; i < n; ++i) {
                nt[i] = t[(n - i) % n];
                ne[i] = T2E[f][(n - 1 - i) % n];
                nn[i] = T2T[f][(n - 1 - i) % n];
            }
            t.swap(nt);
            T2E[f].swap(ne);
            T2T[f].swap(nn);
        }
        NF[f] = {-NF[f][0], -NF[f][1], -NF[f][2]};
    }

    void fix_face_orientation() {
        const i64 nF = static_cast<i64>(F.size());
        if (nF == 0) return;
        std::vector<char> fixed(static_cast<size_t>(nF), 0);
        std::vector<i64> Q{0};
        for (size_t qi = 0; qi < Q.size(); ++qi) {
            const i64 cur = Q[qi];
            if (fixed[cur]) continue;
            fixed[cur] = 1;
            const int n = static_cast<int>(F[cur].size());
            std::vector<int> flags;
            for (int m = 0; m < n; ++m) {
                const int s = slot_at(m, n);
                const i64 nxt = T2T[cur][s];
                if (nxt < 0) continue;
                const Key cur_e{F[cur][s], F[cur][(s + 1) % n]};
                const int mn = static_cast<int>(F[nxt].size());
                Key nxt_e{-1, -1};
                bool found = false;
                for (int q = 0; q < mn; ++q) {
                    const int k = slot_at(q, mn);
                    if (T2T[nxt][k] != cur) continue;
                    nxt_e = {F[nxt][k], F[nxt][(k + 1) % mn]};
                    found = true;
                }
                if (found && cur_e == nxt_e) flags.push_back(s);
                Q.push_back(nxt);
            }
            for (int s : flags) flip(T2T[cur][s]);
        }
        V3 center{0.0, 0.0, 0.0};
        for (const V3 &b : B) center = {center[0] + b[0], center[1] + b[1], center[2] + b[2]};
        for (int c = 0; c < 3; ++c) center[c] /= static_cast<double>(nF);
        i64 s = 0;
        for (i64 i = 0; i < nF; ++i) s += dot(sub(B[i], center), NF[i]) < 0 ? 1 : -1;
        if (s < 0) return;
        for (i64 i = 0; i < nF; ++i) flip(i);
    }

    i64 euler() const {
        std::vector<i64> vs;
        for (const Face &t : F) vs.insert(vs.end(), t.begin(), t.end());
        std::sort(vs.begin(), vs.end());
        vs.erase(std::unique(vs.begin(), vs.end()), vs.end());
        return static_cast<i64>(vs.size()) - static_cast<i64>(E.size()) + static_cast<i64>(F.size());
    }

    int shared_slot(i64 i, i64 j) const {
        const int n = static_cast<int>(F[i].size());
        int found = -1;
        for (int m = 0; m < n; ++m) {
            const int s = slot_at(m, n);
            if (T2T[i][s] == j) found = s;
        }
        return found;
    }

    double geodesic_distance(i64 i, i64 j) const {
        const int si = shared_slot(i, j), sj = shared_slot(j, i);
        const Face &ti = F[i], &tj = F[j];
        if (ti.size() == 3 && tj.size() == 3) {               // graph.cpp GeodesicDistance
            const double theta = A[i][si] + A[j][(sj + 1) % 3];
            const double a = EL[T2E[i][(si + 2) % 3]];
            const double b = EL[T2E[j][(sj + 1) % 3]];
            const double x = a * a + b * b - 2 * a * b * std::cos(theta);
            if (x < 0 || x != x) return norm(sub(B[i], B[j]));
            return std::sqrt(x) / 3.0;
        }
        const V3 &P = V[ti[si]];
        const V3 e = sub(V[ti[(si + 1) % ti.size()]], P);
        const double le = norm(e);
        if (!(le > 0)) return norm(sub(B[i], B[j]));
        const V3 u{e[0] / le, e[1] / le, e[2] / le};
        double xs[2], ys[2];
        const V3 *bs[2] = {&B[i], &B[j]};
        for (int q = 0; q < 2; ++q) {
            const V3 d = sub(*bs[q], P);
            const double x = dot(d, u);
            xs[q] = x;
            ys[q] = norm(V3{d[0] - x * u[0], d[1] - x * u[1], d[2] - x * u[2]});
        }
        const double dx = xs[0] - xs[1], dy = ys[0] + ys[1];
        return std::sqrt(dx * dx + dy * dy);
    }

    // 1 / (0.5 (c(v1) + c(v2))), c = |gaussian| + |mean| curvature, on the fan
    // triangulation of the faces; 0 on boundary edges.
    std::vector<double> angular_weights() const {
        const size_t nV = V.size();
        std::vector<double> K(nV, 2.0 * kPi), mass(nV, 0.0);
        std::vector<V3> LV(nV, V3{0.0, 0.0, 0.0}), N(nV, V3{0.0, 0.0, 0.0});
        for (const Face &t : F)
            for (size_t k = 1; k + 1 < t.size(); ++k) {
                const i64 tri[3] = {t[0], t[k], t[k + 1]};
                const V3 P[3] = {V[tri[0]], V[tri[1]], V[tri[2]]};
                for (int c = 0; c < 3; ++c) K[tri[c]] -= corner_angle(P[(c + 2) % 3], P[c], P[(c + 1) % 3]);
                const V3 e12 = sub(P[1], P[2]), e20 = sub(P[2], P[0]), e01 = sub(P[0], P[1]);
                const double l2[3] = {dot(e12, e12), dot(e20, e20), dot(e01, e01)};
                const double ll[3] = {std::sqrt(l2[0]), std::sqrt(l2[1]), std::sqrt(l2[2])};
                double srt[3] = {ll[0], ll[1], ll[2]};
                std::sort(srt, srt + 3, [](double x, double y) { return x > y; });
                const double a = srt[0], b = srt[1], c = srt[2];
                const double arg = (a + (b + c)) * (c - (a - b)) * (c + (a - b)) * (a + (b - c));
                const double dbl = arg >= 0 ? 2.0 * 0.25 * std::sqrt(arg) : 0.0;
                const V3 fn = cross(sub(P[1], P[0]), sub(P[2], P[0]));
                const double fa = norm(fn);
                if (fa > 0)
                    for (i64 v : tri)
                        N[v] = {N[v][0] + fa * (fn[0] / fa), N[v][1] + fa * (fn[1] / fa), N[v][2] + fa * (fn[2] / fa)};
                if (!(dbl > 0)) continue;
                for (int e = 0; e < 3; ++e) {
                    const double C = (l2[(e + 1) % 3] + l2[(e + 2) % 3] - l2[e]) / dbl / 4.0;
                    const i64 s = tri[(e + 1) % 3], d = tri[(e + 2) % 3];
                    const V3 ds = sub(V[d], V[s]);
                    LV[s] = {LV[s][0] + C * ds[0], LV[s][1] + C * ds[1], LV[s][2] + C * ds[2]};
                    LV[d] = {LV[d][0] - C * ds[0], LV[d][1] - C * ds[1], LV[d][2] - C * ds[2]};
                }
                const double cs[3] = {(ll[2] * ll[2] + ll[1] * ll[1] - ll[0] * ll[0]) / (ll[1] * ll[2] * 2.0),
                                      (ll[0] * ll[0] + ll[2] * ll[2] - ll[1] * ll[1]) / (ll[2] * ll[0] * 2.0),
                                      (ll[1] * ll[1] + ll[0] * ll[0] - ll[2] * ll[2]) / (ll[0] * ll[1] * 2.0)};
                const double bary[3] = {cs[0] * ll[0], cs[1] * ll[1], cs[2] * ll[2]};
                const double bsum = (bary[0] + bary[1]) + bary[2];
                const double part[3] = {bary[0] / bsum * dbl * 0.5, bary[1] / bsum * dbl * 0.5, bary[2] / bsum * dbl * 0.5};
                double quads[3] = {(part[1] + part[2]) * 0.5, (part[2] + part[0]) * 0.5, (part[0] + part[1]) * 0.5};
                for (int q = 0; q < 3; ++q)
                    if (cs[q] < 0) {
                        quads[0] = quads[1] = quads[2] = 0.125 * dbl;
                        quads[q] = 0.25 * dbl;
                    }
                for (int q = 0; q < 3; ++q) mass[tri[q]] += quads[q];
            }
        std::vector<double> curv(nV);
        for (size_t v = 0; v < nV; ++v) {
            const double ln = norm(N[v]);
            const V3 nv = ln > 0 ? V3{N[v][0] / ln, N[v][1] / ln, N[v][2] / ln} : V3{0.0, 0.0, 0.0};
            double H = 0.0;
            if (mass[v] > 0) H = dot(V3{-LV[v][0] / mass[v], -LV[v][1] / mass[v], -LV[v][2] / mass[v]}, nv);
            curv[v] = std::abs(K[v]) + std::abs(H);
        }
        std::vector<double> w(E.size());
        for (size_t e = 0; e < E.size(); ++e) {
            if (E2T[e][1] == -1) { w[e] = 0.0; continue; }
            const double den = 0.5 * (curv[E[e].first] + curv[E[e].second]);
            w[e] = den != 0 ? 1.0 / den : kInf;
        }
        return w;
    }
};

// -----------------------------------------------------------------------------
//   Graphs (graph.cpp)
// -----------------------------------------------------------------------------

struct Graph {
    i64 n = 0;
    std::vector<std::vector<std::pair<i64, double>>> adj;

    static Graph from_edges(const std::vector<Key> &edges, const std::vector<double> &w, i64 force_n = -1) {
        std::map<Key, double> m;
        i64 nn = 0;
        for (size_t i = 0; i < edges.size(); ++i) {
            const i64 a = edges[i].first, b = edges[i].second;
            if (a == b) { nn = std::max(nn, a + 1); continue; }
            m.emplace(Key{a, b}, w[i]);
            m.emplace(Key{b, a}, w[i]);
            nn = std::max({nn, a + 1, b + 1});
        }
        if (force_n >= 0) nn = force_n;
        Graph G;
        G.n = nn;
        G.adj.resize(static_cast<size_t>(nn));
        for (const auto &kv : m) G.adj[kv.first.first].emplace_back(kv.first.second, kv.second);
        return G;
    }

    std::vector<i64> components() const {
        std::vector<i64> cc(static_cast<size_t>(n), -1);
        i64 cur = 0;
        std::vector<i64> Q;
        for (i64 root = 0; root < n; ++root) {
            if (cc[root] >= 0) continue;
            Q.assign(1, root);
            for (size_t qi = 0; qi < Q.size(); ++qi) {
                const i64 x = Q[qi];
                if (cc[x] >= 0) continue;
                cc[x] = cur;
                for (const auto &yw : adj[x]) Q.push_back(yw.first);
            }
            ++cur;
        }
        return cc;
    }

    Graph subgraph(const std::vector<i64> &nodes, std::vector<i64> &inv) const {
        for (size_t i = 0; i < nodes.size(); ++i) inv[nodes[i]] = static_cast<i64>(i);
        Graph G;
        G.n = static_cast<i64>(nodes.size());
        G.adj.resize(nodes.size());
        for (size_t i = 0; i < nodes.size(); ++i)
            for (const auto &uw : adj[nodes[i]])
                if (inv[uw.first] >= 0) G.adj[i].emplace_back(inv[uw.first], uw.second);
        for (i64 v : nodes) inv[v] = -1;
        return G;
    }

    std::vector<Key> max_span_tree() const {
        std::vector<Key> mst;
        if (n == 0) return mst;
        std::vector<char> visited(static_cast<size_t>(n), 0);
        std::priority_queue<std::pair<double, Key>> Q;
        Q.emplace(0.0, Key{0, -1});
        while (!Q.empty()) {
            const auto top = Q.top();
            Q.pop();
            const Key v = top.second;
            if (visited[v.first]) continue;
            visited[v.first] = 1;
            if (v.second != -1) mst.push_back(v);
            for (const auto &iw : adj[v.first]) Q.emplace(iw.second, Key{iw.first, v.first});
        }
        return mst;
    }
};

using QItem = std::pair<double, i64>;
using MinQueue = std::priority_queue<QItem, std::vector<QItem>, std::greater<QItem>>;

struct Sampler {
    const Graph &G;
    std::vector<i64> samples, part;
    std::vector<double> dist;
    common::MaxHeap *heap = nullptr;

    Sampler(const Graph &g, uint32_t seed) : G(g) {
        const i64 first = common::uniform_index(seed, G.n);
        samples.push_back(first);
        part.assign(static_cast<size_t>(G.n), 0);
        dist.assign(static_cast<size_t>(G.n), kInf);
        dist[first] = 0.0;
        MinQueue Q;
        Q.emplace(0.0, first);
        while (!Q.empty()) {
            const QItem it = Q.top();
            Q.pop();
            const double W = it.first;
            const i64 cur = it.second;
            if (W > dist[cur]) continue;
            for (const auto &nw : G.adj[cur]) {
                const double nd = W + nw.second;
                if (dist[nw.first] <= nd) continue;
                dist[nw.first] = nd;
                Q.emplace(nd, nw.first);
            }
        }
        dist[first] = -1.0;
        heap = new common::MaxHeap(dist);
    }
    ~Sampler() { delete heap; }
    Sampler(const Sampler &) = delete;
    Sampler &operator=(const Sampler &) = delete;

    i64 farthest() const { return heap->ids[0]; }

    void add_sample(i64 s) {
        const i64 k = static_cast<i64>(samples.size());
        dist[s] = -1.0;
        part[s] = k;
        MinQueue Q;
        Q.emplace(-1.0, s);
        while (!Q.empty()) {
            const QItem it = Q.top();
            Q.pop();
            double W = it.first;
            const i64 cur = it.second;
            if (W > dist[cur]) continue;
            if (W < heap->get_key(cur)) heap->set_key(cur, W);
            W = std::max(0.0, W);
            for (const auto &nw : G.adj[cur]) {
                const double nd = W + nw.second;
                if (dist[nw.first] <= nd) continue;
                dist[nw.first] = nd;
                Q.emplace(nd, nw.first);
                part[nw.first] = k;
            }
        }
        samples.push_back(s);
    }
};

// -----------------------------------------------------------------------------
//   Regions (region.cpp, segmentation.cpp)
// -----------------------------------------------------------------------------

void region_sets(const ManifoldMesh &M, const std::vector<i64> &faces, std::vector<i64> &vs, std::vector<i64> &es) {
    vs.clear();
    es.clear();
    for (i64 f : faces) {
        vs.insert(vs.end(), M.F[f].begin(), M.F[f].end());
        es.insert(es.end(), M.T2E[f].begin(), M.T2E[f].end());
    }
    std::sort(vs.begin(), vs.end());
    vs.erase(std::unique(vs.begin(), vs.end()), vs.end());
    std::sort(es.begin(), es.end());
    es.erase(std::unique(es.begin(), es.end()), es.end());
}

std::vector<std::vector<i64>> make_all_disks(const ManifoldMesh &M, const Graph &G, std::vector<i64> parts,
                                             i64 sub_samples, i64 max_passes = 100000) {
    const i64 nF = static_cast<i64>(M.F.size());
    std::vector<std::vector<i64>> regions;
    if (nF) regions.resize(static_cast<size_t>(*std::max_element(parts.begin(), parts.end()) + 1));
    for (i64 f = 0; f < nF; ++f) regions[parts[f]].push_back(f);
    std::vector<i64> vs, es, inv(static_cast<size_t>(nF), -1);
    for (i64 pass = 0; pass < max_passes; ++pass) {
        bool changes = false;
        std::vector<i64> new_parts(parts);
        for (size_t rid = 0; rid < regions.size(); ++rid) {
            const std::vector<i64> faces = regions[rid];
            region_sets(M, faces, vs, es);
            if (static_cast<i64>(vs.size()) + static_cast<i64>(faces.size()) - static_cast<i64>(es.size()) == 1) continue;
            changes = true;
            const Graph SG = G.subgraph(faces, inv);
            const std::vector<i64> cc = SG.components();
            const i64 ncc = cc.empty() ? 0 : *std::max_element(cc.begin(), cc.end()) + 1;
            const i64 n_regs = static_cast<i64>(regions.size());
            i64 n_new;
            if (ncc > 1) {
                for (size_t i = 0; i < faces.size(); ++i)
                    new_parts[faces[i]] = cc[i] == 0 ? static_cast<i64>(rid) : n_regs + cc[i] - 1;
                n_new = ncc - 1;
            } else {
                Sampler S(SG, 0);
                while (static_cast<i64>(S.samples.size()) < std::min(sub_samples, SG.n)) S.add_sample(S.farthest());
                for (size_t i = 0; i < faces.size(); ++i) {
                    const i64 p = S.part[i];
                    new_parts[faces[i]] = p == 0 ? static_cast<i64>(rid) : n_regs + p - 1;
                }
                n_new = static_cast<i64>(S.samples.size()) - 1;
            }
            regions.resize(regions.size() + static_cast<size_t>(n_new));
            regions[rid].clear();
            for (i64 f : faces) regions[new_parts[f]].push_back(f);
        }
        parts.swap(new_parts);
        if (!changes) break;
    }
    return regions;
}

std::vector<i64> sorted_intersection(const std::vector<i64> &a, const std::vector<i64> &b) {
    std::vector<i64> out;
    std::set_intersection(a.begin(), a.end(), b.begin(), b.end(), std::back_inserter(out));
    return out;
}

std::vector<i64> cut_to_disk(const ManifoldMesh &M, const std::vector<std::vector<i64>> &regions,
                             const std::vector<double> &ew) {
    const size_t nE = M.E.size(), R = regions.size();
    std::vector<std::vector<i64>> rv(R), re(R);
    std::map<i64, std::vector<i64>> vreg;
    for (size_t r = 0; r < R; ++r) {
        region_sets(M, regions[r], rv[r], re[r]);
        for (i64 v : rv[r]) vreg[v].push_back(static_cast<i64>(r));
    }
    std::set<Key> pairs;
    for (const auto &kv : vreg) {
        const auto &rs = kv.second;
        for (size_t a = 0; a < rs.size(); ++a)
            for (size_t b = a + 1; b < rs.size(); ++b) pairs.insert(make_key(rs[a], rs[b]));
    }
    std::vector<int> ecut(nE, 0);
    std::vector<i64> edge_cut;
    std::vector<Key> reg_edges;
    std::vector<double> weights, tmp;
    for (const Key &ij : pairs) {
        const i64 i = ij.first, j = ij.second;
        const std::vector<i64> vij = sorted_intersection(rv[i], rv[j]);
        const std::vector<i64> eij = sorted_intersection(re[i], re[j]);
        const i64 chi = static_cast<i64>(vij.size()) - static_cast<i64>(eij.size());
        if (chi == 0) continue;
        for (i64 e : eij) ecut[e] = 2;
        if (chi == 1) {
            reg_edges.push_back(ij);
            tmp.clear();
            for (i64 e : eij) tmp.push_back(ew[e]);
            weights.push_back(seqsum(tmp));
            for (i64 e : eij) ecut[e] = 1;
            continue;
        }
        std::map<i64, std::pair<i64, i64>> v2e;
        for (size_t k = 0; k < eij.size(); ++k) {
            const i64 ends[2] = {M.E[eij[k]].first, M.E[eij[k]].second};
            for (i64 v : ends) {
                auto it = v2e.find(v);
                if (it == v2e.end()) it = v2e.emplace(v, std::make_pair(i64(-1), i64(-1))).first;
                if (it->second.first == -1) it->second.first = static_cast<i64>(k);
                else it->second.second = static_cast<i64>(k);
            }
        }
        std::vector<Key> e2e;
        for (const auto &kv : v2e)
            if (kv.second.first != -1 && kv.second.second != -1) e2e.push_back(kv.second);
        if (e2e.empty()) {
            edge_cut.insert(edge_cut.end(), eij.begin(), eij.end());
            continue;
        }
        const std::vector<i64> ecc = Graph::from_edges(e2e, std::vector<double>(e2e.size(), 1.0)).components();
        const i64 maxcc = *std::max_element(ecc.begin(), ecc.end());
        std::vector<std::vector<i64>> chains(static_cast<size_t>(std::max(chi, maxcc + 1)));
        for (size_t k = 0; k < ecc.size(); ++k) chains[ecc[k]].push_back(eij[k]);
        std::vector<double> lens(chains.size());
        for (size_t k = 0; k < chains.size(); ++k) {
            tmp.clear();
            for (i64 e : chains[k]) tmp.push_back(ew[e]);
            lens[k] = seqsum(tmp);
        }
        size_t best = 0;
        double best_len = lens[0];
        for (size_t k = 0; k < chains.size(); ++k) {
            if (lens[k] <= best_len) continue;
            best = k;
            best_len = lens[k];
        }
        reg_edges.push_back(ij);
        weights.push_back(best_len);
        for (i64 e : chains[best]) ecut[e] = 1;
    }
    for (const Key &ab : Graph::from_edges(reg_edges, weights).max_span_tree())
        for (i64 e : sorted_intersection(re[ab.first], re[ab.second])) ecut[e] -= 1;
    for (size_t e = 0; e < nE; ++e)
        if (ecut[e] > 0) edge_cut.push_back(static_cast<i64>(e));
    std::sort(edge_cut.begin(), edge_cut.end());
    edge_cut.erase(std::unique(edge_cut.begin(), edge_cut.end()), edge_cut.end());
    return edge_cut;
}

// Safeguard (not in the reference): a closed genus 0 part with no cut edge
// (two disk regions glued along one loop, skipped by CutToDisk) gets a slit
// along the first two edges of its first face.
std::vector<i64> open_closed_spheres(const ManifoldMesh &M, std::vector<i64> cut_edges) {
    const i64 nF = static_cast<i64>(M.F.size());
    std::vector<i64> comp(static_cast<size_t>(nF), -1);
    std::vector<char> is_cut(M.E.size(), 0);
    for (i64 e : cut_edges) is_cut[e] = 1;
    std::vector<i64> Q, vs, es, extra;
    for (i64 root = 0; root < nF; ++root) {
        if (comp[root] >= 0) continue;
        comp[root] = root;
        Q.assign(1, root);
        for (size_t qi = 0; qi < Q.size(); ++qi)
            for (i64 g : M.T2T[Q[qi]])
                if (g >= 0 && comp[g] < 0) { comp[g] = root; Q.push_back(g); }
        region_sets(M, Q, vs, es);
        if (static_cast<i64>(vs.size()) - static_cast<i64>(es.size()) + static_cast<i64>(Q.size()) != 2) continue;
        bool open = false;
        for (i64 e : es)
            if (M.E2T[e][1] == -1 || is_cut[e]) { open = true; break; }
        if (open) continue;
        extra.push_back(M.T2E[root][0]);
        extra.push_back(M.T2E[root][1]);
    }
    cut_edges.insert(cut_edges.end(), extra.begin(), extra.end());
    std::sort(cut_edges.begin(), cut_edges.end());
    cut_edges.erase(std::unique(cut_edges.begin(), cut_edges.end()), cut_edges.end());
    return cut_edges;
}

}  // namespace

// -----------------------------------------------------------------------------
//   Public entry point
// -----------------------------------------------------------------------------

DiskifyResult diskify(const double *vertices, int64_t n_vertices, const int64_t *face_vertices,
                      const int64_t *face_sizes, int64_t n_faces, const DiskifyParams &prm) {
    if (n_vertices < 0 || n_faces < 0) throw std::invalid_argument("negative sizes");
    auto report = [&](double x) {
        if (prm.progress) prm.progress(std::min(std::max(x, 0.0), 1.0), prm.user_data);
    };
    DiskifyResult res;
    std::vector<V3> V(static_cast<size_t>(n_vertices));
    for (int64_t i = 0; i < n_vertices; ++i) V[i] = {vertices[3 * i], vertices[3 * i + 1], vertices[3 * i + 2]};
    std::vector<Face> Fin(static_cast<size_t>(n_faces));
    int64_t o = 0;
    for (int64_t f = 0; f < n_faces; ++f) {
        const int64_t n = face_sizes ? face_sizes[f] : 3;
        if (n < 0) throw std::invalid_argument("negative face size");
        Fin[f].assign(face_vertices + o, face_vertices + o + n);
        o += n;
        for (i64 v : Fin[f])
            if (v < 0 || v >= n_vertices) throw std::out_of_range("face index out of range");
    }
    std::vector<char> valid(static_cast<size_t>(n_faces));
    std::vector<Face> Fv;
    for (int64_t f = 0; f < n_faces; ++f) {
        Face s(Fin[f]);
        std::sort(s.begin(), s.end());
        valid[f] = Fin[f].size() >= 3 && std::adjacent_find(s.begin(), s.end()) == s.end();
        if (valid[f]) Fv.push_back(Fin[f]);
    }
    const std::vector<i64> off = offsets_of(Fv);

    // 0. non-manifold preprocessing
    std::map<Key, i64> counts;
    for (const Face &t : Fv)
        for (size_t s = 0; s < t.size(); ++s) counts[make_key(t[s], t[(s + 1) % t.size()])]++;
    std::set<Key> precut;
    for (const auto &kv : counts)
        if (kv.second > 2) precut.insert(kv.first);
    std::vector<i64> cv, source;
    while (true) {
        fan_ids(Fv, off, n_vertices, precut, cv, source);
        std::map<std::pair<Key, Key>, std::vector<std::pair<i64, i64>>> uses;
        for (size_t f = 0; f < Fv.size(); ++f) {
            const i64 n = static_cast<i64>(Fv[f].size());
            for (i64 s = 0; s < n; ++s) {
                const Key k = make_key(Fv[f][s], Fv[f][(s + 1) % n]);
                if (!precut.count(k)) continue;
                const Key mk = make_key(cv[off[f] + s], cv[off[f] + (s + 1) % n]);
                uses[{k, mk}].emplace_back(static_cast<i64>(f), s);
            }
        }
        const std::vector<std::pair<i64, i64>> *shared = nullptr;
        Key k{-1, -1};
        for (const auto &kv : uses)
            if (kv.second.size() > 1) { shared = &kv.second; k = kv.first.first; break; }
        if (shared == nullptr) break;
        for (size_t u = 1; u < shared->size(); ++u) {
            const Face &t = Fv[(*shared)[u].first];
            const i64 n = static_cast<i64>(t.size()), s = (*shared)[u].second;
            if (t[s] == k.first) precut.insert(make_key(t[(s - 1 + n) % n], t[s]));
            else precut.insert(make_key(t[(s + 1) % n], t[(s + 2) % n]));
        }
    }
    std::vector<Face> MF(Fv.size());
    for (size_t f = 0; f < Fv.size(); ++f)
        for (size_t s = 0; s < Fv[f].size(); ++s) MF[f].push_back(cv[off[f] + static_cast<i64>(s)]);
    std::vector<V3> MV(source.size());
    for (size_t i = 0; i < source.size(); ++i) MV[i] = V[source[i]];
    report(0.05);

    // 1. manifold mesh
    ManifoldMesh M(MV, MF);
    M.fix_face_orientation();
    std::vector<i64> cut_edges;
    if (!MF.empty() && M.euler() == 1) {
        res.was_disk = true;
    } else if (!MF.empty()) {
        // 2. dual graph
        const i64 nT = static_cast<i64>(MF.size());
        std::vector<Key> dual;
        for (i64 i = 0; i < nT; ++i)
            for (i64 t : M.T2T[i])
                if (t >= 0) dual.push_back(make_key(i, t));
        std::sort(dual.begin(), dual.end());
        dual.erase(std::unique(dual.begin(), dual.end()), dual.end());
        std::vector<double> w(dual.size());
        for (size_t e = 0; e < dual.size(); ++e) w[e] = M.geodesic_distance(dual[e].first, dual[e].second);
        const double t = std::min(std::max(prm.isophotic_weight, 0.0), 1.0);
        if (t > 0.0 && !w.empty()) {
            const double mean = seqsum(w) / static_cast<double>(w.size());
            for (size_t e = 0; e < dual.size(); ++e) {
                const double iso = angle_between(M.NF[dual[e].first], M.NF[dual[e].second]);
                const double rel = mean > 0.0 ? w[e] / mean : w[e];
                if (t >= 1.0) w[e] = iso + kTieBreak * rel;
                else w[e] = (1.0 - t) * rel + t * iso;
            }
        }
        const Graph G = Graph::from_edges(dual, w, nT);
        report(0.15);

        // 3. Voronoi decomposition
        Sampler S(G, prm.seed);
        const i64 target = std::min<i64>(std::max<i64>(2, prm.num_samples), G.n);
        while (static_cast<i64>(S.samples.size()) < target) S.add_sample(S.farthest());
        report(0.3);

        // 4. disks
        const auto regions = make_all_disks(M, G, S.part, std::max<i64>(2, prm.sub_samples));
        res.num_regions = static_cast<int64_t>(regions.size());
        report(0.7);

        // 5. cut network
        std::vector<double> ew;
        if (prm.cut_metric == 1) {
            ew = M.angular_weights();
        } else {
            const double mean_len = M.EL.empty() ? 1.0 : seqsum(M.EL) / static_cast<double>(M.EL.size());
            ew.resize(M.EL.size());
            for (size_t e = 0; e < M.EL.size(); ++e) ew[e] = mean_len > 0 ? M.EL[e] / mean_len : M.EL[e];
        }
        cut_edges = open_closed_spheres(M, cut_to_disk(M, regions, ew));
    }
    res.num_cut_edges = static_cast<int64_t>(cut_edges.size());

    // 6. the cut
    std::set<Key> cut_keys;
    for (i64 e : cut_edges) cut_keys.insert(M.E[e]);
    std::vector<i64> cv2, out_src;
    fan_ids(MF, off, static_cast<i64>(source.size()), cut_keys, cv2, out_src);
    std::vector<i64> out_source(out_src.size());
    for (size_t i = 0; i < out_src.size(); ++i) out_source[i] = source[out_src[i]];
    std::map<i64, i64> extra;
    size_t k = 0;
    for (int64_t f = 0; f < n_faces; ++f) {
        if (valid[f]) {
            res.corner_ids.insert(res.corner_ids.end(), cv2.begin() + off[k], cv2.begin() + off[k + 1]);
            ++k;
        } else {
            for (i64 v : Fin[f]) {
                auto it = extra.find(v);
                if (it == extra.end()) {
                    it = extra.emplace(v, static_cast<i64>(out_source.size())).first;
                    out_source.push_back(v);
                }
                res.corner_ids.push_back(it->second);
            }
        }
    }
    res.output_source = std::move(out_source);
    report(1.0);
    return res;
}

}  // namespace rm
