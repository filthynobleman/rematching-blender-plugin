# Changelog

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
