# Build-Up FX Free: Detonation, Pop In and Grow, three animated effects for any product, with a one click panel.
# Panel: 3D Viewport > Sidebar (N) > Build-Up FX Free.

import random

import bpy
from bpy.props import BoolProperty, EnumProperty, FloatProperty, IntProperty, PointerProperty
from mathutils import Vector

from . import nodes
from . import breaks, pins, speed, ui_previews

# the same names as in the full version: it takes these effects over as they are
MOD_NAME = "Build-Up FX"
FLOAT_MOD_NAME = "Build-Up FX Float"
MOD_FLOAT_NAMES = (MOD_NAME, FLOAT_MOD_NAME)
STORE_URL = "https://polyember.com/buildup-fx/?s=addon-buildup_fx_free-site"
# sliders shown first; everything else is under More
MAIN = {"POP_IN": ("Spring", "Stagger", "Bounces"), "GROW": ("Direction",)}
KEPT_MAIN = ("speed", "hit_frame", "slow", "count", "force")
KEPT_MORE = ("hold", "reverse", None, "kind", "crumbs", "mess", "gravity", "floor", "floor_z", "vanish", "inside", "seed")
OWN_SOCKETS = ("Geometry", "Show From", "Show Until", "Start Frame", "End Frame", "Reverse", "Controller", "Falloff") + nodes.PIN_SOCKETS
HIDDEN_UI_SOCKETS = ("Geometry", "Show From", "Show Until", "Controller", "Falloff") + nodes.PLAN_SOCKETS + nodes.PIN_SOCKETS
_EFFECT_DESC = {
    "DETONATION": "Bursts from inside, hangs in the air",
    "POP_IN": "Springs up, loose parts one by one",
    "GROW": "Grows out of the floor",
}


def _effect_enum_items(self, context):
    return ui_previews.enum_items([(k, label, _EFFECT_DESC[k]) for k, label, _fn in nodes.EFFECTS], "fx_")


class BUFXF_Settings(bpy.types.PropertyGroup):
    effect: EnumProperty(name="Effect", items=_effect_enum_items)
    start: IntProperty(name="Start", default=1, description="Frame the first object starts building")
    length: IntProperty(name="Length", default=48, min=1, description="Frames each object takes to build")
    offset: IntProperty(name="Offset", default=6, min=0, description="Frames between one object starting and the next")
    order: EnumProperty(
        name="Order",
        items=[
            ("X", "Left to Right", "Sort selected objects along X"),
            ("Z", "Bottom to Top", "Sort selected objects along Z"),
            ("NAME", "By Name", "Sort selected objects by name"),
            ("RANDOM", "Random", "Shuffle selected objects"),
        ],
        default="X",
    )
    burst: PointerProperty(type=breaks.BUFXF_Blast)
    reverse: BoolProperty(name="Reverse", default=False, description="Play backwards: object takes itself apart")
    more: BoolProperty(name="More", default=False, description="All other settings")


def full_on():
    """The full version is switched on too: it has these effects and does the work."""
    return hasattr(bpy.types.Scene, "buildup_fx")


def own_props():
    """What an object remembers. Under the names of the full version, so it can go on with the same objects."""
    if full_on():
        return
    if not hasattr(bpy.types.Object, "bufx_break"):
        bpy.types.Object.bufx_break = PointerProperty(type=breaks.BUFXF_Blast)
    if not hasattr(bpy.types.Object, "bufx_speed"):
        bpy.types.Object.bufx_speed = FloatProperty(name="Speed", default=1.0, min=0.05, max=10.0, update=speed._speed_changed,
                                                    description="Makes the whole animation of this product faster or slower")


def _sorted(objs, order):
    if order == "X":
        return sorted(objs, key=lambda o: o.matrix_world.translation.x)
    if order == "Z":
        return sorted(objs, key=lambda o: o.matrix_world.translation.z)
    if order == "NAME":
        return sorted(objs, key=lambda o: o.name)
    objs = list(objs)
    random.Random(len(objs)).shuffle(objs)
    return objs


def _identifier(tree, name):
    if tree is None:
        return None
    for item in tree.interface.items_tree:
        if item.item_type == "SOCKET" and item.in_out == "INPUT" and item.name == name:
            return item.identifier
    return None


def get_input(mod, name):
    if mod is None or mod.node_group is None:
        return None
    ident = _identifier(mod.node_group, name)
    if ident is None:
        return None
    props = getattr(mod, "properties", None)
    if props is not None:
        return getattr(props.inputs, ident).value
    return mod.get(ident)


def set_input(mod, name, value):
    if mod is None or mod.node_group is None:
        return
    ident = _identifier(mod.node_group, name)
    if ident is None:
        return
    props = getattr(mod, "properties", None)
    if props is not None:
        getattr(props.inputs, ident).value = value
    else:
        mod[ident] = value
    if mod.id_data is not None:
        mod.id_data.update_tag()


def _parts_stand_apart(context, obj, direction=(0.0, 0.0, 1.0)):
    """Grow: True when the pieces that stand on the base are separate products (an array of
    bottles), False when they touch each other (a pile of lemon wedges, a bottle and its
    label). Measured on the evaluated mesh in world space, so modifiers, unapplied scale and
    turned parents do not matter: the footprints of the base pieces, seen along the growth
    direction, must not overlap."""
    import numpy as np
    changed = _toggle_bufx([obj], False)
    try:
        dg = context.evaluated_depsgraph_get()
        ev = obj.evaluated_get(dg)
        me = ev.to_mesh()
        n = len(me.vertices)
        co = np.empty(n * 3, dtype=np.float64)
        me.vertices.foreach_get("co", co)
        ed = np.empty(len(me.edges) * 2, dtype=np.int64)
        me.edges.foreach_get("vertices", ed)
        ev.to_mesh_clear()
    finally:
        for m in changed:
            m.show_viewport = True
    if n == 0:
        return True
    a = np.array(obj.matrix_world)
    w = co.reshape(-1, 3) @ a[:3, :3].T + a[:3, 3]
    ed = ed.reshape(-1, 2)
    lab = np.arange(n)
    for _ in range(200):
        if len(ed) == 0:
            break
        m = np.minimum(lab[ed[:, 0]], lab[ed[:, 1]])
        new = lab.copy()
        np.minimum.at(new, ed[:, 0], m)
        np.minimum.at(new, ed[:, 1], m)
        new = new[new]
        if np.array_equal(new, lab):
            break
        lab = new
    d = np.asarray(direction, dtype=np.float64)
    d = d / max(np.linalg.norm(d), 1e-12)
    u = np.cross(d, (1.0, 0.0, 0.0) if abs(d[0]) < 0.9 else (0.0, 1.0, 0.0))
    u /= np.linalg.norm(u)
    v = np.cross(d, u)
    h = w @ d
    lo, span = h.min(), max(h.max() - h.min(), 1e-12)
    ids, inv = np.unique(lab, return_inverse=True)
    hmin = np.full(len(ids), np.inf)
    np.minimum.at(hmin, inv, h)
    base = np.nonzero(hmin <= lo + 0.05 * span)[0]
    if len(base) < 2:
        return True
    pu, pv = w @ u, w @ v
    boxes = []
    for k in base:
        sel = inv == k
        boxes.append((pu[sel].min(), pu[sel].max(), pv[sel].min(), pv[sel].max()))
    gap = 0.002 * float(np.linalg.norm(w.max(axis=0) - w.min(axis=0)))
    for i in range(len(boxes)):
        for j in range(i + 1, len(boxes)):
            a_, b_ = boxes[i], boxes[j]
            if a_[0] - gap <= b_[1] and b_[0] - gap <= a_[1] and a_[2] - gap <= b_[3] and b_[2] - gap <= a_[3]:
                return False
    return True


def _ensure_object_mode(context):
    if context.mode != "OBJECT":
        try:
            bpy.ops.object.mode_set(mode="OBJECT")
        except Exception:
            pass


def apply_effect(obj, key, start, end, reverse=False, context=None):
    tree = nodes.get_group(key)
    mod = obj.modifiers.get(MOD_NAME)
    controller, falloff = get_input(mod, "Controller"), get_input(mod, "Falloff")
    if mod is not None and (mod.type != "NODES" or mod.node_group != tree):
        obj.modifiers.remove(mod)
        mod = None
    if mod is None:
        mod = obj.modifiers.new(MOD_NAME, "NODES")
        mod.node_group = tree
    set_input(mod, "Start Frame", start)
    set_input(mod, "End Frame", end)
    set_input(mod, "Reverse", reverse)
    if controller is not None:
        set_input(mod, "Controller", controller)
    if falloff is not None:
        set_input(mod, "Falloff", falloff)
    if key == "GROW" and context is not None:
        d = get_input(mod, "Direction")
        set_input(mod, "Parts Apart", _parts_stand_apart(context, obj, tuple(d) if d is not None else (0.0, 0.0, 1.0)))
    set_input(mod, "Plan", False)
    set_input(mod, "Show From", -1000000)
    set_input(mod, "Show Until", 1000000)
    flt = obj.modifiers.get(FLOAT_MOD_NAME)
    if flt is not None:
        idx_build = list(obj.modifiers).index(mod)
        idx_float = list(obj.modifiers).index(flt)
        if idx_build > idx_float:
            obj.modifiers.move(idx_build, idx_float)
    obj.update_tag()
    return mod


def apply_pop_products(context, objs, st):
    """Pop In on several selected objects: each one is a rigid piece, in an order in which none cuts another."""
    from . import plan
    import numpy as np
    rewire_readers(objs)
    for o in objs:
        apply_effect(o, "POP_IN", st.start, st.start + st.length, st.reverse, context=context)
    changed = _toggle_bufx(objs, False)
    try:
        P = plan.Planner(objs, context.evaluated_depsgraph_get())
    finally:
        for m in changed:
            m.show_viewport = True
    P.merge_drinks()
    order_pos = {o.name: i for i, o in enumerate(_sorted(objs, st.order))}
    starts, leads = _plan_pop(P, st, order_pos, len(objs))
    for gi, g in enumerate(P.groups):
        g_lo, g_hi = P.gbox(g)
        piv_w = Vector(P.pivot(g))
        for ui in g:
            o = P.units[ui].obj
            m = o.modifiers.get(MOD_NAME)
            s, e = starts[gi]
            set_input(m, "Start Frame", int(s))
            set_input(m, "End Frame", int(e))
            set_input(m, "Plan", True)
            set_input(m, "Plan Offset", (0.0, 0.0, 0.0))
            set_input(m, "Plan Lead", float(leads[gi]))
            set_input(m, "Plan Pivot", tuple(o.matrix_world.inverted_safe() @ piv_w))
            set_input(m, "Plan Share", float(np.linalg.norm(np.asarray(g_hi) - np.asarray(g_lo)) / max(P.diag, 1e-9)))
            o.update_tag()
    return len(P.groups)


REST_TAG = "bufx_rest_of"
REWIRE_TAG = "bufx_rewired"
INTERNAL_COLL = "Build-Up FX Internal (do not edit)"


def _eval_world_points(context, objs):
    """World positions of the evaluated vertices of each object (Build-Up FX switched off), so
    modifiers, unapplied scale, odd origins and turned parents do not matter."""
    import numpy as np
    changed = _toggle_bufx(objs, False)
    out = []
    try:
        dg = context.evaluated_depsgraph_get()
        for obj in objs:
            ev = obj.evaluated_get(dg)
            me = ev.to_mesh()
            n = len(me.vertices)
            co = np.empty(n * 3, dtype=np.float64)
            me.vertices.foreach_get("co", co)
            ev.to_mesh_clear()
            a = np.array(obj.matrix_world)
            out.append(co.reshape(-1, 3) @ a[:3, :3].T + a[:3, 3])
    finally:
        for m in changed:
            m.show_viewport = True
    return out


def _product_groups(pts):
    """Selected objects whose world shapes touch or overlap (a bottle and its cap, a can and
    its label) are one product. Returns lists of indices, in selection order."""
    import numpy as np
    every = np.concatenate([p for p in pts if len(p)] or [np.zeros((1, 3))])
    gap = 0.01 * float(np.linalg.norm(every.max(axis=0) - every.min(axis=0)))
    boxes = [(p.min(axis=0), p.max(axis=0)) if len(p) else None for p in pts]
    lab = list(range(len(pts)))

    def root(i):
        while lab[i] != i:
            i = lab[i]
        return i
    for i in range(len(pts)):
        for j in range(i + 1, len(pts)):
            if boxes[i] is None or boxes[j] is None:
                continue
            if np.all(boxes[i][0] - gap <= boxes[j][1]) and np.all(boxes[j][0] - gap <= boxes[i][1]):
                lab[root(j)] = root(i)
    groups = {}
    for i in range(len(pts)):
        groups.setdefault(root(i), []).append(i)
    return sorted(groups.values(), key=lambda g: min(g))


def apply_grow_products(context, objs, st):
    """Grow on several selected objects. Objects whose shapes touch or overlap (a bottle and
    its cap, a can and its label) are one product: they start together and grow from the one
    base point of the whole product, so nothing floats off. Objects that stand apart (separate
    bottles) each grow from their own base, staggered by Offset. Returns the product count."""
    import numpy as np
    rewire_readers(objs)
    for o in objs:
        apply_effect(o, "GROW", st.start, st.start + st.length, st.reverse, context=context)
    pts = _eval_world_points(context, objs)
    d = np.asarray(get_input(objs[0].modifiers.get(MOD_NAME), "Direction") or (0.0, 0.0, 1.0), dtype=np.float64)
    d = d / max(np.linalg.norm(d), 1e-12)
    groups = _product_groups(pts)
    u = np.cross(d, (1.0, 0.0, 0.0) if abs(d[0]) < 0.9 else (0.0, 1.0, 0.0))
    u /= np.linalg.norm(u)
    v = np.cross(d, u)
    for rank, members in enumerate(groups):
        s0 = st.start + rank * st.offset
        if len(members) == 1:
            m = objs[members[0]].modifiers.get(MOD_NAME)
            set_input(m, "Start Frame", s0)
            set_input(m, "End Frame", s0 + st.length)
            continue
        w = np.concatenate([pts[i] for i in members if len(pts[i])])
        h = w @ d
        lo, span = h.min(), max(h.max() - h.min(), 1e-12)
        foot = w[h <= lo + 0.05 * span]
        pu, pv = foot @ u, foot @ v
        piv = d * lo + u * 0.5 * (pu.min() + pu.max()) + v * 0.5 * (pv.min() + pv.max())
        for i in members:
            o = objs[i]
            m = o.modifiers.get(MOD_NAME)
            set_input(m, "Start Frame", s0)
            set_input(m, "End Frame", s0 + st.length)
            set_input(m, "Plan", True)
            set_input(m, "Plan Pivot", tuple(o.matrix_world.inverted_safe() @ Vector(piv)))
            o.update_tag()
    return len(groups)


def _internal_collection():
    """One hidden collection that holds the add-on's helper objects."""
    coll = bpy.data.collections.get(INTERNAL_COLL)
    if coll is None:
        coll = bpy.data.collections.new(INTERNAL_COLL)
        coll.hide_render = True
        coll.hide_select = True
    scene = bpy.context.scene
    if coll.name not in scene.collection.children:
        scene.collection.children.link(coll)
    lc = bpy.context.view_layer.layer_collection.children.get(coll.name)
    if lc is not None:
        lc.hide_viewport = True
    return coll


def _drop_internal_collection():
    coll = bpy.data.collections.get(INTERNAL_COLL)
    if coll is not None and len(coll.all_objects) == 0:
        bpy.data.collections.remove(coll)


def _rest_proxy(src):
    """Hidden linked copy of src without Build-Up FX modifiers that follows src exactly."""
    for o in bpy.data.objects:
        if o.get(REST_TAG) == src.name:
            return o
    p = src.copy()
    p.name = src.name + " (BUFX rest)"
    for m in list(p.modifiers):
        if m.name in (MOD_NAME, FLOAT_MOD_NAME):
            p.modifiers.remove(m)
    for c in list(p.constraints):
        p.constraints.remove(c)
    p.animation_data_clear()
    p.parent = None
    con = p.constraints.new("COPY_TRANSFORMS")
    con.target = src
    p[REST_TAG] = src.name
    _internal_collection().objects.link(p)
    p.hide_render = True
    p.hide_select = True
    p.display_type = "BOUNDS"
    try:
        p.hide_set(True)
    except RuntimeError:
        pass
    return p


def _object_inputs(mod):
    """(label, getter, setter) for every object input of a modifier that reads another object."""
    out = []
    if mod.type == "NODES" and mod.node_group is not None and mod.name not in (MOD_NAME, FLOAT_MOD_NAME):
        for it in mod.node_group.interface.items_tree:
            if it.item_type == "SOCKET" and it.in_out == "INPUT" and it.socket_type == "NodeSocketObject":
                out.append((it.name, lambda n=it.name: get_input(mod, n), lambda v, n=it.name: set_input(mod, n, v)))
    elif mod.name not in (MOD_NAME, FLOAT_MOD_NAME):
        # every other modifier that points at an object (Shrinkwrap target, Boolean cutter,
        # Data Transfer source, Surface Deform target, Array caps, Mirror object): read from the
        # modifier itself, so no list of modifier types has to be kept
        for prop in mod.bl_rna.properties:
            if prop.type != "POINTER" or prop.is_readonly:
                continue
            ft = getattr(prop, "fixed_type", None)
            if ft is None or ft.identifier != "Object":
                continue
            ident = prop.identifier
            out.append((ident, lambda i=ident: getattr(mod, i), lambda v, i=ident: setattr(mod, i, v)))
    return out


def rewire_readers(objs):
    """A selected object whose own modifiers read another selected object's geometry (a
    liquid built from its glass, a boolean cutter) would be moved twice: once through the
    source and once by its own effect. Point those inputs at a hidden rest copy of the
    source, so every selected part moves exactly once and the parts stay together."""
    import json
    sel = {o.name for o in objs}
    n = 0
    for r in objs:
        done = json.loads(r.get(REWIRE_TAG, "{}"))
        for mod in r.modifiers:
            for label, get, put in _object_inputs(mod):
                v = get()
                if v is None or v is r or v.name not in sel:
                    continue
                put(_rest_proxy(v))
                done[f"{mod.name}\t{label}"] = v.name
                n += 1
        if done:
            r[REWIRE_TAG] = json.dumps(done)
            r.update_tag()
    return n


def restore_readers(objs):
    import json
    for r in objs:
        done = json.loads(r.get(REWIRE_TAG, "{}"))
        if not done:
            continue
        for key, src_name in done.items():
            mname, label = key.split("\t")
            mod = r.modifiers.get(mname)
            src = bpy.data.objects.get(src_name)
            if mod is None or src is None:
                continue
            for lab, _get, put in _object_inputs(mod):
                if lab == label:
                    put(src)
        del r[REWIRE_TAG]
        r.update_tag()
    used = set()
    for o in bpy.data.objects:
        for v in json.loads(o.get(REWIRE_TAG, "{}")).values():
            used.add(v)
    for o in list(bpy.data.objects):
        if o.get(REST_TAG) is not None and o.get(REST_TAG) not in used:
            bpy.data.objects.remove(o)
    _drop_internal_collection()


def _toggle_bufx(objs, show):
    changed = []
    for o in objs:
        for name in (MOD_NAME, FLOAT_MOD_NAME):
            m = o.modifiers.get(name)
            if m is not None and m.show_viewport != show:
                m.show_viewport = show
                changed.append(m)
    return changed


def _plan_pop(P, st, order_pos, n_objs):
    """Pop In order: a group whose shrink cone can cut another group pops first and is
    finished before the other appears. Groups that cut each other both ways pop together
    about one pivot. Nearby groups never pop at the same time."""
    import numpy as np
    # a label shrinkwrapped onto a can (a skin on another part) pops with that part, about
    # the same pivot at the same time: alone it would float as an empty tube
    P.merge_skins()
    P.pivot_fixed = {}

    def up(g):
        """True for a part that does not stand on the floor of the selection."""
        return P.gbox(g)[0][2] > P.lo[2] + 0.05 * P.diag

    def early(gi, gj):
        """gi would have to pop before gj, alone in the air, with gj under it (a cap over its
        spray head): the bottle then grew hanging from its cap."""
        return up(gi) and not up(gj) and P.cone_cuts(gi, gj)

    # a part in a two way conflict first tries other pivots inside its own box (for example
    # the face it sticks out of), so it can shrink without sinking into its neighbour
    n = len(P.groups)
    for i in range(n):
        gi = P.groups[i]
        mutual = [j for j in range(n) if j != i and (early(gi, P.groups[j]) or P.cone_cuts(gi, P.groups[j]) and P.cone_cuts(P.groups[j], gi))]
        if not mutual:
            continue
        best, best_n = None, None
        for q in P.pivot_candidates(gi):
            P.pivot_fixed[tuple(gi)] = q
            k = sum(1 for j in range(n) if j != i and P.cone_cuts(gi, P.groups[j]))
            if best_n is None or k < best_n:
                best, best_n = q, k
            if k == 0:
                break
        P.pivot_fixed[tuple(gi)] = best
    changed = True
    while changed:
        changed = False
        n = len(P.groups)
        for i in range(n):
            for j in range(i + 1, n):
                a, b = P.groups[i], P.groups[j]
                if early(a, b) or early(b, a) or P.cone_cuts(a, b) and P.cone_cuts(b, a):
                    P.merge(i, j)
                    changed = True
                    break
            if changed:
                break
    n = len(P.groups)
    prio = [min(order_pos[P.units[j].obj.name] for j in g) for g in P.groups]
    # parts this close count as resting on each other (a tab modelled a hair above its lid):
    # the second one waits until the first has settled, or it would hover over its spring
    near = max(P.pad, 0.01 * P.diag)
    before = {i: set() for i in range(n)}
    adj = {i: set() for i in range(n)}
    for i in range(n):
        for j in range(i + 1, n):
            lo_i, hi_i = P.gbox(P.groups[i])
            lo_j, hi_j = P.gbox(P.groups[j])
            if np.any(hi_i < lo_j - near) or np.any(hi_j < lo_i - near):
                continue
            adj[i].add(j)
            adj[j].add(i)
            if P.cone_cuts(P.groups[i], P.groups[j]):
                before[j].add(i)
            elif P.cone_cuts(P.groups[j], P.groups[i]):
                before[i].add(j)
            elif (up(P.groups[i]), prio[i]) <= (up(P.groups[j]), prio[j]):
                # the part that stands on the floor first, then the user's order
                before[j].add(i)
            else:
                before[i].add(j)
    # topological order, user order breaks ties
    done, seq = set(), []
    while len(seq) < n:
        ready = [i for i in range(n) if i not in done and before[i] <= done]
        if not ready:
            ready = [min((i for i in range(n) if i not in done), key=lambda i: prio[i])]
        # the product grows out of what already stands: a part that touches a part already
        # there goes before one that would appear alone in the air (a housing that sits on
        # the centre section waits for it)
        grown = [i for i in ready if adj[i] & done]
        i = min(grown or ready, key=lambda i: prio[i])
        seq.append(i)
        done.add(i)
    # a part grows out of what already stands when it pops: its pivot is the face of its box
    # nearest a part that popped before it and touches it (a block on a base grows up from
    # the base, never shrinks into mid air about its own middle); with nothing under it, it
    # grows up from its own bottom like a thing that stands on the floor
    for k, i in enumerate(seq):
        g = P.groups[i]
        if tuple(g) in P.pivot_fixed:
            continue
        lo_i, hi_i = P.gbox(g)
        # parts that pop together (a label with its can) share a pivot inside every one of
        # their boxes, so none of them leaves its own place while it grows
        olo = np.max([P.units[u].lo for u in g], axis=0)
        ohi = np.min([P.units[u].hi for u in g], axis=0)
        if np.any(olo > ohi):
            if len(g) > 1 and not up(g):
                # no spot inside all of them (a cap and a label): one piece from the floor up
                P.pivot_fixed[tuple(g)] = np.array((0.5 * (lo_i[0] + hi_i[0]), 0.5 * (lo_i[1] + hi_i[1]), lo_i[2]))
            continue
        c = 0.5 * (olo + ohi)
        faces = []
        for ax in range(3):
            for v in (olo[ax], ohi[ax]):
                q = c.copy()
                q[ax] = v
                faces.append(q)
        best, best_d = None, None
        for j in seq[:k]:
            lo_j, hi_j = P.gbox(P.groups[j])
            if np.any(hi_i < lo_j - near) or np.any(hi_j < lo_i - near):
                continue
            for u in P.groups[j]:
                bvh = P.units[u].bvh
                if bvh is None:
                    continue
                for q in faces:
                    hit = bvh.find_nearest(Vector(q))
                    if hit[0] is not None and (best_d is None or hit[3] < best_d):
                        best, best_d = q, hit[3]
        if best is None:
            best = faces[4]
        P.pivot_fixed[tuple(g)] = best
    budget = (n_objs - 1) * st.offset + st.length
    length, offset = st.length, st.offset
    while True:
        start = {}
        last = None
        for k, i in enumerate(seq):
            s = k * offset
            for j in before[i]:
                s = max(s, start[j] + length)
            # every part pops on its own beat: two parts waiting on the same part would
            # otherwise start on the same frame and read as one piece
            if last is not None:
                s = max(s, last + max(offset, 2))
            start[i] = s
            last = s
        span = max(start.values()) + length
        if span <= budget or length <= 4:
            break
        f = budget / span
        length = max(4, int(length * f))
        offset = max(0, int(offset * f))
    end_all = max(start.values())
    out_t, out_lead = [], []
    for i in range(n):
        s = start[i] if not st.reverse else end_all - start[i]
        out_t.append((st.start + s, st.start + s + length))
        out_lead.append(0.0)
    return out_t, out_lead


def _effect_key(mod):
    if mod is None or mod.type != "NODES" or mod.node_group is None:
        return None
    return next((k for k, label, _fn in nodes.EFFECTS if mod.node_group.name.split(".")[0] == nodes.PREFIX + label), None)


def _from_full(obj):
    """This object wears an effect only the full version can change or take off."""
    helper = breaks.helper_of(obj)
    if helper is not None:
        return breaks.kind_of(helper) != breaks.KEY
    mod = obj.modifiers.get(MOD_NAME)
    return "bufx_from_whole" in obj or mod is not None and _effect_key(mod) is None


def _clear_break(obj):
    """Another effect takes over, or Remove: the pieces and helpers of a burst go."""
    if obj.get(breaks.TAG):
        mod = obj.modifiers.get(MOD_NAME)
        if mod is not None:
            obj.modifiers.remove(mod)
        breaks.release(obj)
        _drop_internal_collection()


def run_effect(context, objs, key, st):
    """Put one effect on the objects of one or more products. Returns a line for the user."""
    taken = [o.name for o in objs if _from_full(o)]
    if taken:
        raise ValueError(f"{taken[0]} has an effect of the full Build-Up FX. Remove that one first")
    objs = _sorted(objs, st.order)
    for o in objs:
        speed.forget(o)
    if key == breaks.KEY:
        return breaks.apply(context, objs, st.burst, st.start)
    for o in objs:
        _clear_break(o)
    if len(objs) > 1 and key == "POP_IN":
        groups = apply_pop_products(context, objs, st)
        msg = f"{len(objs)} parts"
        if groups < len(objs):
            n = len(objs) - groups
            msg += f", {n} of them {'stays' if n == 1 else 'stay'} with the part they sit in"
    elif len(objs) > 1:
        msg = f"{len(objs)} parts, {apply_grow_products(context, objs, st)} product(s)"
    else:
        apply_effect(objs[0], key, st.start, st.start + st.length, st.reverse, context=context)
        msg = "1 object"
    for o in objs:
        pins.pin(o)
    speed.remember(objs)
    return msg


def _tidy():
    """After Remove: node trees and glow materials of the add-on that nothing uses any more."""
    breaks._clean()      # after the modifiers are gone: a drink's material hangs on them
    for _k in range(2):  # an effect first, then the groups it was built with
        for t in [t for t in bpy.data.node_groups if t.name.startswith(nodes.PREFIX) and t.users == 0]:
            bpy.data.node_groups.remove(t)
    own = [m for m in bpy.data.materials if m.name.startswith("BUFX ")]
    # asked from the file itself: the plain user count stays too high after a modifier is removed
    for m, users in bpy.data.user_map(subset=own).items() if own else ():
        if not users - {m} and not m.use_fake_user:
            bpy.data.materials.remove(m)


class BUFXF_OT_apply(bpy.types.Operator):
    bl_idname = "buildup_fx_free.apply"
    bl_label = "Apply"
    bl_description = "Put the chosen effect on the selected product. Select all of its parts"
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context):
        return not full_on() and any(o.type == "MESH" for o in context.selected_objects)

    def execute(self, context):
        own_props()
        st = context.scene.buildup_fx_free
        objs = [o for o in context.selected_objects if o.type == "MESH"]
        _ensure_object_mode(context)
        try:
            msg = run_effect(context, objs, st.effect, st)
        except ValueError as ex:
            self.report({"ERROR"}, str(ex))
            return {"CANCELLED"}
        # the panel shows the sliders of the active object, so that has to be a part of the product
        act = context.view_layer.objects.active
        if act is None or act.modifiers.get(MOD_NAME) is None:
            on = [o for o in objs if o.modifiers.get(MOD_NAME) is not None]
            if on:
                context.view_layer.objects.active = max(on, key=lambda o: o.dimensions.length)
        self.report({"INFO"}, msg)
        return {"FINISHED"}


class BUFXF_OT_remove(bpy.types.Operator):
    bl_idname = "buildup_fx_free.remove"
    bl_label = "Remove"
    bl_description = "Take the effect off the selected objects"
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context):
        return not full_on()

    def execute(self, context):
        own_props()
        objs = [o for o in context.selected_objects if not _from_full(o)]
        n = 0
        # a burst is one thing for the whole product: with one part of it selected, the others go back too.
        # A duplicate of the product carries the same mark, it must not take the first one along
        for helper in {h.name: h for h in map(breaks.helper_of, objs) if h is not None}.values():
            product = breaks.product_of(helper)
            if any(o in product for o in objs):
                objs += [o for o in product if o not in objs]
        restore_readers(objs)
        for obj in objs:
            n += bool(obj.get(breaks.TAG))
            _clear_break(obj)
            speed.forget(obj)
            mod = obj.modifiers.get(MOD_NAME)
            if mod is not None:
                obj.modifiers.remove(mod)
                n += 1
        if n:
            _tidy()
        self.report({"INFO"}, f"Removed from {n} object(s)")
        return {"FINISHED"}


class BUFXF_OT_fit_range(bpy.types.Operator):
    bl_idname = "buildup_fx_free.fit_range"
    bl_label = "Fit Timeline"
    bl_description = "Set the scene frame range to cover every Build-Up FX effect, plus a short hold"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        lo, hi = None, None
        for obj in context.scene.objects:
            mod = obj.modifiers.get(MOD_NAME)
            if mod is None or mod.node_group is None:
                continue
            s, e = get_input(mod, "Start Frame"), get_input(mod, "End Frame")
            if s is None or e is None:
                continue
            lo = s if lo is None else min(lo, s)
            hi = e if hi is None else max(hi, e)
        if lo is None:
            self.report({"WARNING"}, "No Build-Up FX effects in this scene")
            return {"CANCELLED"}
        context.scene.frame_start = int(lo)
        context.scene.frame_end = int(hi) + 24
        return {"FINISHED"}


def _draw_kept(layout, st, names):
    col = layout.column(align=True)
    for n in names:
        if n is None:
            col.separator()
        elif not (n == "floor_z" and not st.floor or n == "hold" and st.slow <= 0.0):
            col.prop(st, n)


def _draw_mod_inputs(layout, mod, key, more):
    """The sliders of an effect that is on the object: the main ones, or all the others."""
    main = MAIN[key]
    props = getattr(mod, "properties", None)
    col = layout.column(align=True)
    col.use_property_decorate = True
    items = [i for i in mod.node_group.interface.items_tree if i.item_type == "SOCKET" and i.in_out == "INPUT" and i.name not in HIDDEN_UI_SOCKETS]
    if not more:
        items = sorted((i for i in items if i.name in main), key=lambda i: main.index(i.name))
    for item in items:
        if more and item.name in main or getattr(item, "hide_in_modifier", False):
            continue
        ident = item.identifier
        if props is not None and hasattr(props.inputs, ident):
            col.prop(getattr(props.inputs, ident), "value", text=item.name)
        elif ident in mod:
            col.prop(mod, f'["{ident}"]', text=item.name)


class BUFXF_PT_panel(bpy.types.Panel):
    bl_label = "Polyember Build-Up FX Free"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Build-Up FX Free"

    def _fold(self, layout, st, prop):
        on = getattr(st, prop)
        row = layout.row()
        row.use_property_split = False
        row.alignment = "LEFT"
        row.prop(st, prop, icon="TRIA_DOWN" if on else "TRIA_RIGHT", emboss=False)
        return on

    def draw(self, context):
        st = context.scene.buildup_fx_free
        layout = self.layout
        if full_on():
            box = layout.box().column()
            box.label(text="You have the full Build-Up FX", icon="CHECKMARK")
            box.label(text="All 16 effects are in its own tab")
            return
        own_props()
        layout.use_property_split = True
        layout.use_property_decorate = False
        obj = context.active_object
        helper = breaks.helper_of(obj)
        mod = obj.modifiers.get(MOD_NAME) if obj is not None and hasattr(obj, "modifiers") else None
        live = None if obj is None or _from_full(obj) else breaks.KEY if helper is not None else _effect_key(mod)
        key = st.effect

        box = layout.box().column()
        box.label(text="Free version, 3 of 16 effects", icon="INFO")
        box.operator("wm.url_open", text="Get all 16 effects", icon="URL").url = STORE_URL

        col = layout.column(align=True)
        col.use_property_split = False
        col.template_icon_view(st, "effect", show_labels=True, scale=6.0, scale_popup=5.0)
        col.prop(st, "effect", text="")
        col.label(text=_EFFECT_DESC.get(key, ""))

        same = live == key
        if not same and key == breaks.KEY:
            _draw_kept(layout, st.burst, KEPT_MAIN[1:])
            if self._fold(layout, st, "more"):
                _draw_kept(layout.box(), st.burst, KEPT_MORE)
        elif not same:
            n = len([o for o in context.selected_objects if o.type == "MESH"])
            col = layout.column(align=True)
            col.prop(st, "start")
            col.prop(st, "length")
            if n > 1:
                col.prop(st, "offset", text="Between Parts")
            col.prop(st, "reverse")
            if n > 1 and self._fold(layout, st, "more"):
                layout.box().column(align=True).prop(st, "order")
        row = layout.row()
        row.scale_y = 1.5
        row.operator(BUFXF_OT_apply.bl_idname, text="Apply Again" if same else "Apply", icon="CHECKMARK")
        if not BUFXF_OT_apply.poll(context):
            layout.label(text="Select the product first", icon="INFO")
        if live is not None:
            box = layout.box()
            row = box.row(align=True)
            label = next(lb for k, lb, _fn in nodes.EFFECTS if k == live)
            row.label(text=label if helper is not None else f"{label}: {obj.name}", icon="MODIFIER")
            if mod is not None:
                row.prop(mod, "show_viewport", text="", emboss=False)
            row.operator(BUFXF_OT_remove.bl_idname, text="", icon="TRASH", emboss=False)
            if helper is not None:
                _draw_kept(box, helper.bufx_break, KEPT_MAIN)
                if self._fold(box, st, "more"):
                    _draw_kept(box, helper.bufx_break, KEPT_MORE)
            elif mod is not None:
                if speed.BASE in obj:
                    box.prop(obj, "bufx_speed", slider=False)
                _draw_mod_inputs(box, mod, live, False)
                if self._fold(box, st, "more"):
                    _draw_mod_inputs(box, mod, live, True)
        layout.operator(BUFXF_OT_fit_range.bl_idname, icon="TIME")


classes = (breaks.BUFXF_Blast, BUFXF_Settings, BUFXF_OT_apply, BUFXF_OT_remove, BUFXF_OT_fit_range, BUFXF_PT_panel)


def register():
    ui_previews.register()
    for c in classes:
        bpy.utils.register_class(c)
    bpy.types.Scene.buildup_fx_free = PointerProperty(type=BUFXF_Settings)
    own_props()
    speed.register()
    pins.register()
    breaks.register()


def unregister():
    breaks.unregister()
    pins.unregister()
    speed.unregister()
    if not full_on():      # else they are those of the full version
        for n in ("bufx_break", "bufx_speed"):
            if hasattr(bpy.types.Object, n):
                delattr(bpy.types.Object, n)
    del bpy.types.Scene.buildup_fx_free
    for c in reversed(classes):
        bpy.utils.unregister_class(c)
    ui_previews.unregister()
