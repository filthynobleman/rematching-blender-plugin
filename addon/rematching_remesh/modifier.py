# SPDX-License-Identifier: MIT
"""
The "ReMatching Remesh" and "Diskify Cut" modifiers.

Python cannot define native modifier types, so each modifier is a Geometry
Nodes modifier whose small per-modifier node group exposes the settings and
calls the shared "ReMatching Build" group (assets/nodes.blend):

    Group Input --> ReMatching Build (Geometry, Bind Data = helper object) --> Group Output

The work is split in two:

* binding (Python + native library): the algorithm runs once on the geometry
  entering the modifier and stores how the result is made from it ("bind
  data") as attributes of a hidden, vertex-only helper mesh;
* building (Geometry Nodes, every evaluation): the result is made from copies
  of the live input faces, so materials, UVs and other attributes follow the
  input immediately.

ReMatching Remesh stores the remeshed triangles; Diskify Cut stores, for
every input corner, which copy of its vertex it belongs to after the cut
(faces are triangulated, or copied whole with Keep Polygons).

The bind is refreshed automatically when the settings, the base mesh or the
modifiers above change (and when the input no longer matches the bind data,
which the node group reports with the "rematching_stale" attribute). The
Refresh button forces it.
"""

import os
import time

import bpy
import numpy as np

from . import core_py, engine

WRAP_TAG = "rematching_wrapper"     # custom property on the per-modifier groups (kind)
BUILD_TAG = "rematching_build_version"
BUILD_NAME = "ReMatching Build"
BUILD_VERSION = 3
KEY = "rematching_key"
INFO = "rematching_info"
STALE_GUARD = "rematching_stale_key"

DEBOUNCE = 0.25
ASSET = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "nodes.blend")


class _State:
    busy = False            # True while the add-on edits data itself
    pending = {}            # (object name, modifier name[, force]) -> time of request
    timer_running = False


# -----------------------------------------------------------------------------
#   Modifier kinds
# -----------------------------------------------------------------------------

class Setting:
    def __init__(self, name, socket, default, description, min_value=None, max_value=None,
                 subtype=None, items=None):
        self.name, self.socket, self.default = name, socket, default
        self.description = description
        self.min_value, self.max_value, self.subtype = min_value, max_value, subtype
        self.items = items          # menu sockets: item names; the value is the item index


ISO_DESCRIPTION = ("Edge weights used for sampling: 0 = geodesic distance, 1 = angle between "
                   "the normals (isophotic distance), linear interpolation in between")

REMATCHING_CITATION = ("F. Maggioli, D. Baieri, E. Rodol\u00e0, S. Melzi. ReMatching: Low-Resolution "
                       "Representations for Scalable Shape Correspondence. ECCV 2024")
DISKIFY_CITATION = ("F. Maggioli, S. Melzi. Diskify: a Combinatorial Approach to the Computation of "
                    "Cut Networks on Surfaces. Computers & Graphics, 2026")
DESCRIPTIONS = {
    "remesh": "Rebuild the surface with a given number of well distributed vertices.\n"
              + REMATCHING_CITATION,
    "diskify": "Cut the surface along a network of edges that turns it into topological disks.\n"
               + DISKIFY_CITATION,
}

KINDS = {
    "remesh": dict(
        label="ReMatching Remesh",
        settings=(
            Setting("Target Vertices", 'NodeSocketInt', 1000,
                    "Number of vertices of the remeshed surface. The result can have slightly "
                    "more, since vertices are added to preserve the topology", 4, 10_000_000),
            Setting("Uniform Resampling", 'NodeSocketBool', False,
                    "Split long edges before remeshing, for a more uniform result"),
            Setting("Remove Small Parts", 'NodeSocketBool', True,
                    "Remove connected parts smaller than 1% of the total area "
                    "(clean-up of the reference implementation)"),
            Setting("Isophotic Weight", 'NodeSocketFloat', 0.0, ISO_DESCRIPTION, 0.0, 1.0, 'FACTOR'),
        )),
    "diskify": dict(
        label="Diskify Cut",
        settings=(
            Setting("Initial Samples", 'NodeSocketInt', 5,
                    "Number of samples of the initial Voronoi decomposition of the faces",
                    3, 100_000),
            Setting("Subsamples", 'NodeSocketInt', 5,
                    "Number of samples used to split a region that is not a topological disk",
                    2, 100_000),
            Setting("Isophotic Weight", 'NodeSocketFloat', 0.0,
                    "Dual edge weights used for sampling: 0 = geodesic distance between face "
                    "centers, 1 = angle between the face normals (isophotic distance), linear "
                    "interpolation in between (distances divided by their mean)",
                    0.0, 1.0, 'FACTOR'),
            Setting("Cut Weights", 'NodeSocketMenu', 0,
                    "How the boundaries between regions are weighted when choosing where to "
                    "cut: the longest boundaries (or those with the largest weight) are kept "
                    "and the others are cut",
                    items=(("Boundary Length",
                            "Length of the boundary, edges divided by the mean edge length"),
                           ("Angular",
                            "Inverse of the curvature (|gaussian| + |mean|) at the edges, as in "
                            "the reference implementation"))),
            Setting("Keep Polygons", 'NodeSocketBool', False,
                    "Build the dual graph over the polygons and keep them in the result. "
                    "Off: faces are triangulated before the cut"),
        )),
}


def modifier_kind(mod):
    """'remesh', 'diskify' or None. Wrappers of version 0.1 store 1 (remesh)."""
    if mod is None or mod.type != 'NODES' or mod.node_group is None:
        return None
    tag = mod.node_group.get(WRAP_TAG)
    if tag is None:
        return None
    if tag == 1 or tag == "remesh":
        return "remesh"
    return tag if tag in KINDS else None


def is_rematching_modifier(mod):
    return modifier_kind(mod) is not None


# -----------------------------------------------------------------------------
#   Node groups and helper object
# -----------------------------------------------------------------------------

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


def _default(mod, name):
    for s in KINDS[modifier_kind(mod) or "remesh"]["settings"]:
        if s.name == name:
            return s.default
    return None


def _menu_switch(ng, name):
    """The Menu Switch fed by the group input `name`, and its items as
    (name, value) pairs: the value stored in the modifier by Blender 4.x is
    the number in the identifier of the item's socket ("Item_<n>")."""
    for link in ng.links:
        if link.from_node.bl_idname == "NodeGroupInput" and link.from_socket.name == name \
                and link.to_node.bl_idname == "GeometryNodeMenuSwitch":
            node = link.to_node
            socks = [s for s in node.inputs if s.identifier.startswith("Item_")]
            items = []
            for item, sock in zip(node.enum_items, socks):
                try:
                    items.append((item.name, int(sock.identifier[5:])))
                except ValueError:
                    items.append((item.name, None))
            return node, items
    return None, []


def _menu_index(mod, name, raw):
    _, items = _menu_switch(mod.node_group, name)
    for i, (item_name, value) in enumerate(items):
        if raw == item_name or (not isinstance(raw, str) and raw == value):
            return i
    return _default(mod, name)


def get_input(mod, name):
    """Value of a setting; menus give the index of the selected item."""
    ident = _socket_identifier(mod.node_group, name)
    if ident is None:
        return _default(mod, name)
    is_menu = _menu_switch(mod.node_group, name)[0] is not None
    props = getattr(mod, "properties", None)                 # Blender 5.x
    if props is not None and hasattr(props, "inputs"):
        sock = getattr(props.inputs, ident, None)
        if sock is not None:
            return _menu_index(mod, name, sock.value) if is_menu else sock.value
    try:
        raw = mod[ident]                                     # Blender 4.x
    except KeyError:
        return _default(mod, name)
    return _menu_index(mod, name, raw) if is_menu else raw


def set_input(mod, name, value):
    ident = _socket_identifier(mod.node_group, name)
    _, items = _menu_switch(mod.node_group, name)
    if items:                                                # menu: value is the item index
        value = items[int(value)]
    props = getattr(mod, "properties", None)
    if props is not None and hasattr(props, "inputs"):
        sock = getattr(props.inputs, ident, None)
        if sock is not None:
            sock.value = value[0] if items else value
            mod.id_data.update_tag()
            return
    mod[ident] = value[1] if items else value
    mod.id_data.update_tag()


def settings_values(mod):
    return tuple(get_input(mod, s.name) for s in KINDS[modifier_kind(mod)]["settings"])


def _new_helper(obj_name):
    name = ".ReMatching Bind " + obj_name
    me = bpy.data.meshes.new(name)
    ob = bpy.data.objects.new(name, me)
    ob.hide_viewport = True
    ob.hide_render = True
    return ob


def create_wrapper(obj, kind, values=None):
    spec = KINDS[kind]
    build = build_group()
    ng = bpy.data.node_groups.new(spec["label"], "GeometryNodeTree")
    ng[WRAP_TAG] = kind
    if hasattr(ng, "description"):
        ng.description = DESCRIPTIONS[kind]
    if hasattr(ng, "is_modifier"):
        ng.is_modifier = True
    iface = ng.interface
    iface.new_socket("Geometry", in_out='INPUT', socket_type='NodeSocketGeometry')
    menus = []
    for st in spec["settings"]:
        s = iface.new_socket(st.name, in_out='INPUT', socket_type=st.socket)
        s.description = st.description
        if st.items:
            menus.append((s, st))
            continue
        if st.subtype:
            s.subtype = st.subtype
        s.default_value = (values or {}).get(st.name, st.default)
        if st.min_value is not None:
            s.min_value = st.min_value
        if st.max_value is not None:
            s.max_value = st.max_value
    iface.new_socket("Geometry", in_out='OUTPUT', socket_type='NodeSocketGeometry')

    gin = ng.nodes.new("NodeGroupInput")
    gin.location = (-300, 0)
    gout = ng.nodes.new("NodeGroupOutput")
    gout.location = (300, 0)
    node = ng.nodes.new("GeometryNodeGroup")
    node.node_tree = build
    node.location = (0, 0)
    ng.links.new(gin.outputs[0], node.inputs[0])
    for i, st in enumerate(spec["settings"]):
        target = node.inputs["Setting %d" % (i + 1)]
        if not st.items:
            ng.links.new(gin.outputs[st.name], target)
            continue
        # menu -> Menu Switch giving the index of the selected item
        sw = ng.nodes.new("GeometryNodeMenuSwitch")
        sw.data_type = 'INT'
        sw.location = (-150, -200 - 150 * i)
        sw.enum_items.clear()
        for item_name, item_description in st.items:
            sw.enum_items.new(item_name).description = item_description
        for k, sock in enumerate(s for s in sw.inputs if s.identifier.startswith("Item_")):
            sock.default_value = k
        ng.links.new(gin.outputs[st.name], sw.inputs["Menu"])
        ng.links.new(sw.outputs[0], target)
    ng.links.new(node.outputs[0], gout.inputs[0])
    for s, st in menus:                    # valid only once the menu is linked
        s.default_value = st.items[int((values or {}).get(st.name, st.default))][0]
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
    """Remove wrappers, helpers and build groups once no modifier uses them."""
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
    params = (modifier_kind(mod),) + tuple(round(float(v), 6) for v in settings_values(mod))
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
    sizes = np.empty(len(me.polygons), dtype=np.int64)
    me.polygons.foreach_get("loop_total", sizes)
    cv = np.empty(len(me.loops), dtype=np.int64)
    me.loops.foreach_get("vertex_index", cv)
    return dict(V=V.reshape(-1, 3), T=T.reshape(-1, 3), L=L.reshape(-1, 3), loop_start=ls,
                face_sizes=sizes, corner_vertices=cv,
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


def _face_of_corner(inp):
    n_faces, n_corners = inp["n_faces"], inp["n_corners"]
    face_of_corner = np.zeros(n_corners, dtype=np.int64)
    if n_faces:
        face_of_corner[inp["loop_start"][1:]] = 1
        face_of_corner = np.cumsum(face_of_corner)
    return face_of_corner


def _triangle_rows(inp, face_of_corner, tris, corners):
    """Rotate triangles so that their first corner comes first in the face;
    returns (face, local corners, ids) of the valid ones."""
    loop_start = inp["loop_start"]
    face = face_of_corner[corners[:, 0]]
    local = corners - loop_start[face][:, None]
    r = np.argmin(local, axis=1)
    idx = (r[:, None] + np.arange(3)[None, :]) % 3
    local = np.take_along_axis(local, idx, axis=1)
    tris = np.take_along_axis(tris, idx, axis=1)
    ok = (local[:, 0] < local[:, 1]) & (local[:, 1] < local[:, 2]) & \
         (face_of_corner[corners[:, 1]] == face) & (face_of_corner[corners[:, 2]] == face)
    return face[ok], local[ok], tris[ok]


def _pack(inp, face, local, ids, recipe_idx, recipe_w, cid=None):
    """Arrays stored on the helper (see tools/make_nodes_blend.py)."""
    n_faces = inp["n_faces"]
    order = np.argsort(face, kind="stable")
    face, local, ids = face[order], local[order], ids[order]
    count = np.bincount(face, minlength=n_faces)
    offset = np.r_[0, np.cumsum(count)[:-1]] if n_faces else np.zeros(0, dtype=np.int64)
    meta = [inp["n_points"], n_faces, inp["n_corners"], int(count.max()) if len(count) else 0]
    data = {
        "rm_meta": np.array(meta, dtype=np.int64), "rm_count": count, "rm_offset": offset,
        "rm_l0": local[:, 0], "rm_l1": local[:, 1], "rm_l2": local[:, 2],
        "rm_a": ids[:, 0], "rm_b": ids[:, 1], "rm_c": ids[:, 2],
        "rm_v0": recipe_idx[:, 0], "rm_v1": recipe_idx[:, 1], "rm_v2": recipe_idx[:, 2],
        "rm_w0": recipe_w[:, 0], "rm_w1": recipe_w[:, 1], "rm_w2": recipe_w[:, 2],
    }
    if cid is not None:
        data["rm_cid"] = cid
    return data


def bind_remesh(inp, mod, progress):
    res = engine.remesh(inp["V"], inp["T"], int(get_input(mod, "Target Vertices")),
                        corner_rows=inp["L"],
                        resample=bool(get_input(mod, "Uniform Resampling")),
                        clean_small_components=bool(get_input(mod, "Remove Small Parts")),
                        isophotic_weight=float(get_input(mod, "Isophotic Weight")),
                        progress=progress)
    foc = _face_of_corner(inp)
    face, local, ids = _triangle_rows(inp, foc, np.asarray(res.faces, dtype=np.int64).reshape(-1, 3),
                                      np.asarray(res.corner_rows, dtype=np.int64).reshape(-1, 3))
    data = _pack(inp, face, local, ids, res.recipe_idx, res.recipe_w)
    info = f"{len(res.vertices)} vertices, {len(face)} faces (from {inp['n_points']} vertices)"
    return data, info


def bind_diskify(inp, mod, progress):
    keep_polygons = bool(get_input(mod, "Keep Polygons"))
    kw = dict(num_samples=max(3, int(get_input(mod, "Initial Samples"))),
              sub_samples=max(2, int(get_input(mod, "Subsamples"))),
              isophotic_weight=float(get_input(mod, "Isophotic Weight")),
              cut_metric=int(get_input(mod, "Cut Weights") or 0),
              progress=progress)
    n_faces, n_corners = inp["n_faces"], inp["n_corners"]
    foc = _face_of_corner(inp)
    L = inp["L"]
    if keep_polygons:
        # the dual graph is built over the polygons, which are copied whole
        res = engine.diskify(inp["V"], inp["corner_vertices"], face_sizes=inp["face_sizes"], **kw)
        cid = np.asarray(res.corner_ids, dtype=np.int64)
        split_face = np.zeros(n_faces, dtype=bool)
        face = np.arange(n_faces, dtype=np.int64)
        local = np.column_stack([np.full(n_faces, -1), np.zeros((n_faces, 2), dtype=np.int64)])
        tri_ids = np.zeros((n_faces, 3), dtype=np.int64)
        n_whole = n_faces
    else:
        # faces are triangulated first: every face becomes its loop triangles
        res = engine.diskify(inp["V"], inp["T"], **kw)
        ids = np.asarray(res.corner_ids, dtype=np.int64).reshape(-1, 3)
        cid = np.zeros(n_corners, dtype=np.int64)
        cid[L.ravel()] = ids.ravel()
        split_face = np.ones(n_faces, dtype=bool)
        face, local, tri_ids = _triangle_rows(inp, foc, ids, L)
        n_whole = 0
    src = np.asarray(res.output_source, dtype=np.int64)
    recipe_idx = np.repeat(src[:, None], 3, axis=1)
    recipe_w = np.zeros((len(src), 3))
    recipe_w[:, 0] = 1.0
    data = _pack(inp, face, local, tri_ids, recipe_idx, recipe_w, cid=cid)
    parts, disks = _disk_parts(inp, foc, split_face, cid, tri_ids[n_whole:], len(src))
    if res.was_disk:
        info = "already a disk, nothing to cut"
    else:
        info = f"{res.num_cut_edges} edges cut, {res.num_regions} regions"
        if parts == disks:
            info += ", 1 disk" if disks == 1 else f", {disks} disks"
        else:
            info += f", {disks} of {parts} parts are disks"
    return data, info


def _disk_parts(inp, foc, split_face, cid, tri_ids, n_out):
    """(number of connected parts, number of parts that are topological disks)
    of the cut surface."""
    loop_start = inp["loop_start"]
    n_corners = inp["n_corners"]
    keep = ~split_face[foc]
    nxt = np.arange(1, n_corners + 1)
    if len(loop_start):
        nxt[np.r_[loop_start[1:], n_corners] - 1] = loop_start
    E = np.concatenate([np.stack([cid[keep], cid[nxt[keep]]], 1)] +
                       [tri_ids[:, [i, j]] for i, j in ((0, 1), (1, 2), (2, 0))])
    E = np.unique(np.sort(E, axis=1), axis=0)
    if len(E) == 0:
        return 0, 0
    lab, n_comp = core_py._connected_components(n_out, E[:, 0], E[:, 1])
    # faces of every part: a corner of each whole face, a vertex of each triangle
    face_vertex = np.concatenate([cid[loop_start[~split_face]], tri_ids[:, 0]])
    chi = (np.bincount(lab, minlength=n_comp)
           - np.bincount(lab[E[:, 0]], minlength=n_comp)
           + np.bincount(lab[face_vertex], minlength=n_comp))
    used = np.bincount(lab[face_vertex], minlength=n_comp) > 0
    return int(used.sum()), int(((chi == 1) & used).sum())


_BINDERS = {"remesh": bind_remesh, "diskify": bind_diskify}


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
    """Run the algorithm for one modifier and store its bind data."""
    kind = modifier_kind(mod)
    if kind is None:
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
            data, info = _BINDERS[kind](inp, mod, lambda x: wm.progress_update(int(100 * x)))
        finally:
            wm.progress_end()
        _write_helper(helper.data, data)
        ng[KEY] = key
        ng[STALE_GUARD] = ""
        ng[INFO] = f"{info} in {time.perf_counter() - t0:.2f} s"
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
            print(f"ReMatching: failed on {obj.name}: {ex!r}")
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
            print(f"ReMatching: {ex!r}")
    if _has_orphans():
        _ensure_timer()


@bpy.app.handlers.persistent
def _on_load(*_args):
    _State.pending.clear()
    _State.busy = False


# -----------------------------------------------------------------------------
#   Operators and UI
# -----------------------------------------------------------------------------

def _add_modifier(op, context, kind, values):
    objs = [o for o in context.selected_objects if o.type == 'MESH' and o.library is None]
    if context.object is not None and context.object not in objs and context.object.type == 'MESH':
        objs.append(context.object)
    for obj in objs:
        if obj.mode == 'EDIT':
            obj.update_from_editmode()
        ng = create_wrapper(obj, kind, values)
        mod = obj.modifiers.new(KINDS[kind]["label"], 'NODES')
        mod.node_group = ng
        mod.show_in_editmode = False
        for attr in ("show_group_selector", "show_manage_panel"):
            if hasattr(mod, attr):
                setattr(mod, attr, False)
        for name, value in values.items():
            set_input(mod, name, value)
        mod.is_active = True
        try:
            rebind(obj, mod, report=op.report)
        except Exception as ex:
            op.report({'ERROR'}, f"{obj.name}: {ex}")
    return {'FINISHED'}


class OBJECT_OT_rematching_remesh_add(bpy.types.Operator):
    bl_idname = "object.rematching_remesh_add"
    bl_label = "ReMatching Remesh"
    bl_description = DESCRIPTIONS["remesh"]
    bl_options = {'REGISTER', 'UNDO'}

    target_vertices: bpy.props.IntProperty(
        name="Target Vertices", default=1000, min=4, soft_max=100000,
        description="Number of vertices of the remeshed surface")

    @classmethod
    def poll(cls, context):
        ob = context.object
        return ob is not None and ob.type == 'MESH' and ob.library is None

    def execute(self, context):
        return _add_modifier(self, context, "remesh", {"Target Vertices": self.target_vertices})


class OBJECT_OT_diskify_cut_add(bpy.types.Operator):
    bl_idname = "object.diskify_cut_add"
    bl_label = "Diskify Cut"
    bl_description = DESCRIPTIONS["diskify"]
    bl_options = {'REGISTER', 'UNDO'}

    initial_samples: bpy.props.IntProperty(
        name="Initial Samples", default=5, min=3, soft_max=1000,
        description="Number of samples of the initial Voronoi decomposition of the faces")
    subsamples: bpy.props.IntProperty(
        name="Subsamples", default=5, min=2, soft_max=100,
        description="Number of samples used to split a region that is not a topological disk")
    cut_weights: bpy.props.EnumProperty(
        name="Cut Weights", default='0',
        items=[(str(i), n, d) for i, (n, d) in enumerate(KINDS["diskify"]["settings"][3].items)],
        description=KINDS["diskify"]["settings"][3].description)
    keep_polygons: bpy.props.BoolProperty(
        name="Keep Polygons", default=False,
        description=KINDS["diskify"]["settings"][4].description)

    @classmethod
    def poll(cls, context):
        ob = context.object
        return ob is not None and ob.type == 'MESH' and ob.library is None

    def execute(self, context):
        return _add_modifier(self, context, "diskify", {"Initial Samples": self.initial_samples,
                                                        "Subsamples": self.subsamples,
                                                        "Cut Weights": int(self.cut_weights),
                                                        "Keep Polygons": self.keep_polygons})


class OBJECT_OT_rematching_remesh_refresh(bpy.types.Operator):
    """Recompute the modifier (needed only when a modifier above depends on another
    object that changed)"""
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
            self.report({'WARNING'}, "No ReMatching Remesh or Diskify Cut modifier found")
            return {'CANCELLED'}
        if obj.mode == 'EDIT':
            obj.update_from_editmode()
        for m in mods:
            if m.node_group.users > 1:
                make_unique(m, obj)
            rebind(obj, m, report=self.report)
        return {'FINISHED'}


def _draw_add_menu(self, context):
    self.layout.operator(OBJECT_OT_diskify_cut_add.bl_idname, text="Diskify Cut", icon='MOD_EDGESPLIT')
    self.layout.operator(OBJECT_OT_rematching_remesh_add.bl_idname,
                         text="ReMatching Remesh", icon='MOD_REMESH')


def _draw_modifier_info(self, context):
    ob = context.object
    if ob is None or ob.type != 'MESH':
        return
    mod = ob.modifiers.active
    kind = modifier_kind(mod)
    if kind is None:
        return
    box = self.layout.box()
    row = box.row(align=True)
    icon = 'MOD_REMESH' if kind == "remesh" else 'MOD_EDGESPLIT'
    row.label(text=mod.node_group.get(INFO, "Not computed yet"), icon=icon)
    op = row.operator(OBJECT_OT_rematching_remesh_refresh.bl_idname, text="", icon='FILE_REFRESH')
    op.modifier = mod.name
    box.label(text="Engine: " + engine.description(), icon='SETTINGS')


_classes = (OBJECT_OT_rematching_remesh_add, OBJECT_OT_diskify_cut_add,
            OBJECT_OT_rematching_remesh_refresh)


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
