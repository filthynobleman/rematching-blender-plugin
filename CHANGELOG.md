# Changelog

## 0.2.0 - 2026-12-15

New **Diskify Cut** modifier, based on F. Maggioli, S. Melzi, *Diskify: a
Combinatorial Approach to the Computation of Cut Networks on Surfaces*,
Computers & Graphics, 2026 (https://github.com/filthynobleman/comb-uv).
It returns the input mesh cut along a cut network, so that every part becomes
a topological disk. Settings:
- **Initial Samples** (minimum 3, default 5) and **Subsamples** (minimum 2,
  default 5): samples of the initial Voronoi decomposition and of the
  splitting of regions that are not disks.
- **Isophotic Weight** (0-1): dual edge weight blended between the exact
  geodesic distance between face barycentres and the angle between face
  normals; the geodesic distances are divided by their mean.
- **Cut Weights** menu: Boundary Length (edges divided by the mean edge
  length) or Angular (inverse of |Gaussian| + |mean| curvature at the edge
  endpoints).
- **Keep Polygons**: off, faces are triangulated before the cut; on, the dual
  graph is built over the polygons and the result keeps them.

Diskify Cut details:
- With Boundary Length weights on triangle meshes, the cut is identical to
  the reference `Diskify` program with the geodesic metric.
- Non-manifold input is accepted: edges with more than two faces are cut,
  vertices with several face fans are duplicated, and a cut edge whose faces
  stay joined is extended along the next edge until they separate.
- Closed parts that would be left uncut are opened, so every part of the
  result is a disk.
- The info box reports the number of cut edges, regions and disks.

Other changes:
- Native C++ and pure Python implementations of the cut, bit-identical; the
  C API (version 2) adds `rm_diskify`, `rm_diskify_sizes`, `rm_diskify_copy`
  and `rm_diskify_free`.
- The "ReMatching Build" node group can copy faces whole, so modifiers keep
  quads and n-gons where needed. Files made with 0.1 keep working.
- Modifier tooltips cite the original articles.
- Add-on renamed "ReMatching Remesh and Diskify Cut"; author Filippo Maggioli.
- Tests cover both algorithms (native vs Python parity, end-to-end Blender
  test on polygon and non-manifold meshes).

## 0.1.0 - 2026-12-11

First release.

- "ReMatching Remesh" modifier with the settings Target Vertices, Uniform
  Resampling, Remove Small Parts and Isophotic Weight.
- Native C++17 implementation behind a plain C API (ctypes binding), with a
  pure Python fallback; both are bit-identical and match the reference
  `Remesh` program.
- Bind/build design: the connectivity is computed once and the surface is
  rebuilt by Geometry Nodes from the live input, so materials update
  immediately.
- Automatic refresh on settings, base mesh and modifiers-above changes, plus
  stale-input detection in the node tree; manual refresh button.
- CMake build and packaging for Windows, Linux and macOS.
- Known limitation: animation is not supported.
