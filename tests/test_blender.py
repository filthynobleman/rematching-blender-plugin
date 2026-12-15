# SPDX-License-Identifier: MIT
"""
End-to-end test of the packaged extension inside Blender (background mode).

    blender --background --factory-startup --python tests/test_blender.py -- build/rematching_remesh-*.zip
    python tests/test_blender.py build/rematching_remesh-*.zip        (bpy module from PyPI)

Covers, for ReMatching Remesh: installation, result equal to the core, live
materials, automatic refresh (settings, base mesh, modifiers above, stale
input), duplication, save/reload, files opened without the add-on, apply,
native/Python parity. For Diskify Cut: the result is a cut of the input into
disks, live materials, refresh, non-manifold input, disk input, engines, apply.
"""

import os
import sys
import tempfile
import time

import bpy
import numpy as np

argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else sys.argv[1:]
ZIP = os.path.abspath(argv[0])
failures = []


def check(cond, label):
    print(("  ok   " if cond else "  FAIL ") + label)
    if not cond:
        failures.append(label)


def mod_module():
    import importlib
    for name in list(sys.modules):
        if name.endswith("rematching_remesh.modifier"):
            return sys.modules[name]
    return importlib.import_module("bl_ext.user_default.rematching_remesh.modifier")


def pump():
    """Emulate the UI event loop: flush depsgraph updates and run the timer."""
    M = mod_module()
    for _ in range(200):
        bpy.context.evaluated_depsgraph_get().update()
        if not M._State.timer_running:
            break
        time.sleep(M.DEBOUNCE + 0.01)
        if M._process_pending() is None:
            M._State.timer_running = False
    bpy.context.evaluated_depsgraph_get().update()


def evaluated(ob):
    dg = bpy.context.evaluated_depsgraph_get()
    return ob.evaluated_get(dg)


def tri_set(me):
    P = np.empty(len(me.vertices) * 3, dtype=np.float32)
    me.vertices.foreach_get("co", P)
    P = P.reshape(-1, 3)
    out = set()
    for p in me.polygons:
        t = tuple(tuple(np.round(P[v].astype(np.float64), 4)) for v in p.vertices)
        r = t.index(min(t))
        out.add(t[r:] + t[:r])
    return out


def info(mod):
    return mod.node_group.get("rematching_info", "")


def make_suzanne():
    bpy.ops.mesh.primitive_monkey_add()
    ob = bpy.context.object
    red, blue = bpy.data.materials.new("Red"), bpy.data.materials.new("Blue")
    ob.data.materials.append(red)
    ob.data.materials.append(blue)
    for p in ob.data.polygons:
        p.material_index = 1 if p.center.x > 0 else 0
    sub = ob.modifiers.new("Subdivision", 'SUBSURF')
    sub.levels = 2
    return ob


print("Blender", bpy.app.version_string)
bpy.ops.wm.read_factory_settings(use_empty=True)
r = bpy.ops.extensions.package_install_files(filepath=ZIP, repo="user_default", enable_on_install=True)
check(r == {'FINISHED'} and hasattr(bpy.types, "OBJECT_OT_rematching_remesh_add"), "extension installs and registers")
M = mod_module()
from importlib import import_module
eng = import_module(M.__name__.rsplit(".", 1)[0] + ".engine")
print("  engine:", eng.description())
check(eng.using_native(), "native library loads")

# ---------------------------------------------------------------------------
print("[result]")
ob = make_suzanne()
t0 = time.perf_counter()
bpy.ops.object.rematching_remesh_add(target_vertices=800)
mod = ob.modifiers[-1]
print("  add + bind:", f"{time.perf_counter() - t0:.2f}s |", info(mod))
e = evaluated(ob)
# expected: run the engine directly on the modifier input
sub_off = ob.modifiers["Subdivision"]
mod.show_viewport = False
inp = evaluated(ob).to_mesh()
data = M._read_input(inp)
evaluated(ob).to_mesh_clear()
mod.show_viewport = True
res = eng.remesh(data["V"], data["T"], 800, corner_rows=data["L"])
exp = set()
for tri in res.faces:
    t = tuple(tuple(np.round(res.vertices[v].astype(np.float32).astype(np.float64), 4)) for v in tri)
    k = t.index(min(t))
    exp.add(t[k:] + t[:k])
e = evaluated(ob)
check(len(e.data.vertices) == len(res.vertices) and len(e.data.polygons) == len(res.faces),
      f"vertex/face counts equal the core ({len(e.data.vertices)}/{len(e.data.polygons)})")
check(tri_set(e.data) == exp, "triangles and positions equal the core (oriented)")
check(all(len(p.vertices) == 3 for p in e.data.polygons), "all faces are triangles")
mi = np.array([p.material_index for p in e.data.polygons])
check([m.name for m in e.data.materials] == ["Red", "Blue"] and set(mi.tolist()) == {0, 1},
      "materials and per-face indices carried")
used = getattr(mod, "is_input_used", None)
if used is not None:
    idents = [i.identifier for i in mod.node_group.interface.items_tree
              if i.in_out == 'INPUT' and i.socket_type != 'NodeSocketGeometry']
    check(all(used(i) for i in idents), "settings are not greyed out as unused (5.x)")

# ---------------------------------------------------------------------------
print("[materials are live, no recompute]")
before = info(mod)
green = bpy.data.materials.new("Green")
ob.data.materials[1] = green
pump()
check([m.name for m in evaluated(ob).data.materials] == ["Red", "Green"], "slot material switched")
bpy.context.view_layer.objects.active = ob
with bpy.context.temp_override(object=ob):
    bpy.ops.object.material_slot_add()
ob.material_slots[-1].material = bpy.data.materials["Blue"]
for p in ob.data.polygons:
    if p.center.z > 0.2:
        p.material_index = 2
ob.data.update()
pump()
e = evaluated(ob)
mi = np.array([p.material_index for p in e.data.polygons])
check([m.name for m in e.data.materials] == ["Red", "Green", "Blue"] and 2 in mi, "slot added and faces reassigned")
with bpy.context.temp_override(object=ob):
    ob.active_material_index = 0
    bpy.ops.object.material_slot_remove()
pump()
check([m.name for m in evaluated(ob).data.materials] == ["Green", "Blue"], "slot removed")
check(info(mod) == before, "no rebind was needed for material changes")

# ---------------------------------------------------------------------------
print("[automatic refresh]")
M.set_input(mod, "Target Vertices", 1500)
pump()
check(len(evaluated(ob).data.vertices) >= 1500 and "1500" not in before, "target change rebinds")
M.set_input(mod, "Isophotic Weight", 0.7)
pump()
check(len(evaluated(ob).data.vertices) >= 1500 and info(mod) != before, "isophotic weight change rebinds")
n_before = info(mod)
sub_off.levels = 1
pump()
check("(from 2012 vertices)" in info(mod), "modifier above changed -> rebind (" + info(mod) + ")")
ob.data.vertices[0].co.z += 0.2
ob.data.update()
pump()
check(info(mod) != n_before and "rematching_stale" not in evaluated(ob).data.attributes, "base mesh edit -> rebind")

# boolean with a cutter: moving the cutter is not part of the key, the
# topology changes, the node group flags the input as stale -> rebind
bpy.ops.mesh.primitive_cube_add(size=0.6, location=(0.9, 0, 0.3))
cutter = bpy.context.object
cutter.hide_set(True)
bo = ob.modifiers.new("Boolean", 'BOOLEAN')
bo.object = cutter
bpy.ops.object.select_all(action='DESELECT')
bpy.context.view_layer.objects.active = ob
with bpy.context.temp_override(object=ob):
    bpy.ops.object.modifier_move_to_index(modifier="Boolean", index=1)
pump()
k1 = info(mod)
cutter.location.x = 0.6
pump()
e = evaluated(ob)
check(info(mod) != k1 and "rematching_stale" not in e.data.attributes and len(e.data.polygons) > 0,
      "dependency moved -> stale input detected -> rebind")
ob.modifiers.remove(bo)
pump()

# ---------------------------------------------------------------------------
print("[duplicate, save, reload, no add-on, apply]")
bpy.ops.object.select_all(action='DESELECT')
ob.select_set(True)
bpy.context.view_layer.objects.active = ob
bpy.ops.object.duplicate()
ob2 = bpy.context.object
pump()
m2 = ob2.modifiers[-1]
check(m2.node_group != mod.node_group and M.get_helper(m2.node_group) != M.get_helper(mod.node_group),
      "duplicate gets its own node group and bind data")
M.set_input(m2, "Target Vertices", 300)
pump()
check(abs(len(evaluated(ob2).data.vertices) - 300) < 30 and len(evaluated(ob).data.vertices) >= 1500,
      "duplicates are independent")
ref = tri_set(evaluated(ob).data)
path = os.path.join(tempfile.gettempdir(), "rematching_test.blend")
bpy.ops.wm.save_as_mainfile(filepath=path)

bpy.ops.wm.open_mainfile(filepath=path)
ob = bpy.data.objects["Suzanne"]
mod = ob.modifiers[-1]
check(tri_set(evaluated(ob).data) == ref and not M._needs_rebind(ob, mod), "reloaded file: same result, no rebind")

addon_name = [a for a in bpy.context.preferences.addons.keys() if "rematching" in a][0]
bpy.ops.preferences.addon_disable(module=addon_name)
bpy.ops.wm.open_mainfile(filepath=path)
check(not hasattr(bpy.types, "OBJECT_OT_rematching_remesh_add"), "add-on disabled")
check(tri_set(evaluated(bpy.data.objects["Suzanne"]).data) == ref, "file opened WITHOUT the add-on shows the same result")
bpy.ops.preferences.addon_enable(module=addon_name)
M = mod_module()
bpy.ops.wm.open_mainfile(filepath=path)

ob = bpy.data.objects["Suzanne"]
mod = ob.modifiers[-1]
# native vs Python engine
eng = import_module(M.__name__.rsplit(".", 1)[0] + ".engine")
eng.set_allow_native(False)
bpy.context.view_layer.objects.active = ob
with bpy.context.temp_override(object=ob):
    bpy.ops.object.rematching_remesh_refresh(modifier=mod.name)
check(tri_set(evaluated(ob).data) == ref, "Python engine gives the same result as the native one")
eng.set_allow_native(True)

bpy.context.view_layer.objects.active = ob
n_eval = len(evaluated(ob).data.vertices)
with bpy.context.temp_override(object=ob):
    for m in [m.name for m in ob.modifiers]:
        bpy.ops.object.modifier_apply(modifier=m)
pump()
check(len(ob.data.vertices) == n_eval and [m.name for m in ob.data.materials] == ["Green", "Blue"],
      "apply bakes the result with its materials")
left = [ng.name for ng in bpy.data.node_groups if ng.get("rematching_wrapper") is not None]
check(len(left) == 1, f"node groups of the applied modifier purged (left: {left}, used by the duplicate)")


# ===========================================================================
print("[diskify cut]")
import collections


def topo(me):
    cnt = collections.Counter(k for p in me.polygons for k in p.edge_keys)
    V, E, F = len(me.vertices), len(me.edges), len(me.polygons)
    return dict(V=V, E=E, F=F, chi=V - E + F, boundary=sum(1 for c in cnt.values() if c == 1),
                nonmanifold=sum(1 for c in cnt.values() if c > 2))


def positions(me):
    P = np.empty(len(me.vertices) * 3, dtype=np.float32)
    me.vertices.foreach_get("co", P)
    return set(map(tuple, np.round(P.reshape(-1, 3).astype(np.float64), 5)))


bpy.ops.wm.read_factory_settings(use_empty=True)
bpy.ops.preferences.addon_enable(module=addon_name)
M = mod_module()
eng = import_module(M.__name__.rsplit(".", 1)[0] + ".engine")
bpy.ops.mesh.primitive_torus_add(major_segments=48, minor_segments=16)
ob = bpy.context.object
ob.data.materials.append(bpy.data.materials.new("Red"))
before_t = topo(ob.data)
bpy.ops.object.diskify_cut_add()
mod = ob.modifiers[-1]
check(M.get_input(mod, "Initial Samples") == 5 and M.get_input(mod, "Cut Weights") == 0
      and M.get_input(mod, "Keep Polygons") is False, "defaults: 5 initial samples, Boundary Length, triangulate")
e = evaluated(ob)
t = topo(e.data)
print("  ", info(mod), "|", t)
check(t["chi"] == 1 and t["nonmanifold"] == 0 and t["boundary"] > 0 and info(mod).endswith(" s")
      and ", 1 disk" in info(mod), "torus (genus 1) is cut into one disk")
check(positions(e.data) == positions(ob.data), "output vertices are exactly the input vertices (duplicated along the cut)")
check(t["F"] == 2 * before_t["F"] and all(len(p.vertices) == 3 for p in e.data.polygons)
      and "UVMap" in e.data.uv_layers, "faces triangulated before the cut, UVs kept")
data = M._read_input(ob.data)
res = eng.diskify(data["V"], data["T"], num_samples=5, sub_samples=5)
check(len(e.data.vertices) == len(res.output_source), f"vertex count equals the core ({len(res.output_source)})")

M.set_input(mod, "Keep Polygons", True)
pump()
e = evaluated(ob)
t = topo(e.data)
print("  ", info(mod), "|", t)
res = eng.diskify(data["V"], data["corner_vertices"], face_sizes=data["face_sizes"], num_samples=5, sub_samples=5)
check(t["chi"] == 1 and t["nonmanifold"] == 0 and t["F"] == before_t["F"]
      and all(len(p.vertices) == 4 for p in e.data.polygons)
      and len(e.data.vertices) == len(res.output_source), "Keep Polygons: dual graph over the quads, quads kept, one disk")

M.set_input(mod, "Cut Weights", 1)
pump()
check(M.get_input(mod, "Cut Weights") == 1, "Cut Weights menu set to Angular")
e = evaluated(ob)
t = topo(e.data)
print("  ", info(mod), "|", t)
res = eng.diskify(data["V"], data["corner_vertices"], face_sizes=data["face_sizes"], num_samples=5, sub_samples=5,
                  cut_metric=1)
check(t["chi"] == 1 and len(e.data.vertices) == len(res.output_source), "angular cut weights -> recompute, one disk")
M.set_input(mod, "Cut Weights", 0)
M.set_input(mod, "Keep Polygons", False)
pump()

before = info(mod)
ob.data.materials[0] = bpy.data.materials.new("Green")
bpy.context.view_layer.objects.active = ob
with bpy.context.temp_override(object=ob):
    bpy.ops.object.material_slot_add()
ob.material_slots[-1].material = bpy.data.materials.new("Blue")
for p in ob.data.polygons:
    p.material_index = 1 if p.center.z > 0 else 0
ob.data.update()
pump()
e = evaluated(ob)
mi = {p.material_index for p in e.data.polygons}
check([m.name for m in e.data.materials] == ["Green", "Blue"] and mi == {0, 1} and info(mod) == before,
      "materials are live on the cut surface, no recompute")

M.set_input(mod, "Initial Samples", 9)
pump()
k9 = info(mod)
check(k9 != before and topo(evaluated(ob).data)["chi"] == 1, "initial samples change -> recompute, still a disk")
M.set_input(mod, "Isophotic Weight", 1.0)
pump()
check(info(mod) != k9 and topo(evaluated(ob).data)["chi"] == 1, "isophotic weight 1 -> recompute, still a disk")
ref = topo(evaluated(ob).data)
eng.set_allow_native(False)
with bpy.context.temp_override(object=ob):
    bpy.ops.object.rematching_remesh_refresh(modifier=mod.name)
check(topo(evaluated(ob).data) == ref, "Python engine gives the same cut")
eng.set_allow_native(True)

# non-manifold input: a fin of three faces on one edge and a bow-tie vertex
verts = [(0, 0, 0), (1, 0, 0), (0.5, 1, 0), (0.5, -1, 0), (0.5, 0, 1),     # fin around edge 0-1
         (2, 0, 0), (3, 1, 0), (3, -1, 0)]                                  # bow-tie at vertex 1
faces = [(0, 1, 2), (1, 0, 3), (0, 1, 4), (1, 6, 5), (1, 5, 7)]
me = bpy.data.meshes.new("nm")
me.from_pydata(verts, [], faces)
nm = bpy.data.objects.new("nm", me)
bpy.context.collection.objects.link(nm)
bpy.ops.object.select_all(action='DESELECT')
nm.select_set(True)
bpy.context.view_layer.objects.active = nm
check(topo(me)["nonmanifold"] == 1, "test mesh has a non-manifold edge")
bpy.ops.object.diskify_cut_add()
t = topo(evaluated(nm).data)
print("  ", info(nm.modifiers[-1]), "|", t)
check(t["nonmanifold"] == 0 and t["F"] == 5, "non-manifold edge is pre-cut, the result is manifold")

# a closed tetrahedron with a fin on one edge: the faces around the pre-cut
# edge stay connected, so the pre-cut is extended to another edge
verts = [(0, 0, 0), (1, 0, 0), (0.5, 1, 0), (0.5, 0.4, 1), (0.5, -1, 0.5)]
faces = [(0, 1, 2), (1, 0, 3), (0, 2, 3), (2, 1, 3), (0, 1, 4)]
me = bpy.data.meshes.new("tf")
me.from_pydata(verts, [], faces)
tf = bpy.data.objects.new("tf", me)
bpy.context.collection.objects.link(tf)
bpy.ops.object.select_all(action='DESELECT')
tf.select_set(True)
bpy.context.view_layer.objects.active = tf
bpy.ops.object.diskify_cut_add()
t = topo(evaluated(tf).data)
print("  ", info(tf.modifiers[-1]), "|", t)
check(t["nonmanifold"] == 0 and t["chi"] == 2 and "2 disks" in info(tf.modifiers[-1]),
      "extended pre-cut: tetrahedron opened into a disk, fin separated")

# an input that is already a disk is returned unchanged
bpy.ops.mesh.primitive_grid_add(x_subdivisions=8, y_subdivisions=8)
g = bpy.context.object
tg = topo(g.data)
bpy.ops.object.diskify_cut_add(keep_polygons=True)
check(info(g.modifiers[-1]).startswith("already a disk") and topo(evaluated(g).data) == tg,
      "disk input is returned unchanged (Keep Polygons)")
M.set_input(g.modifiers[-1], "Keep Polygons", False)
pump()
t = topo(evaluated(g).data)
check(info(g.modifiers[-1]).startswith("already a disk") and t["V"] == tg["V"] and t["F"] == 2 * tg["F"],
      "disk input is only triangulated")

bpy.ops.object.select_all(action='DESELECT')
ob.select_set(True)
bpy.context.view_layer.objects.active = ob
n_eval = topo(evaluated(ob).data)
with bpy.context.temp_override(object=ob):
    bpy.ops.object.modifier_apply(modifier=mod.name)
check(topo(ob.data) == n_eval, "apply bakes the cut")

print("RESULT:", "ALL PASSED" if not failures else f"{len(failures)} FAILED: {failures}")
sys.stdout.flush()
os._exit(0 if not failures else 1)
