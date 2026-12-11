# ReMatching Remesh for Blender

A Blender modifier that remeshes a surface to a **target number of vertices** with the
algorithm from *ReMatching: Low-Resolution Representations for Scalable Shape
Correspondence* (F. Maggioli, D. Baieri, E. Rodolà, S. Melzi —
[arXiv:2305.09274](https://arxiv.org/abs/2305.09274),
[reference implementation](https://github.com/filthynobleman/rematching)).

- Works as a regular modifier: reorder it, toggle it, apply it, duplicate the object.
- **Same output as the reference C++ program.** It produces the same vertices and oriented
  triangles, with and without uniform resampling.
- **Fast native core** (C++17, no third-party libraries) with a pure Python fallback.
  Both give bit-identical results.
- **Materials stay live:** adding, removing, editing or reassigning materials shows up on the
  remeshed surface immediately.
- Supports Blender **4.2 LTS and later**; tested on 4.2, 4.5 and 5.3.

> [!WARNING]
> **This repository is AI-assisted code.** The plugin was designed and written with substantial
> help from an AI coding assistant (Claude, by Anthropic), under human direction. It has been tested,
> as described under [Development](#development), but parts of it may not have been fully reviewed
> by a person. Review the code and test it on your own data before relying on it.

## Download

Prebuilt packages for Windows, Linux and macOS are attached to each
[GitHub release](../../releases) as `rematching_remesh-<version>-<platform>.zip`. They are
built by `.github/workflows/release.yml`. To build the package yourself instead, see below.

## Building

Requirements:
- CMake ≥ 3.20 and a C++17 compiler: Visual Studio 2019/2022 on Windows, GCC or Clang on
  Linux, Xcode command-line tools on macOS.
- No other dependency.

```sh
git clone https://github.com/filthynobleman/rematching-blender-plugin.git
cd rematching-blender-plugin
cmake -S . -B build
cmake --build build --config Release
```

The build produces `build/rematching_remesh-<version>-<platform>.zip`, for example
`rematching_remesh-0.1.0-windows_x64.zip`. The package targets the platform it was built on:
Windows x64/arm64, Linux x64/arm64 or macOS arm64/x64.

Optional: run `ctest --test-dir build -C Release` to check the native library against the
Python implementation. This needs Python 3 with NumPy.

## Installing

In Blender:  
> *Edit → Preferences → Get Extensions → ▾ → Install from Disk…*

then pick the zip.

## Using it

Select a mesh and choose *Properties → Modifiers → Add Modifier → Generate → ReMatching Remesh*.

| Setting | Meaning |
|---|---|
| **Target Vertices** | Number of vertices of the result. It can be slightly higher, because samples are added until every Voronoi cell, and every union of 2 or 3 adjacent cells, is a topological disk. This preserves the topology. Clean-up can remove a few vertices from degenerate parts. |
| **Uniform Resampling** | Splits long edges first, for a more uniform result (the `-r` option of the reference program). |
| **Remove Small Parts** | Removes connected parts with less than 1 % of the total area or with 3 triangles or fewer. This is the reference clean-up. |
| **Isophotic Weight** | 0–1, default 0. Sets the edge weight used to measure distances: `(1 − t)·length / mean edge length + t·angle between the vertex normals`. At **0** it is the plain edge length, as in the reference. At **1** it is the true isophotic distance plus `1e-6 × length / mean edge length`, which only breaks ties on flat areas. Higher values put more vertices where the surface bends. |

Below the modifier list, a box shows the size of the last result, the time it took, and the
engine in use (native or Python). Its ⟳ button forces a refresh. *Preferences → Add-ons →
ReMatching Remesh* can disable the native library.

### When the remeshing is recomputed

- **Automatically:** when a setting changes, when the base mesh is edited (on leaving Edit Mode),
  or when a modifier above it changes.
- **Automatically, through a check in the node tree:** when the geometry entering the modifier
  no longer matches the stored result, for example after a cutter used by a Boolean above it moved.
- **Never for materials.** They are taken live from the input.
- **Manual (⟳):** after a change elsewhere that moves the input without changing its topology,
  for example an object used by a displacement modifier above. Until then the previous
  connectivity follows the new positions.

### Limitations (0.1)

- **Animation is not supported.** The connectivity is not recomputed during playback. Any
  behaviour on animated or deforming inputs is unspecified.
- Modifiers above must produce the same topology in the viewport and in the final render. For
  example, a Subdivision modifier above needs its *Render* levels equal to its *Viewport* levels.
  Otherwise the render shows the un-remeshed input.
- Corner data such as UVs comes from the corners of the source face of each triangle, not from
  the exact sample points. Vertex data such as vertex groups is averaged over the welded corners.
  Positions are exact.

## How it works

Python add-ons cannot register native modifier types, so the modifier is a Geometry Nodes
modifier. The work is split in two:

1. **Bind** (Python + native library). The algorithm runs once on the geometry entering the
   modifier. Its result is stored as attributes of a hidden, vertex-only helper mesh:
   - which input face produces each output triangle, and which of its corners;
   - the output vertex id of each corner;
   - for each output vertex, a recipe of up to three input vertices and weights.
2. **Build** (Geometry Nodes, every evaluation). The *ReMatching Build* node group
   (`addon/rematching_remesh/assets/nodes.blend`):
   - copies the live input faces;
   - gives their corners the stored output ids;
   - welds corners with the same id;
   - places each vertex by its recipe.

   Because the output faces are copies of input faces, materials and other face and corner data
   come straight from the input. If the input does not match the bind data, the input passes
   through, tagged `rematching_stale`, and the add-on rebinds.

The node group is stored in a `.blend` file saved with Blender 4.2. Newer versions load it
through Blender's own file versioning. Files therefore show the remeshed result even where the
add-on is not installed. Nodes that behave differently across versions are avoided on purpose:
Duplicate Elements, for instance, drops materials in Blender 4.x.

### Fidelity to the reference implementation

The pipeline mirrors the reference `Remesh` program:
1. Manifold repair.
2. Optional resampling.
3. Geodesic Voronoi farthest-point sampling.
4. Flat-union refinement.
5. Reconstruction.
6. Clean-up.

The first sample (`std::mt19937(0)` with libstdc++'s `uniform_int_distribution`), the heap
tie-breaking of `cut::MinHeap` and the edge-length arithmetic are reproduced exactly.

There are three deliberate differences, all for robustness:
- Loose vertices are ignored. In the reference code they would use up samples.
- The tolerance for merging duplicate vertices is `1e-4 ×` the bounding-box diagonal, not an
  absolute `1e-4`.
- If a triangle could be produced with both orientations, only the more frequent one is kept.

The barycentric weight map (`.mat`) and the evaluation metrics of the reference program are not
part of the modifier.

## Repository layout

```
CMakeLists.txt                       build + packaging for the host platform
.github/workflows/release.yml        builds every platform and publishes a release on a tag push
native/include/rematching/rematching.h   plain C API of the native library
native/src/remesh.cpp                C++ implementation (mirrors core_py.py)
native/src/c_api.cpp                 C API
addon/rematching_remesh/             the Blender extension
    __init__.py                      registration, preferences
    modifier.py                      modifier, bind, automatic refresh, UI
    engine.py                        native library or Python fallback
    native.py                        ctypes binding
    core_py.py                       pure Python/NumPy implementation
    blender_manifest.toml.in         manifest template (version, platform)
    assets/nodes.blend               "ReMatching Build" node group (Blender 4.2)
tools/make_nodes_blend.py            regenerates assets/nodes.blend
tests/test_parity.py                 native vs Python, bit for bit
tests/test_blender.py                end-to-end test of a built package inside Blender
tests/meshes.py                      procedural test meshes
```

## Development

- **Parity:** `python tests/test_parity.py --lib build/<library>`. The library is
  `rematching_native.dll` on Windows, `librematching_native.so` on Linux and
  `librematching_native.dylib` on macOS.
- **Blender test:** `blender --background --factory-startup --python tests/test_blender.py -- build/rematching_remesh-*.zip`.
- **Regenerating the node asset** must be done with the oldest supported Blender:
  `blender-4.2 --background --factory-startup --python tools/make_nodes_blend.py -- addon/rematching_remesh/assets/nodes.blend`.
- **Changing the algorithm:** change `core_py.py` and `native/src/remesh.cpp` together and keep
  `tests/test_parity.py` passing. Both evaluate floating-point expressions in the same order and
  sum sequentially. The native build disables FMA contraction to keep them bit-identical.
