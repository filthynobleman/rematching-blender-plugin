# tools

`make_nodes_blend.py` generates `addon/rematching_remesh/assets/nodes.blend`,
the "ReMatching Build" Geometry Nodes group used by both modifiers.

Always run it with the **oldest supported Blender (4.2 LTS)**: newer releases
load the file through Blender's own versioning, which keeps the node group
working across versions.

    blender-4.2 --background --factory-startup --python tools/make_nodes_blend.py -- addon/rematching_remesh/assets/nodes.blend

(or `python tools/make_nodes_blend.py <output.blend>` with `pip install bpy==4.2.*`
in a Python 3.11 environment).

If the node group changes incompatibly, bump `GROUP_VERSION` here and
`BUILD_VERSION` in `addon/rematching_remesh/modifier.py`.
