# One speed and the same settings for all parts of a product.
import bpy
from bpy.app.handlers import persistent

from . import breaks

GROUP = "bufx_group"       # same text on every object of one Apply
BASE = "bufx_base"         # start, end and lead of an object at speed 1
_busy = False
_testing = False
_seen = {}      # object name -> (node tree name, {setting: value}) as last looked at


def remember(objs):
    """After Apply: note the timing, so Speed can stretch it as a whole."""
    from . import MOD_NAME, get_input
    global _busy
    name = objs[0].name if objs else ""
    _busy = True
    try:
        for o in objs:
            m = o.modifiers.get(MOD_NAME)
            if m is None or o.get(breaks.TAG):
                continue
            o[GROUP] = name
            o[BASE] = [float(get_input(m, "Start Frame") or 0), float(get_input(m, "End Frame") or 0), float(get_input(m, "Plan Lead") or 0), float(get_input(m, "Plan Next") or 0)]
            o.bufx_speed = 1.0
            _seen[o.name] = (m.node_group.name, _shared(m))
    finally:
        _busy = False


def forget(obj):
    for k in (GROUP, BASE):
        if k in obj:
            del obj[k]


def group_of(obj):
    g = obj.get(GROUP)
    return [o for o in bpy.data.objects if o.get(GROUP) == g and BASE in o] if g else []


def _speed_changed(self, context):
    from . import MOD_NAME, get_input, set_input
    global _busy
    if _busy:
        return
    objs = group_of(self)
    if not objs:
        return
    t0 = min(o[BASE][0] for o in objs)
    _busy = True
    try:
        for o in objs:
            s, e, lead, after = (list(o[BASE]) + [0.0])[:4]
            k = self.bufx_speed
            m = o.modifiers.get(MOD_NAME)
            a = int(round(t0 + (s - t0) / k))
            z = max(int(round(t0 + (e - t0) / k)), a + 1)
            set_input(m, "Start Frame", a)
            set_input(m, "End Frame", z)
            if (get_input(m, "Show Until") or 1000000) < 1000000:
                set_input(m, "Show Until", z)
            if lead:
                set_input(m, "Plan Lead", lead / k)
            if after > 0:
                set_input(m, "Plan Next", after / k)
            if o is not self:
                o.bufx_speed = k
    finally:
        _busy = False


def _shared(mod):
    """The settings all parts of a product have in common: not their timing or their own place."""
    from . import OWN_SOCKETS, get_input
    out = {}
    for it in mod.node_group.interface.items_tree:
        if it.item_type == "SOCKET" and it.in_out == "INPUT" and it.name not in OWN_SOCKETS \
                and not it.name.startswith(("Plan", "Range", "Use ")) and it.socket_type != "NodeSocketGeometry":
            v = get_input(mod, it.name)
            out[it.name] = tuple(v) if hasattr(v, "__len__") and not isinstance(v, str) else v
    return out


@persistent


def setting_moved(scene, dg):
    """A slider of one part was moved: the other parts of the product get the same value."""
    from . import MOD_NAME, full_on, own_props, set_input
    if full_on():
        return
    own_props()
    if bpy.app.background and not _testing:
        return
    vl = bpy.context.view_layer
    o = vl.objects.active if vl is not None else None
    if o is None or GROUP not in o or not any(isinstance(u.id, bpy.types.Object) and u.id.original == o for u in dg.updates):
        return
    m = o.modifiers.get(MOD_NAME)
    if m is None or m.type != "NODES" or m.node_group is None:
        return
    if o.animation_data is not None and o.animation_data.action is not None:
        return      # keyed by hand: the value changes on its own
    now, old = _shared(m), _seen.get(o.name)
    _seen[o.name] = (m.node_group.name, now)
    if old is None or old[0] != m.node_group.name:
        return
    new = {k: v for k, v in now.items() if k in old[1] and old[1][k] != v}
    if not new:
        return
    for q in group_of(o):
        w = q.modifiers.get(MOD_NAME)
        if q == o or w is None or w.node_group != m.node_group:
            continue
        for k, v in new.items():
            set_input(w, k, v)
        _seen[q.name] = (w.node_group.name, _shared(w))


def register():
    bpy.app.handlers.depsgraph_update_post.append(setting_moved)


def unregister():
    if setting_moved in bpy.app.handlers.depsgraph_update_post:
        bpy.app.handlers.depsgraph_update_post.remove(setting_moved)
