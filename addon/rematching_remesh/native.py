# SPDX-License-Identifier: MIT
"""
ctypes binding of the native ReMatching library (native/include/rematching/rematching.h).

The library exposes a plain C API, so the same binary works with every Python
version shipped by Blender. It is looked up in the ``lib`` folder next to this
file. If it is missing or cannot be loaded, ``available()`` is False and the
add-on falls back to the pure Python implementation.
"""

import ctypes
import os
import sys

import numpy as np

API_VERSION = 2

_LIB_NAMES = {
    "win32": "rematching_native.dll",
    "darwin": "librematching_native.dylib",
}

_lib = None
_load_error = None

_PROGRESS = ctypes.CFUNCTYPE(None, ctypes.c_double, ctypes.c_void_p)


def library_path():
    name = _LIB_NAMES.get(sys.platform, "librematching_native.so")
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "lib", name)


def _load():
    global _lib, _load_error
    if _lib is not None or _load_error is not None:
        return _lib
    path = library_path()
    try:
        if not os.path.isfile(path):
            raise OSError(f"not found: {path}")
        lib = ctypes.CDLL(path)
        lib.rm_api_version.restype = ctypes.c_int32
        lib.rm_api_version.argtypes = []
        if lib.rm_api_version() != API_VERSION:
            raise OSError(f"API version {lib.rm_api_version()} != {API_VERSION}")
        P = ctypes.c_void_p
        lib.rm_remesh.restype = P
        lib.rm_remesh.argtypes = [P, ctypes.c_int64, P, ctypes.c_int64, P, ctypes.c_int32,
                                  ctypes.c_int64, ctypes.c_int32, ctypes.c_int32,
                                  ctypes.c_double, ctypes.c_double, ctypes.c_int32,
                                  ctypes.c_uint32, _PROGRESS, P, ctypes.c_char_p,
                                  ctypes.c_int32]
        lib.rm_result_sizes.restype = None
        lib.rm_result_sizes.argtypes = [P] + [ctypes.POINTER(ctypes.c_int64)] * 4 + \
            [ctypes.POINTER(ctypes.c_int32)]
        lib.rm_result_copy.restype = None
        lib.rm_result_copy.argtypes = [P, P, P, P, P, P]
        lib.rm_result_free.restype = None
        lib.rm_result_free.argtypes = [P]
        lib.rm_diskify.restype = P
        lib.rm_diskify.argtypes = [P, ctypes.c_int64, P, P, ctypes.c_int64, ctypes.c_int64,
                                   ctypes.c_int64, ctypes.c_double, ctypes.c_int32, ctypes.c_uint32,
                                   _PROGRESS, P, ctypes.c_char_p, ctypes.c_int32]
        lib.rm_diskify_sizes.restype = None
        lib.rm_diskify_sizes.argtypes = [P] + [ctypes.POINTER(ctypes.c_int64)] * 4 + \
            [ctypes.POINTER(ctypes.c_int32)]
        lib.rm_diskify_copy.restype = None
        lib.rm_diskify_copy.argtypes = [P, P, P]
        lib.rm_diskify_free.restype = None
        lib.rm_diskify_free.argtypes = [P]
        _lib = lib
    except Exception as ex:          # any failure means "use the fallback"
        _load_error = str(ex)
    return _lib


def available():
    return _load() is not None


def load_error():
    _load()
    return _load_error


def _progress_callback(progress):
    if progress is None:
        return _PROGRESS()

    def _cb(x, _user):
        try:
            progress(x)
        except Exception:
            pass
    return _PROGRESS(_cb)


class NativeResult:
    __slots__ = ("vertices", "faces", "corner_rows", "recipe_idx", "recipe_w",
                 "num_samples", "iterations")


def _ptr(a):
    return a.ctypes.data_as(ctypes.c_void_p)


def remesh(vertices, faces, num_samples, *, corner_rows=None, resample=False,
           clean_small_components=True, area_fraction=1e-2, isophotic_weight=0.0,
           max_flat_union_iterations=200, seed=0, progress=None):
    """Same interface and results as core_py.remesh."""
    lib = _load()
    if lib is None:
        raise RuntimeError(f"native library unavailable: {_load_error}")
    V = np.ascontiguousarray(vertices, dtype=np.float64).reshape(-1, 3)
    F = np.ascontiguousarray(faces, dtype=np.int64).reshape(-1, 3)
    if corner_rows is not None:
        R = np.ascontiguousarray(corner_rows, dtype=np.int64).reshape(len(F), -1)
        width = R.shape[1]
    else:
        R = None
        width = 0

    if progress is not None:
        def _cb(x, _user):
            try:
                progress(x)
            except Exception:
                pass
        cb = _PROGRESS(_cb)
    else:
        cb = _PROGRESS()
    err = ctypes.create_string_buffer(512)
    handle = lib.rm_remesh(_ptr(V), len(V), _ptr(F), len(F),
                           _ptr(R) if R is not None else None, width,
                           int(num_samples), int(bool(resample)),
                           int(bool(clean_small_components)), float(area_fraction),
                           float(isophotic_weight), int(max_flat_union_iterations),
                           int(seed) & 0xFFFFFFFF, cb, None, err, len(err))
    if not handle:
        raise RuntimeError("native remesh failed: " + err.value.decode(errors="replace"))
    try:
        nv, nf, ns, it = (ctypes.c_int64() for _ in range(4))
        w = ctypes.c_int32()
        lib.rm_result_sizes(handle, ctypes.byref(nv), ctypes.byref(nf), ctypes.byref(ns),
                            ctypes.byref(it), ctypes.byref(w))
        out = NativeResult()
        out.vertices = np.empty((nv.value, 3), dtype=np.float64)
        out.faces = np.empty((nf.value, 3), dtype=np.int64)
        out.corner_rows = np.empty((nf.value, w.value), dtype=np.int64)
        out.recipe_idx = np.empty((nv.value, 3), dtype=np.int64)
        out.recipe_w = np.empty((nv.value, 3), dtype=np.float64)
        lib.rm_result_copy(handle, _ptr(out.vertices), _ptr(out.faces), _ptr(out.corner_rows),
                           _ptr(out.recipe_idx), _ptr(out.recipe_w))
        out.num_samples = ns.value
        out.iterations = it.value
        return out
    finally:
        lib.rm_result_free(handle)


class NativeDiskifyResult:
    __slots__ = ("corner_ids", "output_source", "num_regions", "num_cut_edges", "was_disk")


def diskify(vertices, faces, face_sizes=None, num_samples=5, sub_samples=5, isophotic_weight=0.0,
            cut_metric=0, seed=0, progress=None):
    """Same interface and results as diskify_py.diskify."""
    lib = _load()
    if lib is None:
        raise RuntimeError(f"native library unavailable: {_load_error}")
    V = np.ascontiguousarray(vertices, dtype=np.float64).reshape(-1, 3)
    F = np.ascontiguousarray(faces, dtype=np.int64).ravel()
    if face_sizes is None:
        if len(F) % 3:
            raise ValueError("triangle list length is not a multiple of 3")
        S, n_faces = None, len(F) // 3
    else:
        S = np.ascontiguousarray(face_sizes, dtype=np.int64).ravel()
        n_faces = len(S)
        if int(S.sum()) != len(F) or (len(S) and S.min() < 0):
            raise ValueError("face sizes do not match the face vertex list")
    cb = _progress_callback(progress)
    err = ctypes.create_string_buffer(512)
    handle = lib.rm_diskify(_ptr(V), len(V), _ptr(F), None if S is None else _ptr(S), n_faces,
                            int(num_samples), int(sub_samples), float(isophotic_weight),
                            int(cut_metric), int(seed) & 0xFFFFFFFF, cb, None, err, len(err))
    if not handle:
        raise RuntimeError("native diskify failed: " + err.value.decode(errors="replace"))
    try:
        nf, nv, nr, nc = (ctypes.c_int64() for _ in range(4))
        disk = ctypes.c_int32()
        lib.rm_diskify_sizes(handle, ctypes.byref(nf), ctypes.byref(nv), ctypes.byref(nr),
                             ctypes.byref(nc), ctypes.byref(disk))
        out = NativeDiskifyResult()
        out.corner_ids = np.empty(nf.value, dtype=np.int64)
        out.output_source = np.empty(nv.value, dtype=np.int64)
        lib.rm_diskify_copy(handle, _ptr(out.corner_ids), _ptr(out.output_source))
        out.num_regions = nr.value
        out.num_cut_edges = nc.value
        out.was_disk = bool(disk.value)
        return out
    finally:
        lib.rm_diskify_free(handle)
