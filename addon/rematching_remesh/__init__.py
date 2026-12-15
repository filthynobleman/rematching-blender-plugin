# SPDX-License-Identifier: MIT
"""
ReMatching Remesh and Diskify Cut - Blender add-on.

Adds two modifiers:
* "ReMatching Remesh": F. Maggioli, D. Baieri, E. Rodola, S. Melzi.
  ReMatching: Low-Resolution Representations for Scalable Shape
  Correspondence. ECCV 2024. https://github.com/filthynobleman/rematching
* "Diskify Cut": F. Maggioli, S. Melzi. Diskify: a Combinatorial Approach to
  the Computation of Cut Networks on Surfaces. Computers & Graphics, 2026.
  https://github.com/filthynobleman/comb-uv
"""

bl_info = {
    "name": "ReMatching Remesh and Diskify Cut",
    "author": "Filippo Maggioli",
    "version": (0, 2, 0),
    "blender": (4, 2, 0),
    "location": "Properties > Modifiers > Add Modifier > Generate",
    "description": "ReMatching remeshing and Diskify cut networks as modifiers",
    "category": "Mesh",
}

if "bpy" in locals():
    import importlib
    for _m in (core_py, diskify_py, native, engine, modifier):  # noqa: F821
        importlib.reload(_m)
else:
    from . import core_py, diskify_py, native, engine, modifier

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
