# Loads the pictures of the effects for the panel.
import os

import bpy.utils.previews

_pcoll = None


def _dir():
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "previews")


def register():
    global _pcoll
    unregister()
    pcoll = bpy.utils.previews.new()
    pdir = _dir()
    if os.path.isdir(pdir):
        for fname in sorted(os.listdir(pdir)):
            if fname.lower().endswith(".png"):
                key = os.path.splitext(fname)[0]
                try:
                    pcoll.load(key, os.path.join(pdir, fname), "IMAGE")
                except Exception:
                    pass
    _pcoll = pcoll


def unregister():
    global _pcoll
    if _pcoll is not None:
        try:
            bpy.utils.previews.remove(_pcoll)
        except Exception:
            pass
        _pcoll = None


def icon_id(key):
    if _pcoll is None:
        return 0
    ic = _pcoll.get(key)
    return ic.icon_id if ic is not None else 0


def enum_items(base_items, prefix=""):
    """Build Blender EnumProperty 5-tuples with custom icon IDs for template_icon_view."""
    out = []
    for idx, entry in enumerate(base_items):
        key, label = entry[0], entry[1]
        desc = entry[2] if len(entry) > 2 else ""
        ic = icon_id(prefix + key)
        out.append((key, label, desc, ic if ic else "MOD_BUILD", idx))
    return out
