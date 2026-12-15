# ReMatching Remesh and Diskify Cut for Blender

A Blender add-on that adds two modifiers based on research articles:

- **ReMatching Remesh** remeshes a surface to a **target number of vertices**.  
  F. Maggioli, D. Baieri, E. Rodolà, S. Melzi. *ReMatching: Low-Resolution Representations for
  Scalable Shape Correspondence.* ECCV 2024.
  [doi:10.1007/978-3-031-72913-3_11](https://doi.org/10.1007/978-3-031-72913-3_11) ·
  [reference implementation](https://github.com/filthynobleman/rematching)
- **Diskify Cut** returns the same mesh, cut along a network of edges that turns every part of it
  into a topological disk, ready for UV unwrapping.  
  F. Maggioli, S. Melzi. *Diskify: a Combinatorial Approach to the Computation of Cut Networks on
  Surfaces.* Computers & Graphics, 2026.
  [doi:10.1016/j.cag.2026.104720](https://doi.org/10.1016/j.cag.2026.104720) ·
  [reference implementation](https://github.com/filthynobleman/comb-uv)

Features:

- Regular modifiers: reorder them, toggle them, apply them, duplicate the object.
- Same results as the reference implementations of the articles.
- Fast native core (C++17, no third-party libraries) with a pure Python fallback. Both give
  bit-identical results.
- Materials stay live: adding, removing, editing or reassigning materials shows up on the result
  immediately.
- Blender **4.2 LTS and later**; tested on 4.2, 4.5 and 5.3.

> [!WARNING]
> **This repository is AI-assisted code.** The plugin was written by Filippo Maggioli with
> substantial help from an AI coding assistant (Claude, by Anthropic). It has been tested, as
> described under [Development](#development), but parts of it may not have been fully reviewed
> by a person. Review the code and test it on your own data before relying on it.

![Teaser image showing the remeshing of a subdivided Suzanne monkey from 126k vertices down to 1k, using both geodesics and isophotic distances as backend. The image also shows average runtime.](./assets/teaser.png)

## Download

Prebuilt packages for Windows, Linux and macOS are attached to each
[GitHub release](../../releases) as `rematching_remesh-<version>-<platform>.zip`. To build the
package yourself instead, see below.

## Building

Requirements:
- CMake ≥ 3.20
- A C++17 compiler
  - Windows: Visual Studio 2019/2022
  - Linux: GCC or Clang
  - macOS: Xcode command-line tools

```sh
git clone https://github.com/filthynobleman/rematching-blender-plugin.git
cd rematching-blender-plugin
cmake -S . -B build
cmake --build build --config Release
```

The build produces `build/rematching_remesh-<version>-<platform>.zip`, for example
`rematching_remesh-0.2.0-windows_x64.zip`. The package targets the platform it was built on:
Windows x64/arm64, Linux x64/arm64 or macOS arm64/x64.

Optional: run `ctest --test-dir build -C Release` to check the native library against the
Python implementation. This needs Python 3 with NumPy.

## Installing

In Blender:  
> *Edit → Preferences → Get Extensions → ▾ → Install from Disk…*

then pick the zip.

## Using it

Select a mesh and choose *Properties → Modifiers → Add Modifier → Generate →* **ReMatching
Remesh** or **Diskify Cut**. Hovering over either entry shows what the modifier does and the
article it is based on.

### ReMatching Remesh

The result is a new triangle mesh with about the requested number of vertices, well distributed
over the surface. Its vertices lie on the input surface.

| Setting | Meaning |
|---|---|
| **Target Vertices** | Number of vertices of the result. It can be slightly higher, because samples are added until every Voronoi cell, and every union of 2 or 3 adjacent cells, is a topological disk. This preserves the topology. Clean-up can remove a few vertices from degenerate parts. |
| **Uniform Resampling** | Splits long edges first, for a more uniform result (the `-r` option of the reference program). |
| **Remove Small Parts** | Removes connected parts with less than 1 % of the total area or with 3 triangles or fewer. |
| **Isophotic Weight** | 0–1, default 0. Sets the edge weight used to measure distances: `(1 − t)·length / mean edge length + t·angle between the vertex normals`. At **0** it is the plain edge length, as in the reference. At **1** it is the isophotic distance plus `1e-6 × length / mean edge length`, which only breaks ties on flat areas. Higher values put more vertices where the surface bends. |

### Diskify Cut

The result is the input mesh with vertices duplicated along the cut edges, so that the cut edges
become boundary. Vertex positions, materials, UVs and other attributes are those of the input.

| Setting | Meaning |
|---|---|
| **Initial Samples** | Minimum 3, default 5. Number of samples of the initial Voronoi decomposition of the faces (`-n` of the reference program). |
| **Subsamples** | Minimum 2, default 5. Number of samples used to split each region that is not a topological disk (`-d` of the reference program). |
| **Isophotic Weight** | 0–1, default 0. Weight of each edge of the dual graph (one node per face): `(1 − t)·d / mean d + t·angle between the face normals`. Here `d` is the **exact geodesic distance between the barycentres** of the two faces, measured on their unfolding. Dividing by the mean makes the blend independent of the size of the mesh. At 0 the cut is the one of the reference program. At 1, `1e-6 × d / mean d` is added to every weight to break ties on flat areas. |
| **Cut Weights** | How region boundaries are weighted when choosing which ones to keep; the others are cut. **Boundary Length** (default): the length of the shared boundary, each edge divided by the mean edge length. **Angular**: each edge weighs `1 / (½ (c₁ + c₂))`, where `c = |Gaussian curvature| + |mean curvature|` at its two endpoints. Boundaries through curved areas weigh less, so cuts tend to follow creases. |
| **Keep Polygons** | Off (default): faces are triangulated before the cut, and the result is made of triangles. On: the dual graph is built over the polygons themselves (one node per quad or n-gon), the result keeps them, and cuts run only along polygon edges. |

How the cut is computed:
1. Voronoi decomposition of the faces, on the dual graph.
2. Every region that is not a disk is split.
3. A maximum spanning tree on the region adjacency, weighted by the Cut Weights of the shared
   boundaries. The boundaries that are not in the tree are cut.

Notes:

- **Non-manifold geometry** is prepared before cutting:
  - an edge shared by more than two faces is cut and becomes boundary for each face;
  - a vertex whose faces form several separate fans is duplicated, one copy per fan;
  - if the faces of such a cut edge are still joined around both of its endpoints (for example a
    fin on an edge of a closed surface), the cut continues along the next edge of those faces
    until they separate.

  These cuts are part of the result.
- **Separate parts** are each cut into a disk. The info box reports the result, for example
  "3 disks".
- **A mesh that is already a disk** is returned unchanged (triangulated, unless Keep Polygons is
  on).

### Info box and refresh

Below the modifier list, a box shows the result of the last computation, the time it took, and the
engine in use (native or Python). Its ⟳ button forces a refresh. *Preferences → Add-ons →
ReMatching Remesh and Diskify Cut* can disable the native library.

The modifiers are recomputed:
- **Automatically** when a setting changes, when the base mesh is edited (on leaving Edit Mode),
  or when a modifier above them changes.
- **Automatically, through a check in the node tree,** when the geometry entering the modifier
  no longer matches the stored result, for example after a cutter used by a Boolean above it moved.
- **Never for materials.** They are taken live from the input.
- **Manually (⟳)** after a change elsewhere that moves the input without changing its topology,
  for example an object used by a displacement modifier above. Until then the previous
  connectivity follows the new positions.

### Limitations

- **Animation is not supported.** The result is not recomputed during playback. Any behaviour on
  animated or deforming inputs is unspecified.
- Modifiers above must produce the same topology in the viewport and in the final render. For
  example, a Subdivision modifier above needs its *Render* levels equal to its *Viewport* levels.
  Otherwise the render shows the unmodified input.
- ReMatching Remesh: corner data such as UVs comes from the corners of the source face of each
  triangle, not from the exact sample points. Vertex data such as vertex groups is averaged over
  the welded corners. Positions are exact.

## Technical information

### How it works

Both modifiers are Geometry Nodes modifiers. The work is split in two:

1. **Bind** (Python + native library). The algorithm runs once on the geometry entering the
   modifier. Its result is stored as attributes of a hidden, vertex-only helper mesh:
   - which input face produces each output face, and which of its corners;
   - the output vertex id of each corner. For Diskify Cut, this says which copy of a vertex each
     corner belongs to after the cut;
   - for each output vertex, a recipe of up to three input vertices and weights.
2. **Build** (Geometry Nodes, every evaluation). The *ReMatching Build* node group
   (`addon/rematching_remesh/assets/nodes.blend`):
   - copies the live input faces, whole or as triangles;
   - gives their corners the stored output ids;
   - welds corners with the same id;
   - places each vertex by its recipe.

   Because the output faces are copies of input faces, materials and other face and corner data
   come straight from the input. If the input does not match the bind data, the input passes
   through, tagged `rematching_stale`, and the add-on rebinds.

The node group is stored in a `.blend` file saved with Blender 4.2; newer versions load it through
Blender's file versioning. Files show the modifiers' result even where the add-on is not
installed.

### Relation to the reference implementations

**ReMatching Remesh** follows the reference `Remesh` program:
1. Manifold repair.
2. Optional resampling.
3. Geodesic Voronoi farthest-point sampling.
4. Flat-union refinement.
5. Reconstruction.
6. Clean-up.

The random first sample (`std::mt19937(0)` with libstdc++'s `uniform_int_distribution`), the heap
order of `cut::MinHeap` and the floating-point arithmetic are reproduced exactly. Differences:
- loose vertices are ignored;
- duplicate vertices are merged within `1e-4 ×` the bounding-box diagonal;
- a triangle that could be produced with both orientations keeps the more frequent one.

The barycentric weight map (`.mat`) and the evaluation metrics of the reference program are not
part of the modifier.

**Diskify Cut** follows `CutAndParametrize` in the reference `Diskify` program with the geodesic
metric:
1. Manifold mesh and face orientation fix.
2. Dual graph weighted by the geodesic distance between barycentres.
3. Voronoi sampling.
4. Splitting of the regions into disks.
5. Cut network.
6. Cutting, as `igl::cut_mesh` does.

With Boundary Length weights and Keep Polygons off, the cut is identical to the reference program
on the `cats`, `bunny` and `fertility` samples for every setting tested. Differences:
- Keep Polygons runs the same steps on polygons. The distance between two adjacent polygons is
  measured on their unfolding about the shared edge, between vertex centroids. For two triangles
  it is the reference formula.
- Non-manifold input is pre-processed as described above.
- A closed part that would be left without cut edges, because its regions meet along a single
  loop, is opened with a cut along two edges of one face.
- The Angular weights evaluate the curvature at the two endpoints of each edge. The curvatures
  follow libigl (`gaussian_curvature`, cotangent Laplacian, Voronoi mass matrix, area-weighted
  vertex normals); with Keep Polygons they are computed on a fan triangulation of each polygon.
- Loose vertices do not count when deciding whether the input is already a disk.

The UV parametrisation of the reference program is not part of the modifier; Blender's UV unwrap
can be used on the cut mesh.

### Repository layout

```
CMakeLists.txt                       build + packaging for the host platform
.github/workflows/release.yml        builds every platform and publishes a release on a tag push
native/include/rematching/rematching.h   plain C API of the native library
native/src/remesh.cpp                ReMatching in C++ (mirrors core_py.py)
native/src/diskify.cpp               Diskify cut in C++ (mirrors diskify_py.py)
native/src/common.hpp                pieces shared by both (std::mt19937, cut::MinHeap port)
native/src/c_api.cpp                 C API
addon/rematching_remesh/             the Blender extension
    __init__.py                      registration, preferences
    modifier.py                      modifiers, bind, automatic refresh, UI
    engine.py                        native library or Python fallback
    native.py                        ctypes binding
    core_py.py                       ReMatching, pure Python/NumPy
    diskify_py.py                    Diskify cut, pure Python
    blender_manifest.toml.in         manifest template (version, platform)
    assets/nodes.blend               "ReMatching Build" node group (Blender 4.2)
tools/make_nodes_blend.py            regenerates assets/nodes.blend
tests/test_parity.py                 native vs Python, bit for bit (both algorithms)
tests/test_blender.py                end-to-end test of a built package inside Blender
tests/meshes.py                      procedural test meshes
```

### Development

- **Parity:** `python tests/test_parity.py --lib build/<library>`. The library is
  `rematching_native.dll` on Windows, `librematching_native.so` on Linux and
  `librematching_native.dylib` on macOS.
- **Blender test:** `blender --background --factory-startup --python tests/test_blender.py -- build/rematching_remesh-*.zip`.
- **Regenerating the node asset** must be done with the oldest supported Blender:
  `blender-4.2 --background --factory-startup --python tools/make_nodes_blend.py -- addon/rematching_remesh/assets/nodes.blend`.
- **Changing an algorithm:** change the Python file and its C++ counterpart together
  (`core_py.py` with `remesh.cpp`, `diskify_py.py` with `diskify.cpp`), and keep
  `tests/test_parity.py` passing. Both evaluate floating-point expressions in the same order and
  sum sequentially. The native build disables FMA contraction to keep them bit-identical.
