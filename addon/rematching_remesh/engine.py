# SPDX-License-Identifier: MIT
"""
Selects the implementation of the remeshing algorithm: the native library
when it is available (and allowed), otherwise the pure Python fallback.
Both produce identical results.
"""

import os

from . import core_py
from . import diskify_py
from . import native

_allow_native = os.environ.get("REMATCHING_FORCE_PYTHON", "") == ""


def set_allow_native(allow):
    global _allow_native
    _allow_native = bool(allow)


def using_native():
    return _allow_native and native.available()


def description():
    if using_native():
        return "native library"
    if not _allow_native:
        return "Python (native library disabled in the preferences)"
    return f"Python fallback (native library unavailable: {native.load_error()})"


def remesh(vertices, faces, num_samples, **kwargs):
    if using_native():
        return native.remesh(vertices, faces, num_samples, **kwargs)
    return core_py.remesh(vertices, faces, num_samples, **kwargs)


def diskify(vertices, faces, **kwargs):
    if using_native():
        return native.diskify(vertices, faces, **kwargs)
    return diskify_py.diskify(vertices, faces, **kwargs)
