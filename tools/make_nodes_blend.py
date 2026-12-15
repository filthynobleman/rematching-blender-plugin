# SPDX-License-Identifier: MIT
"""
Generate the Geometry Nodes asset used by the add-on.

Run it with the OLDEST supported Blender (4.2), so that newer versions load the
node group through Blender's own file versioning:

    blender --background --factory-startup --python tools/make_nodes_blend.py -- <output.blend>

or, with the `bpy` module from PyPI:

    python tools/make_nodes_blend.py <output.blend>

The node group "ReMatching Build" rebuilds the remeshed surface from the live
input geometry and the bind data stored on a vertex-only helper mesh:

  point attributes of the helper (index = row)
    rm_meta   [0]=#points, [1]=#faces, [2]=#corners of the bound input,
              [3]=max rm_count
    rm_count  per input face: number of output triangles generated from it
    rm_offset per input face: first output triangle (triangles sorted by face)
    rm_l0..2  per output triangle: positions (index in face) of its 3 corners,
              rm_l0 < rm_l1 < rm_l2, in the cyclic order of the face
    rm_a, rm_b, rm_c  per output triangle: output vertex ids of those corners
              (rm_l0 < 0 marks a whole-face copy: every corner c of the face
              takes the output vertex id rm_cid[c] instead)
    rm_cid    per input corner: output vertex id, for whole-face copies
    rm_v0..2, rm_w0..2  per output vertex: input point indices and weights

For each input face the group makes rm_count copies (by joining the input
with itself, since Duplicate Elements loses materials in Blender 4.x), gives the corners of each
copy their output vertex id (corners between two chosen corners collapse onto
the previous id), welds corners with equal ids and finally places every output
vertex at sum(w_k * position[v_k]) of the live input. If the input does not
match the bound sizes, the input is passed through, flagged with the boolean
point attribute "rematching_stale".
"""

import sys

import bpy

GROUP_NAME = "ReMatching Build"
GROUP_VERSION = 3
SPACING = 4096          # id -> (id % SPACING, id // SPACING, 0) for welding
# generic inputs for the settings of the modifiers using this group
SETTINGS = tuple(("Setting %d" % (i + 1), 'NodeSocketFloat') for i in range(6))
_STORE_TYPE = {'NodeSocketFloat': 'FLOAT'}


def _socket(sockets, name, identifier=None):
    if identifier is not None:
        for s in sockets:
            if s.identifier == identifier:
                return s
    cands = [s for s in sockets if s.name == name]
    for s in cands:
        if getattr(s, "enabled", True) and not getattr(s, "is_unavailable", False):
            return s
    if cands:
        return cands[0]
    raise KeyError(f"socket {name!r} not found in {[s.name for s in sockets]}")


class Builder:
    def __init__(self, ng):
        self.ng = ng
        self.x = 0

    def node(self, idname, loc=None, **props):
        n = self.ng.nodes.new(idname)
        for k, v in props.items():
            setattr(n, k, v)
        if loc is not None:
            n.location = loc
        else:
            n.location = (self.x, 0)
            self.x += 40
        return n

    def link(self, out, inp):
        self.ng.links.new(out, inp)

    # -- helpers ---------------------------------------------------------
    def named(self, name, data_type):
        n = self.node("GeometryNodeInputNamedAttribute", data_type=data_type)
        _socket(n.inputs, "Name").default_value = name
        return _socket(n.outputs, "Attribute")

    def sample(self, geo, value, index, data_type, domain='POINT'):
        n = self.node("GeometryNodeSampleIndex", data_type=data_type, domain=domain)
        self.link(geo, _socket(n.inputs, "Geometry"))
        self.link(value, _socket(n.inputs, "Value"))
        if isinstance(index, int):
            _socket(n.inputs, "Index").default_value = index
        else:
            self.link(index, _socket(n.inputs, "Index"))
        return _socket(n.outputs, "Value")

    def helper_int(self, helper, name, index):
        return self.sample(helper, self.named(name, 'INT'), index, 'INT')

    def helper_float(self, helper, name, index):
        return self.sample(helper, self.named(name, 'FLOAT'), index, 'FLOAT')

    def math(self, op, a, b=None):
        n = self.node("ShaderNodeMath", operation=op)
        for sock, v in ((n.inputs[0], a), (n.inputs[1], b)):
            if v is None:
                continue
            if isinstance(v, (int, float)):
                sock.default_value = v
            else:
                self.link(v, sock)
        return n.outputs[0]

    def compare_int(self, op, a, b):
        n = self.node("FunctionNodeCompare", data_type='INT', operation=op)
        for name, ident, v in (("A", "A_INT", a), ("B", "B_INT", b)):
            s = _socket(n.inputs, name, ident)
            if isinstance(v, int):
                s.default_value = v
            else:
                self.link(v, s)
        return _socket(n.outputs, "Result")

    def bool_and(self, a, b):
        n = self.node("FunctionNodeBooleanMath", operation='AND')
        self.link(a, n.inputs[0])
        self.link(b, n.inputs[1])
        return n.outputs[0]

    def switch(self, input_type, cond, if_false, if_true):
        n = self.node("GeometryNodeSwitch", input_type=input_type)
        self.link(cond, _socket(n.inputs, "Switch"))
        for name, v in (("False", if_false), ("True", if_true)):
            s = _socket(n.inputs, name)
            if isinstance(v, (int, float)):
                s.default_value = v
            else:
                self.link(v, s)
        return _socket(n.outputs, "Output")

    def store(self, geo, name, value, data_type, domain):
        n = self.node("GeometryNodeStoreNamedAttribute", data_type=data_type, domain=domain)
        self.link(geo, _socket(n.inputs, "Geometry"))
        _socket(n.inputs, "Name").default_value = name
        if isinstance(value, (bool, int, float)):
            _socket(n.inputs, "Value").default_value = value
        else:
            self.link(value, _socket(n.inputs, "Value"))
        return _socket(n.outputs, "Geometry")

    def remove_attr(self, geo, name):
        n = self.node("GeometryNodeRemoveAttribute")
        self.link(geo, _socket(n.inputs, "Geometry"))
        _socket(n.inputs, "Name").default_value = name
        return _socket(n.outputs, "Geometry")


def build_group():
    ng = bpy.data.node_groups.new(GROUP_NAME, "GeometryNodeTree")
    ng["rematching_build_version"] = GROUP_VERSION
    iface = ng.interface
    iface.new_socket("Geometry", in_out='INPUT', socket_type='NodeSocketGeometry')
    iface.new_socket("Bind Data", in_out='INPUT', socket_type='NodeSocketObject')
    # The remeshing settings are read by the add-on, not by the nodes. They are
    # routed into a branch that is never taken at run time but that Blender
    # cannot prove dead, so the modifier does not draw them as "unused".
    for name, stype in SETTINGS:
        iface.new_socket(name, in_out='INPUT', socket_type=stype)
    iface.new_socket("Geometry", in_out='OUTPUT', socket_type='NodeSocketGeometry')
    b = Builder(ng)
    gin = b.node("NodeGroupInput")
    gout = b.node("NodeGroupOutput")
    geo_in = gin.outputs[0]

    info = b.node("GeometryNodeObjectInfo", transform_space='ORIGINAL')
    b.link(gin.outputs[1], _socket(info.inputs, "Object"))
    helper = _socket(info.outputs, "Geometry")

    # ---- validity: the input must have the bound sizes ------------------
    size = b.node("GeometryNodeAttributeDomainSize", component='MESH')
    b.link(geo_in, _socket(size.inputs, "Geometry"))
    ok_p = b.compare_int('EQUAL', _socket(size.outputs, "Point Count"), b.helper_int(helper, "rm_meta", 0))
    ok_f = b.compare_int('EQUAL', _socket(size.outputs, "Face Count"), b.helper_int(helper, "rm_meta", 1))
    ok_c = b.compare_int('EQUAL', _socket(size.outputs, "Face Corner Count"), b.helper_int(helper, "rm_meta", 2))
    has = b.compare_int('GREATER_THAN', b.helper_int(helper, "rm_meta", 1), 0)
    valid = b.bool_and(b.bool_and(ok_p, ok_f), b.bool_and(ok_c, has))

    # ---- one copy of an input face for every output triangle -------------
    # Duplicate Elements is avoided on purpose: in Blender 4.x it drops the
    # material list. Copies are made by joining the input with itself, which
    # keeps materials live in every version: in round k, the faces that need
    # more than k copies are kept and tagged with rm_dup = k.
    idx = b.node("GeometryNodeInputIndex").outputs[0]
    g0 = b.store(geo_in, "rm_face", idx, 'INT', 'FACE')
    g0 = b.store(g0, "rm_corner", b.node("GeometryNodeInputIndex").outputs[0], 'INT', 'CORNER')
    rin = b.node("GeometryNodeRepeatInput")
    rout = b.node("GeometryNodeRepeatOutput")
    rin.pair_with_output(rout)
    rout.repeat_items.new('INT', "k")
    b.link(b.helper_int(helper, "rm_meta", 3), _socket(rin.inputs, "Iterations"))
    k = _socket(rin.outputs, "k")
    count = b.helper_int(helper, "rm_count", b.node("GeometryNodeInputIndex").outputs[0])
    dl = b.node("GeometryNodeDeleteGeometry", domain='FACE')
    b.link(g0, _socket(dl.inputs, "Geometry"))
    b.link(b.compare_int('LESS_EQUAL', count, k), _socket(dl.inputs, "Selection"))
    copy = b.store(_socket(dl.outputs, "Geometry"), "rm_dup", k, 'INT', 'FACE')
    join = b.node("GeometryNodeJoinGeometry")
    b.link(_socket(rin.outputs, "Geometry"), join.inputs[0])
    b.link(copy, join.inputs[0])
    b.link(_socket(join.outputs, "Geometry"), _socket(rout.inputs, "Geometry"))
    b.link(b.math('ADD', k, 1), _socket(rout.inputs, "k"))
    # separate the corners of every face copy
    split = b.node("GeometryNodeSplitEdges")
    b.link(_socket(rout.outputs, "Geometry"), _socket(split.inputs, "Mesh"))
    g = _socket(split.outputs, "Mesh")
    tri = b.math('ADD', b.helper_int(helper, "rm_offset", b.named("rm_face", 'INT')),
                 b.named("rm_dup", 'INT'))
    g = b.store(g, "rm_tri", tri, 'INT', 'FACE')

    # ---- output vertex id of every corner ---------------------------------
    t = b.named("rm_tri", 'INT')
    foc = b.node("GeometryNodeFaceOfCorner")
    local = _socket(foc.outputs, "Index in Face")
    l1 = b.helper_int(helper, "rm_l1", t)
    l2 = b.helper_int(helper, "rm_l2", t)
    l0 = b.helper_int(helper, "rm_l0", t)
    ia = b.helper_int(helper, "rm_a", t)
    ib = b.helper_int(helper, "rm_b", t)
    ic = b.helper_int(helper, "rm_c", t)
    # local in [l0, l1) -> a ; [l1, l2) -> b ; otherwise -> c
    in_a = b.bool_and(b.compare_int('GREATER_EQUAL', local, l0), b.compare_int('LESS_THAN', local, l1))
    in_b = b.bool_and(b.compare_int('GREATER_EQUAL', local, l1), b.compare_int('LESS_THAN', local, l2))
    vid = b.switch('INT', in_a, b.switch('INT', in_b, ic, ib), ia)
    # whole-face copy: the id comes from the original corner
    whole = b.compare_int('LESS_THAN', l0, 0)
    cid = b.helper_int(helper, "rm_cid", b.named("rm_corner", 'INT'))
    vid = b.switch('INT', whole, vid, cid)
    g = b.store(g, "rm_id", vid, 'INT', 'CORNER')
    # every point of the copies belongs to exactly one corner
    g = b.store(g, "rm_id", b.named("rm_id", 'INT'), 'INT', 'POINT')

    # ---- weld corners with the same id ------------------------------------
    rid = b.named("rm_id", 'INT')
    enc = b.node("ShaderNodeCombineXYZ")
    b.link(b.math('FLOORED_MODULO', rid, SPACING), enc.inputs[0])
    b.link(b.math('FLOOR', b.math('DIVIDE', rid, SPACING)), enc.inputs[1])
    sp = b.node("GeometryNodeSetPosition")
    b.link(g, _socket(sp.inputs, "Geometry"))
    b.link(enc.outputs[0], _socket(sp.inputs, "Position"))
    merge = b.node("GeometryNodeMergeByDistance")
    if hasattr(merge, "mode"):                      # Blender 4.x
        merge.mode = 'ALL'
    else:                                           # Blender 5.x: menu socket
        _socket(merge.inputs, "Mode").default_value = 'All'
    b.link(_socket(sp.outputs, "Geometry"), _socket(merge.inputs, "Geometry"))
    _socket(merge.inputs, "Distance").default_value = 0.25
    g = _socket(merge.outputs, "Geometry")

    # ---- place the output vertices on the live input ----------------------
    rid = b.named("rm_id", 'INT')
    pos_in = b.node("GeometryNodeInputPosition").outputs[0]
    total = None
    for k in range(3):
        vk = b.helper_int(helper, f"rm_v{k}", rid)
        wk = b.helper_float(helper, f"rm_w{k}", rid)
        pk = b.sample(geo_in, pos_in, vk, 'FLOAT_VECTOR')
        sc = b.node("ShaderNodeVectorMath", operation='SCALE')
        b.link(pk, sc.inputs[0])
        b.link(wk, _socket(sc.inputs, "Scale"))
        term = sc.outputs[0]
        if total is None:
            total = term
        else:
            add = b.node("ShaderNodeVectorMath", operation='ADD')
            b.link(total, add.inputs[0])
            b.link(term, add.inputs[1])
            total = add.outputs[0]
    sp2 = b.node("GeometryNodeSetPosition")
    b.link(g, _socket(sp2.inputs, "Geometry"))
    b.link(total, _socket(sp2.inputs, "Position"))
    g = _socket(sp2.outputs, "Geometry")
    for name in ("rm_face", "rm_corner", "rm_dup", "rm_tri", "rm_id"):
        g = b.remove_attr(g, name)

    # ---- pass-through when the bind data does not match -------------------
    stale = b.store(geo_in, "rematching_stale", True, 'BOOLEAN', 'POINT')
    out = b.switch('GEOMETRY', valid, stale, g)

    # never-taken branch that consumes the settings (the bound face count is
    # never negative, but that depends on data, so the inputs count as used)
    never = b.compare_int('LESS_THAN', b.helper_int(helper, "rm_meta", 1), 0)
    keep = out
    for i, (name, stype) in enumerate(SETTINGS):
        keep = b.store(keep, "rematching_setting_%d" % i, gin.outputs[2 + i], _STORE_TYPE[stype], 'POINT')
    out = b.switch('GEOMETRY', never, out, keep)
    b.link(out, gout.inputs[0])

    # tidy layout
    for i, n in enumerate(ng.nodes):
        n.location = ((i % 12) * 220, -(i // 12) * 260)
    gin.location = (-400, 0)
    gout.location = (12 * 220 + 200, 0)
    return ng


def main(path):
    bpy.ops.wm.read_factory_settings(use_empty=True)
    for ng in list(bpy.data.node_groups):
        bpy.data.node_groups.remove(ng)
    ng = build_group()
    ng.use_fake_user = True
    bpy.data.libraries.write(path, {ng}, fake_user=True, compress=True)
    print(f"Written {path} with Blender {bpy.app.version_string}")


if __name__ == "__main__":
    argv = sys.argv
    argv = argv[argv.index("--") + 1:] if "--" in argv else argv[1:]
    main(argv[0] if argv else "nodes.blend")
