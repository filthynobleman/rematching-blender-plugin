# SPDX-License-Identifier: MIT
"""
The "ReMatching Remesh" modifier.

Python cannot define native modifier types, so the modifier is a Geometry
Nodes modifier whose small per-modifier node group exposes the settings and
calls the shared "ReMatching Build" group (assets/nodes.blend):

    Group Input --> ReMatching Build (Geometry, Bind Data = helper object) --> Group Output

The work is split in two:

* binding (Python + native library): the remeshing algorithm runs once on
  the geometry entering the modifier and stores the connectivity of the
  result ("bind data") as attributes of a hidden, vertex-only helper mesh;
* building (Geometry Nodes, every evaluation): the remeshed surface is made
  from copies of the live input faces, so materials, UVs and other
  attributes follow the input immediately.

The bind is refreshed automatically when the settings, the base mesh or the
modifiers above change (and when the input no longer matches the bind data,
which the node group reports with the "rematching_stale" attribute). The
Refresh button forces it.
"""

import os
import time

import bpy
import numpy as np

from . import engine

WRAP_TAG = "rematching_wrapper"     # custom property on the per-modifier groups
BUILD_TAG = "rematching_build_version"
BUILD_NAME = "ReMatching Build"
BUILD_VERSION = 1
KEY = "rematching_key"
INFO = "rematching_info"
STALE_GUARD = "rematching_stale_key"
MOD_NAME = "ReMatching Remesh"

IN_TARGET = "Target Vertices"
IN_RESAMPLE = "Uniform Resampling"
IN_CLEAN = "Remove Small Parts"
IN_ISO = "Isophotic Weight"
SETTINGS = (IN_TARGET, IN_RESAMPLE, IN_CLEAN, IN_ISO)
DEFAULTS = {IN_TARGET: 1000, IN_RESAMPLE: False, IN_CLEAN: True, IN_ISO: 0.0}

DEBOUNCE = 0.25
ASSET = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "nodes.blend")


class _State:
    busy = False            # True while the add-on edits data itself
    pending = {}            # (object name, modifier name) -> time of request
    timer_running = False


# -----------------------------------------------------------------------------
#   Node groups and helper object
# -----------------------------------------------------------------------------

def is_rematching_modifier(mod):
    return (mod is not None and mod.type == 'NODES' and mod.node_group is not None
            and mod.node_group.get(WRAP_TAG) is not None)


def _build_node(wrapper):
    for node in wrapper.nodes:
        if node.bl_idname == "GeometryNodeGroup" and node.node_tree is not None \
                and node.node_tree.get(BUILD_TAG) is not None:
            return node
    return None


def get_helper(wrapper):
    node = _build_node(wrapper)
    if node is None:
        return None
    for s in node.inputs:
        if s.name == "Bind Data":
            return s.default_value
    return None


def _set_helper(wrapper, helper):
    for s in _build_node(wrapper).inputs:
        if s.name == "Bind Data":
            s.default_value = helper


def build_group():
    """The shared "ReMatching Build" group, appended from the asset if needed."""
    for ng in bpy.data.node_groups:
        if ng.get(BUILD_TAG) == BUILD_VERSION and ng.library is None:
            return ng
    before = set(bpy.data.node_groups)
    with bpy.data.libraries.load(ASSET, link=False) as (src, dst):
        if BUILD_NAME not in src.node_groups:
            raise RuntimeError(f"{BUILD_NAME!r} missing from {ASSET}")
        dst.node_groups = [BUILD_NAME]
    for ng in bpy.data.node_groups:
        if ng not in before and ng.get(BUILD_TAG) == BUILD_VERSION:
            ng.use_fake_user = False
            return ng
    raise RuntimeError("could not load the ReMatching node group")


def _socket_identifier(ng, name):
    for item in ng.interface.items_tree:
        if item.item_type == 'SOCKET' and item.in_out == 'INPUT' and item.name == name:
            return item.identifier
    return None


def get_input(mod, name):
    ident = _socket_identifier(mod.node_group, name)
    if ident is None:
        return DEFAULTS[name]
    props = getattr(mod, "properties", None)                 # Blender 5.x
    if props is not None and hasattr(props, "inputs"):
        sock = getattr(props.inputs, ident, None)
        if sock is not None:
            return sock.value
    try:
        return mod[ident]                                    # Blender 4.x
    except KeyError:
        return DEFAULTS[name]


def set_input(mod, name, value):
    ident = _socket_identifier(mod.node_group, name)
    props = getattr(mod, "properties", None)
    if props is not None and hasattr(props, "inputs"):
        sock = getattr(props.inputs, ident, None)
        if sock is not None:
            sock.value = value
            mod.id_data.update_tag()
            return
    mod[ident] = value
    mod.id_data.update_tag()


def _new_helper(obj_name):
    name = ".ReMatching Bind " + obj_name
    me = bpy.data.meshes.new(name)
    ob = bpy.data.objects.new(name, me)
    ob.hide_viewport = True
    ob.hide_render = True
    return ob


def create_wrapper(obj, target):
    build = build_group()
    ng = bpy.data.node_groups.new(MOD_NAME, "GeometryNodeTree")
    ng[WRAP_TAG] = 1
    if hasattr(ng, "is_modifier"):
        ng.is_modifier = True
    iface = ng.interface
    iface.new_socket("Geometry", in_out='INPUT', socket_type='NodeSocketGeometry')
    s = iface.new_socket(IN_TARGET, in_out='INPUT', socket_type='NodeSocketInt')
    s.default_value = target
    s.min_value = 4
    s.max_value = 10_000_000
    s.description = ("Number of vertices of the remeshed surface. The result can have slightly "
                     "more, since vertices are added to preserve the topology")
    s = iface.new_socket(IN_RESAMPLE, in_out='INPUT', socket_type='NodeSocketBool')
    s.default_value = False
    s.description = "Split long edges before remeshing, for a more uniform result"
    s = iface.new_socket(IN_CLEAN, in_out='INPUT', socket_type='NodeSocketBool')
    s.default_value = True
    s.description = ("Remove connected parts smaller than 1% of the total area "
                     "(clean-up of the reference implementation)")
    s = iface.new_socket(IN_ISO, in_out='INPUT', socket_type='NodeSocketFloat')
    s.subtype = 'FACTOR'
    s.default_value = 0.0
    s.min_value = 0.0
    s.max_value = 1.0
    s.description = ("Edge weights used for sampling: 0 = edge length (geodesic), 1 = angle "
                     "between the vertex normals (isophotic), linear interpolation in between")
    iface.new_socket("Geometry", in_out='OUTPUT', socket_type='NodeSocketGeometry')

    gin = ng.nodes.new("NodeGroupInput")
    gin.location = (-300, 0)
    gout = ng.nodes.new("NodeGroupOutput")
    gout.location = (300, 0)
    node = ng.nodes.new("GeometryNodeGroup")
    node.node_tree = build
    node.location = (0, 0)
    ng.links.new(gin.outputs[0], node.inputs[0])
    for name in SETTINGS:
        ng.links.new(gin.outputs[name], node.inputs[name])
    ng.links.new(node.outputs[0], gout.inputs[0])
    _set_helper(ng, _new_helper(obj.name))
    return ng


def make_unique(mod, obj):
    """Give a node group shared by several modifiers (e.g. after duplicating
    the object) its own copy and its own helper."""
    old_helper = get_helper(mod.node_group)
    ng = mod.node_group.copy()
    helper = _new_helper(obj.name)
    if old_helper is not None and old_helper.data is not None:
        empty = helper.data
        helper.data = old_helper.data.copy()
        helper.data.name = helper.name
        bpy.data.meshes.remove(empty)
    _set_helper(ng, helper)
    mod.node_group = ng


def purge_orphans():
    """Remove wrappers, helpers and the build group once no modifier uses them."""
    for ng in list(bpy.data.node_groups):
        if ng.get(WRAP_TAG) is None or ng.users > 0 or ng.library is not None:
            continue
        helper = get_helper(ng)
        bpy.data.node_groups.remove(ng)
        if helper is not None and helper.users == 0:
            me = helper.data
            bpy.data.objects.remove(helper)
            if me is not None and me.users == 0:
                bpy.data.meshes.remove(me)
    for ng in list(bpy.data.node_groups):
        if ng.get(BUILD_TAG) is not None and ng.users == 0 and ng.library is None:
            bpy.data.node_groups.remove(ng)


def _has_orphans():
    return any((ng.get(WRAP_TAG) is not None or ng.get(BUILD_TAG) is not None) and ng.users == 0
               for ng in bpy.data.node_groups)


# -----------------------------------------------------------------------------
#   Change detection
# -----------------------------------------------------------------------------

_SKIP_PROPS = {"rna_type", "name", "is_active", "show_expanded", "execution_time",
               "persistent_uid", "show_on_cage", "show_in_editmode", "is_override_data",
               "show_group_selector", "show_manage_panel", "open_bake_panel",
               "open_manage_panel", "open_named_attributes_panel", "open_warnings_panel",
               "open_output_attributes_panel", "open_bake_data_blocks_panel", "use_pin_to_last"}


def _rna_signature(m):
    vals = []
    for p in m.bl_rna.properties:
        ident = p.identifier
        if ident in _SKIP_PROPS or p.type == 'COLLECTION':
            continue
        try:
            v = getattr(m, ident)
        except Exception:
            continue
        if p.type == 'POINTER':
            v = getattr(v, "name_full", None) if isinstance(v, bpy.types.ID) else None
        elif getattr(p, "is_array", False):
            try:
                v = tuple(v)
            except TypeError:
                pass
        vals.append((ident, v))
    return repr(vals)


def _preceding(obj, mod):
    out = []
    for m in obj.modifiers:
        if m == mod:
            break
        if m.show_viewport:
            out.append(m)
    return out


def compute_key(obj, mod):
    """Hash of what the bind depends on: base mesh geometry and topology,
    modifiers above, settings. Materials are deliberately not part of it."""
    me = obj.data
    co = np.empty(len(me.vertices) * 3, dtype=np.float32)
    me.vertices.foreach_get("co", co)
    lv = np.empty(len(me.loops), dtype=np.int32)
    me.loops.foreach_get("vertex_index", lv)
    ls = np.empty(len(me.polygons), dtype=np.int32)
    me.polygons.foreach_get("loop_start", ls)
    geo = hash((co.tobytes(), lv.tobytes(), ls.tobytes()))
    pre = tuple(_rna_signature(m) for m in _preceding(obj, mod))
    params = (int(get_input(mod, IN_TARGET)), bool(get_input(mod, IN_RESAMPLE)),
              bool(get_input(mod, IN_CLEAN)), round(float(get_input(mod, IN_ISO)), 6))
    return str(hash((geo, pre, params)))


# -----------------------------------------------------------------------------
#   Binding
# -----------------------------------------------------------------------------

def _read_input(me):
    me.calc_loop_triangles()
    V = np.empty(len(me.vertices) * 3, dtype=np.float64)
    me.vertices.foreach_get("co", V)
    nt = len(me.loop_triangles)
    T = np.empty(nt * 3, dtype=np.int64)
    me.loop_triangles.foreach_get("vertices", T)
    L = np.empty(nt * 3, dtype=np.int64)
    me.loop_triangles.foreach_get("loops", L)
    ls = np.empty(len(me.polygons), dtype=np.int64)
    me.polygons.foreach_get("loop_start", ls)
    return dict(V=V.reshape(-1, 3), T=T.reshape(-1, 3), L=L.reshape(-1, 3), loop_start=ls,
                n_points=len(me.vertices), n_faces=len(me.polygons), n_corners=len(me.loops))


def _input_geometry(obj, mod):
    """The geometry entering the modifier: the base mesh plus the enabled
    modifiers above it."""
    if not _preceding(obj, mod):
        return _read_input(obj.data)
    toggled = []
    seen = False
    for m in obj.modifiers:
        seen = seen or m == mod
        if seen and m.show_viewport:
            m.show_viewport = False
            toggled.append(m)
    try:
        dg = bpy.context.evaluated_depsgraph_get()
        dg.update()
        ob_eval = obj.evaluated_get(dg)
        me = ob_eval.to_mesh()
        try:
            return _read_input(me)
        finally:
            ob_eval.to_mesh_clear()
    finally:
        for m in toggled:
            m.show_viewport = True


def bind_data(inp, res):
    """Arrays stored on the helper (see tools/make_nodes_blend.py)."""
    n_faces, n_corners = inp["n_faces"], inp["n_corners"]
    loop_start = inp["loop_start"]
    face_of_corner = np.zeros(n_corners, dtype=np.int64)
    if n_faces:
        face_of_corner[loop_start[1:]] = 1
        face_of_corner = np.cumsum(face_of_corner)
    tris = np.asarray(res.faces, dtype=np.int64).reshape(-1, 3)
    corners = np.asarray(res.corner_rows, dtype=np.int64).reshape(-1, 3)
    face = face_of_corner[corners[:, 0]]
    local = corners - loop_start[face][:, None]
    # rotate every triangle so that its first corner comes first in the face
    r = np.argmin(local, axis=1)
    idx = (r[:, None] + np.arange(3)[None, :]) % 3
    local = np.take_along_axis(local, idx, axis=1)
    tris = np.take_along_axis(tris, idx, axis=1)
    ok = (local[:, 0] < local[:, 1]) & (local[:, 1] < local[:, 2]) & \
         (face_of_corner[corners[:, 1]] == face) & (face_of_corner[corners[:, 2]] == face)
    face, local, tris = face[ok], local[ok], tris[ok]
    order = np.argsort(face, kind="stable")
    face, local, tris = face[order], local[order], tris[order]
    count = np.bincount(face, minlength=n_faces)
    offset = np.r_[0, np.cumsum(count)[:-1]] if n_faces else np.zeros(0, dtype=np.int64)
    meta = [inp["n_points"], n_faces, n_corners, int(count.max()) if len(count) else 0]
    return {
        "rm_meta": np.array(meta, dtype=np.int64), "rm_count": count, "rm_offset": offset,
        "rm_l0": local[:, 0], "rm_l1": local[:, 1], "rm_l2": local[:, 2],
        "rm_a": tris[:, 0], "rm_b": tris[:, 1], "rm_c": tris[:, 2],
        "rm_v0": res.recipe_idx[:, 0], "rm_v1": res.recipe_idx[:, 1], "rm_v2": res.recipe_idx[:, 2],
        "rm_w0": res.recipe_w[:, 0], "rm_w1": res.recipe_w[:, 1], "rm_w2": res.recipe_w[:, 2],
    }, int(ok.sum()), int(len(res.vertices))


def _write_helper(me, data):
    n = max(4, max(len(a) for a in data.values()))
    me.clear_geometry()
    for attr in list(me.attributes):
        if attr.name.startswith("rm_"):
            me.attributes.remove(attr)
    me.vertices.add(n)
    for name, arr in data.items():
        is_float = arr.dtype.kind == 'f'
        attr = me.attributes.new(name, 'FLOAT' if is_float else 'INT', 'POINT')
        full = np.zeros(n, dtype=np.float32 if is_float else np.int32)
        full[:len(arr)] = arr
        attr.data.foreach_set("value", full)
    me.update()


def rebind(obj, mod, report=None):
    """Run the remeshing for one modifier and store its bind data."""
    if not is_rematching_modifier(mod):
        return False
    ng = mod.node_group
    if _build_node(ng) is None:
        raise RuntimeError("the modifier's node group was modified; re-add the modifier")
    helper = get_helper(ng)
    if helper is None:
        helper = _new_helper(obj.name)
        _set_helper(ng, helper)
    wm = bpy.context.window_manager
    _State.busy = True
    t0 = time.perf_counter()
    try:
        key = compute_key(obj, mod)
        inp = _input_geometry(obj, mod)
        wm.progress_begin(0, 100)
        try:
            res = engine.remesh(inp["V"], inp["T"], int(get_input(mod, IN_TARGET)),
                                corner_rows=inp["L"],
                                resample=bool(get_input(mod, IN_RESAMPLE)),
                                clean_small_components=bool(get_input(mod, IN_CLEAN)),
                                isophotic_weight=float(get_input(mod, IN_ISO)),
                                progress=lambda x: wm.progress_update(int(100 * x)))
        finally:
            wm.progress_end()
        data, n_tris, n_verts = bind_data(inp, res)
        _write_helper(helper.data, data)
        dt = time.perf_counter() - t0
        ng[KEY] = key
        ng[STALE_GUARD] = ""
        ng[INFO] = (f"{n_verts} vertices, {n_tris} faces (from {inp['n_points']} vertices) "
                    f"in {dt:.2f} s")
        if report:
            report({'INFO'}, f"{obj.name}: {ng[INFO]}")
        obj.update_tag()
        return True
    finally:
        _State.busy = False


# -----------------------------------------------------------------------------
#   Automatic refresh
# -----------------------------------------------------------------------------

def _needs_rebind(obj, mod):
    if not is_rematching_modifier(mod) or not (mod.show_viewport or mod.show_render):
        return False
    ng = mod.node_group
    if ng.users > 1 or get_helper(ng) is None:
        return True
    return ng.get(KEY) != compute_key(obj, mod)


def _is_stale(obj, depsgraph):
    try:
        me = obj.evaluated_get(depsgraph).data
    except Exception:
        return False
    return me is not None and hasattr(me, "attributes") and "rematching_stale" in me.attributes


def _process_pending():
    now = time.monotonic()
    for k in [k for k, t in _State.pending.items() if now - t >= DEBOUNCE]:
        _State.pending.pop(k, None)
        obj = bpy.data.objects.get(k[0])
        if obj is None or obj.type != 'MESH' or obj.mode == 'EDIT' or obj.library is not None:
            continue
        mod = obj.modifiers.get(k[1])
        if not is_rematching_modifier(mod):
            continue
        try:
            if mod.node_group.users > 1:
                _State.busy = True
                try:
                    make_unique(mod, obj)
                finally:
                    _State.busy = False
            force = k[2] if len(k) > 2 else False
            if force or _needs_rebind(obj, mod):
                rebind(obj, mod)
        except Exception as ex:                       # never break the UI
            print(f"ReMatching Remesh: failed on {obj.name}: {ex!r}")
            import traceback
            traceback.print_exc()
    if _has_orphans():
        _State.busy = True
        try:
            purge_orphans()
        finally:
            _State.busy = False
    if _State.pending:
        return 0.1
    _State.timer_running = False
    return None


def _ensure_timer():
    if not _State.timer_running:
        _State.timer_running = True
        bpy.app.timers.register(_process_pending, first_interval=DEBOUNCE)


def schedule(obj, mod, force=False):
    key = (obj.name, mod.name, True) if force else (obj.name, mod.name)
    _State.pending[key] = time.monotonic()
    _ensure_timer()


@bpy.app.handlers.persistent
def _on_depsgraph_update(scene, depsgraph):
    if _State.busy:
        return
    seen = set()
    for upd in depsgraph.updates:
        idb = upd.id
        if isinstance(idb, bpy.types.NodeTree):
            if _has_orphans():
                _ensure_timer()
            continue
        if not isinstance(idb, bpy.types.Object) or not upd.is_updated_geometry:
            continue
        obj = idb.original
        if obj.type != 'MESH' or obj.name in seen or obj.library is not None or obj.mode == 'EDIT':
            continue
        seen.add(obj.name)
        try:
            mods = [m for m in obj.modifiers if is_rematching_modifier(m)]
            if not mods:
                continue
            stale = _is_stale(obj, depsgraph)
            for mod in mods:
                if _needs_rebind(obj, mod):
                    schedule(obj, mod)
                elif stale:
                    # The input changed in a way the key does not capture (e.g. an
                    # object used by a modifier above). Retry once per key.
                    ng = mod.node_group
                    if ng.get(STALE_GUARD) != ng.get(KEY):
                        ng[STALE_GUARD] = ng.get(KEY)
                        schedule(obj, mod, force=True)
        except Exception as ex:
            print(f"ReMatching Remesh: {ex!r}")
    if _has_orphans():
        _ensure_timer()


@bpy.app.handlers.persistent
def _on_load(*_args):
    _State.pending.clear()
    _State.busy = False


# -----------------------------------------------------------------------------
#   Operators and UI
# -----------------------------------------------------------------------------

class OBJECT_OT_rematching_remesh_add(bpy.types.Operator):
    """Add a ReMatching Remesh modifier: rebuild the surface with a given number of
    well distributed vertices (geodesic Voronoi farthest point sampling)"""
    bl_idname = "object.rematching_remesh_add"
    bl_label = "ReMatching Remesh"
    bl_options = {'REGISTER', 'UNDO'}

    target_vertices: bpy.props.IntProperty(
        name="Target Vertices", default=1000, min=4, soft_max=100000,
        description="Number of vertices of the remeshed surface")

    @classmethod
    def poll(cls, context):
        ob = context.object
        return ob is not None and ob.type == 'MESH' and ob.library is None

    def execute(self, context):
        objs = [o for o in context.selected_objects if o.type == 'MESH' and o.library is None]
        if context.object is not None and context.object not in objs:
            objs.append(context.object)
        for obj in objs:
            if obj.mode == 'EDIT':
                obj.update_from_editmode()
            ng = create_wrapper(obj, self.target_vertices)
            mod = obj.modifiers.new(MOD_NAME, 'NODES')
            mod.node_group = ng
            mod.show_in_editmode = False
            for attr in ("show_group_selector", "show_manage_panel"):
                if hasattr(mod, attr):
                    setattr(mod, attr, False)
            set_input(mod, IN_TARGET, self.target_vertices)
            mod.is_active = True
            try:
                rebind(obj, mod, report=self.report)
            except Exception as ex:
                self.report({'ERROR'}, f"{obj.name}: {ex}")
        return {'FINISHED'}


class OBJECT_OT_rematching_remesh_refresh(bpy.types.Operator):
    """Recompute the remeshing (needed only when a modifier above depends on
    another object that changed)"""
    bl_idname = "object.rematching_remesh_refresh"
    bl_label = "Refresh"
    bl_options = {'REGISTER', 'UNDO'}

    modifier: bpy.props.StringProperty()

    @classmethod
    def poll(cls, context):
        return context.object is not None and context.object.type == 'MESH'

    def execute(self, context):
        obj = context.object
        mods = ([obj.modifiers.get(self.modifier)] if self.modifier
                else [m for m in obj.modifiers if is_rematching_modifier(m)])
        mods = [m for m in mods if is_rematching_modifier(m)]
        if not mods:
            self.report({'WARNING'}, "No ReMatching Remesh modifier found")
            return {'CANCELLED'}
        if obj.mode == 'EDIT':
            obj.update_from_editmode()
        for m in mods:
            if m.node_group.users > 1:
                make_unique(m, obj)
            rebind(obj, m, report=self.report)
        return {'FINISHED'}


def _draw_add_menu(self, context):
    self.layout.operator(OBJECT_OT_rematching_remesh_add.bl_idname,
                         text="ReMatching Remesh", icon='MOD_REMESH')


def _draw_modifier_info(self, context):
    ob = context.object
    if ob is None or ob.type != 'MESH':
        return
    mod = ob.modifiers.active
    if not is_rematching_modifier(mod):
        return
    box = self.layout.box()
    row = box.row(align=True)
    row.label(text=mod.node_group.get(INFO, "Not computed yet"), icon='MOD_REMESH')
    op = row.operator(OBJECT_OT_rematching_remesh_refresh.bl_idname, text="", icon='FILE_REFRESH')
    op.modifier = mod.name
    box.label(text="Engine: " + engine.description(), icon='SETTINGS')


_classes = (OBJECT_OT_rematching_remesh_add, OBJECT_OT_rematching_remesh_refresh)


def _add_menu():
    return getattr(bpy.types, "OBJECT_MT_modifier_add_generate", None) or \
        getattr(bpy.types, "OBJECT_MT_modifier_add", None)


def register():
    for c in _classes:
        bpy.utils.register_class(c)
    menu = _add_menu()
    if menu is not None:
        menu.append(_draw_add_menu)
    panel = getattr(bpy.types, "DATA_PT_modifiers", None)
    if panel is not None:
        panel.append(_draw_modifier_info)
    if _on_depsgraph_update not in bpy.app.handlers.depsgraph_update_post:
        bpy.app.handlers.depsgraph_update_post.append(_on_depsgraph_update)
    if _on_load not in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.append(_on_load)


def unregister():
    if _on_depsgraph_update in bpy.app.handlers.depsgraph_update_post:
        bpy.app.handlers.depsgraph_update_post.remove(_on_depsgraph_update)
    if _on_load in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.remove(_on_load)
    if bpy.app.timers.is_registered(_process_pending):
        bpy.app.timers.unregister(_process_pending)
    _State.timer_running = False
    _State.pending.clear()
    panel = getattr(bpy.types, "DATA_PT_modifiers", None)
    if panel is not None:
        panel.remove(_draw_modifier_info)
    menu = _add_menu()
    if menu is not None:
        menu.remove(_draw_add_menu)
    for c in reversed(_classes):
        bpy.utils.unregister_class(c)
