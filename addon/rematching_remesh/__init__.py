# SPDX-License-Identifier: MIT
"""
ReMatching Remesh - Blender add-on.

Adds a "ReMatching Remesh" modifier implementing the remeshing algorithm of
"ReMatching: Low-Resolution Representations for Scalable Shape Correspondence"
(F. Maggioli, D. Baieri, E. Rodola, S. Melzi), https://arxiv.org/abs/2305.09274.
"""

bl_info = {
    "name": "ReMatching Remesh",
    "author": "ReMatching plugin contributors (algorithm: Filippo Maggioli et al.)",
    "version": (0, 1, 0),
    "blender": (4, 2, 0),
    "location": "Properties > Modifiers > Add Modifier > Generate > ReMatching Remesh",
    "description": "Remesh to a target number of vertices with the ReMatching algorithm",
    "category": "Mesh",
}

if "bpy" in locals():
    import importlib
    for _m in (core_py, native, engine, modifier):        # noqa: F821
        importlib.reload(_m)
else:
    from . import core_py, native, engine, modifier

import bpy  # noqa: E402


def _update_native(self, _context):
    engine.set_allow_native(self.use_native)


class ReMatchingPreferences(bpy.types.AddonPreferences):
    bl_idname = __package__

    use_native: bpy.props.BoolProperty(
        name="Use Native Library",
        description="Use the compiled library (about 10x faster). The Python fallback "
                    "gives identical results",
        default=True, update=_update_native)

    def draw(self, context):
        col = self.layout.column()
        col.prop(self, "use_native")
        col.label(text="Engine in use: " + engine.description())
        if not native.available():
            col.label(text="Library path: " + native.library_path())


def register():
    bpy.utils.register_class(ReMatchingPreferences)
    try:
        prefs = bpy.context.preferences.addons[__package__].preferences
        engine.set_allow_native(prefs.use_native)
    except Exception:
        pass
    modifier.register()


def unregister():
    modifier.unregister()
    bpy.utils.unregister_class(ReMatchingPreferences)
