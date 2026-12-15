# SPDX-License-Identifier: MIT
"""
Native vs Python parity (remeshing and Diskify cut): both implementations
must return bit-identical results. Run after building (the library must be in addon/rematching_remesh/lib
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
    import diskify_py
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
    print(f"remesh:  {cases - failures}/{cases} cases bit-identical; Python {t_py:.1f} s, native {t_nat:.2f} s")

    # ---- Diskify cut ----------------------------------------------------------
    d_cases = d_fail = 0
    t_py = t_nat = 0.0
    settings = ((3, 2), (5, 5)) if args.quick else ((3, 2), (5, 5), (9, 3))
    isos = (0.0, 1.0) if args.quick else (0.0, 0.5, 1.0)
    cases_list = [(name, V, F, None) for name, V, F in meshes.all_meshes()]
    cases_list += [(name, V, *meshes.flatten(F)) for name, V, F in meshes.all_polygon_meshes()]
    for name, V, F, S in cases_list:
        for (n, d), iso, metric in itertools.product(settings, isos, (0, 1)):
            kw = dict(face_sizes=S, num_samples=n, sub_samples=d, isophotic_weight=iso, cut_metric=metric)
            t0 = time.perf_counter()
            a = diskify_py.diskify(V, F, **kw)
            t1 = time.perf_counter()
            b = native.diskify(V, F, **kw)
            t2 = time.perf_counter()
            t_py += t1 - t0
            t_nat += t2 - t1
            d_cases += 1
            same = (np.array_equal(a.corner_ids, b.corner_ids)
                    and np.array_equal(a.output_source, b.output_source)
                    and (a.num_regions, a.num_cut_edges, a.was_disk)
                    == (b.num_regions, b.num_cut_edges, b.was_disk))
            if not same:
                d_fail += 1
                print(f"MISMATCH diskify {name} n={n} d={d} iso={iso} metric={metric}: py regions={a.num_regions} "
                      f"cuts={a.num_cut_edges} | native regions={b.num_regions} cuts={b.num_cut_edges}")
    print(f"diskify: {d_cases - d_fail}/{d_cases} cases bit-identical; Python {t_py:.1f} s, native {t_nat:.2f} s")
    return 1 if (failures or d_fail) else 0


if __name__ == "__main__":
    sys.exit(main())
