"""Textures that sit in the space of the product (Generated or Object coordinates, or no coordinates at all)
slid over the parts as they moved: a drink changed its colour on the way. While an effect is on, the parts wear
copies of those materials that read the place each point had in the whole product. The product's own
materials stay as they are, and a change to them is taken over."""
import time

import bpy
from bpy.app.handlers import persistent

from . import breaker, breaks, nodes

OF = "bufx_copy_of"


def _slots(obj):
    return [s.material for s in obj.material_slots]


def _needs(m):
    return m is not None and m.node_tree is not None and breaker._placed(m.node_tree)


def _fresh(m):
    c = m.copy()
    c.name = f"{nodes.PREFIX}{m.name}"
    c["bufx_generated"] = "inside"
    c[OF] = m
    breaker._pin(c.node_tree, {})
    return c


def _copy_of(m):
    return next((c for c in bpy.data.materials if c.get(OF) == m), None) or _fresh(m)


def _mods(obj):
    from . import MOD_FLOAT_NAMES
    return [w for w in obj.modifiers if w.name in MOD_FLOAT_NAMES and w.type == "NODES" and w.node_group is not None]


def pin(obj):
    """Tell the effects on this object which materials to swap, and where the product's texture box is."""
    from . import get_input, set_input
    if obj.type != "MESH" or breaks.kind_of(obj) or obj.get("bufx_generated"):
        return
    todo = [(i, m) for i, m in enumerate(_slots(obj)) if _needs(m)][:nodes.PINS]
    me = obj.data
    for mod in _mods(obj):
        if get_input(mod, "Keep Textures") is None:
            continue
        set_input(mod, "Keep Textures", bool(todo))
        set_input(mod, "Texture Middle", tuple(me.texspace_location))
        set_input(mod, "Texture Size", tuple(max(abs(c), 1e-9) for c in me.texspace_size))
        for k in range(nodes.PINS):
            i, m = todo[k] if k < len(todo) else (-1, None)
            set_input(mod, f"Texture Slot {k + 1}", i)
            set_input(mod, f"Texture Material {k + 1}", _copy_of(m) if m is not None else None)


def _stale(obj):
    """Another material was put on the product, or one began or stopped to need a copy."""
    from . import get_input
    want = [(i, m) for i, m in enumerate(_slots(obj)) if _needs(m)][:nodes.PINS]
    for mod in _mods(obj):
        if get_input(mod, "Keep Textures") is None:
            continue
        have = [(get_input(mod, f"Texture Slot {k + 1}"), get_input(mod, f"Texture Material {k + 1}")) for k in range(nodes.PINS)]
        have = [(i, c.get(OF) if c is not None else None) for i, c in have if i >= 0]
        if have != want:
            return True
    return False


_edited = set()
_last = {"at": 0.0}


def refresh():
    """Take over what was changed on the product's own materials."""
    if time.time() - _last["at"] < 0.25 or bpy.context.mode != "OBJECT" and not _testing:      # still being changed: one step for all of it
        return 0.25
    names, done = set(_edited), False
    _edited.clear()
    for old in [c for c in bpy.data.materials if c.get(OF) is not None and c[OF].name in names]:
        m = old[OF]
        if _needs(m):
            done = True
            old.user_remap(_fresh(m))
            bpy.data.materials.remove(old)
    for o in bpy.data.objects:
        if o.type == "MESH" and _mods(o) and not breaks.kind_of(o) and _stale(o):
            pin(o)
            done = True
    if done:
        breaks.note()
    return None


@persistent


def material_edited(scene, dg):
    if bpy.app.background and not _testing or hasattr(bpy.types.Scene, "buildup_fx"):
        return      # with the full version switched on too, that one does it
    if time.time() - breaks._step["at"] < 0.3:      # undo and redo bring the textures back too
        return
    hit = False
    for u in dg.updates:
        i = u.id.original
        if isinstance(i, bpy.types.Material) and i.get(OF) is None:
            if any(_mods(o) and i in _slots(o) for o in bpy.data.objects if o.type == "MESH"):
                _edited.add(i.name)
                hit = True
        elif isinstance(i, bpy.types.Object) and i.type == "MESH" and not i.get("bufx_generated") and _mods(i) and _stale(i):
            hit = True
    if hit:
        _last["at"] = time.time()
    if hit and not bpy.app.timers.is_registered(refresh):
        bpy.app.timers.register(refresh, first_interval=0.25)


_testing = False


def register():
    bpy.app.handlers.depsgraph_update_post.append(material_edited)


def unregister():
    if material_edited in bpy.app.handlers.depsgraph_update_post:
        bpy.app.handlers.depsgraph_update_post.remove(material_edited)
    if bpy.app.timers.is_registered(refresh):
        bpy.app.timers.unregister(refresh)
    _edited.clear()
