# SPDX-License-Identifier: MIT
"""
Native vs Python parity: both implementations must return bit-identical
results. Run after building (the library must be in addon/rematching_remesh/lib
or given with --lib):

    python tests/test_parity.py [--lib path/to/library] [--quick]
"""

import argparse
import itertools
import os
import shutil
import sys
import time

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
# Import core_py and native as plain modules: importing the package would run
# its __init__.py, which needs Blender's bpy. This test must run without Blender.
sys.path.insert(0, os.path.join(HERE, "..", "addon", "rematching_remesh"))
sys.path.insert(0, HERE)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--lib", help="native library to test (copied next to the add-on)")
    ap.add_argument("--quick", action="store_true")
    args = ap.parse_args()

    import core_py
    import native
    if args.lib:
        dst = native.library_path()
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy(args.lib, dst)
    if not native.available():
        print("native library not available:", native.load_error())
        return 1
    import meshes

    targets = (20, 150) if args.quick else (12, 60, 300, 1200)
    failures = 0
    cases = 0
    t_py = t_nat = 0.0
    for name, V, F in meshes.all_meshes():
        rows = np.arange(3 * len(F), dtype=np.int64).reshape(-1, 3)
        for n, rs, iso, clean in itertools.product(targets, (False, True), (0.0, 0.4, 1.0), (True, False)):
            kw = dict(corner_rows=rows, resample=rs, isophotic_weight=iso, clean_small_components=clean)
            t0 = time.perf_counter()
            a = core_py.remesh(V, F, n, **kw)
            t1 = time.perf_counter()
            b = native.remesh(V, F, n, **kw)
            t2 = time.perf_counter()
            t_py += t1 - t0
            t_nat += t2 - t1
            cases += 1
            same = all(np.array_equal(getattr(a, k), getattr(b, k)) for k in
                       ("vertices", "faces", "corner_rows", "recipe_idx", "recipe_w")) \
                and a.num_samples == b.num_samples and a.iterations == b.iterations
            if not same:
                failures += 1
                print(f"MISMATCH {name} n={n} resample={rs} iso={iso} clean={clean}: "
                      f"py V={len(a.vertices)} F={len(a.faces)} | native V={len(b.vertices)} F={len(b.faces)}")
    print(f"{cases - failures}/{cases} cases bit-identical; Python {t_py:.1f} s, native {t_nat:.2f} s")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
