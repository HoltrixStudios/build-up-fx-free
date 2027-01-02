# Detonation. breaker.py makes the pieces and their real motion once, a small node tree plays them.
# The product itself is never changed: Remove takes one modifier away and it is as before.
import random
import time

import bmesh
import bpy
from bpy.app.handlers import persistent
from bpy.props import BoolProperty, EnumProperty, FloatProperty, IntProperty, PointerProperty
from mathutils import Quaternion, Vector, noise

from . import breaker
from . import nodes as nmod

MOD = "Build-Up FX"
MOD_FLOAT = "Build-Up FX Float"
TAG = "bufx_break_id"          # on every object of one burst, value = name of its motion helper
KEY = "DETONATION"
PLAY = {"hit_frame": "Hit Frame", "speed": "Speed", "slow": "Slow Motion", "hold": "Slow Length", "vanish": "Disappear", "reverse": "Reverse"}
KIND = "bufx_kind"             # which effect a motion helper belongs to
_busy = False


def kind_of(o):
    k = o.get(KIND) or o.get("bufx_break")      # the second name: files from before
    return k if isinstance(k, str) else None


def set_kind(o, key):
    o[KIND] = key
    if bpy.app.version >= (5, 0, 0):      # in Blender 4 that is the place of the settings
        o["bufx_break"] = key
_wait = {}


def _player(name, tip):
    e = nmod.Effect(name, tip, with_controller=False)
    e.param("Hit Frame", "NodeSocketInt", 12, "Frame of the hit")
    e.param("Speed", "NodeSocketFloat", 1.0, "Speed of the whole break", 0.05, 5.0)
    e.param("Slow Motion", "NodeSocketFloat", 0.0, "How much it slows down just after the hit", 0.0, 1.0)
    e.param("Slow Length", "NodeSocketFloat", 1.0, "Seconds of slow motion", 0.0, 20.0)
    e.param("Disappear", "NodeSocketFloat", 0.0, "Seconds after the hit when the pieces shrink away, 0: they stay", 0.0, 60.0)
    e.param("Pieces", "NodeSocketObject", None, hidden=True)
    e.param("Motion", "NodeSocketObject", None, hidden=True)
    e.param("Samples", "NodeSocketInt", 1, hidden=True)
    e.param("Rate", "NodeSocketFloat", 120.0, hidden=True)
    e.param("Body", "NodeSocketInt", -1, "This object flies as one piece", hidden=True)
    e.param("Fly", "NodeSocketVector", (0.0, 0.0, 0.0), hidden=True)
    e.param("Fly Height", "NodeSocketFloat", 0.0, hidden=True)
    e.param("Fly Turn", "NodeSocketVector", (0.0, 0.0, 0.0), hidden=True)
    e.param("Center", "NodeSocketVector", (0.0, 0.0, 0.0), hidden=True)
    e.param("Liquid Material", "NodeSocketMaterial", None, hidden=True)
    e.param("Liquid Grain", "NodeSocketFloat", 0.0, "Size of the finest detail of the liquid, 0: there is none", hidden=True)
    e.param("Liquid Floor", "NodeSocketFloat", 0.0, "Height the drops spread out on", hidden=True)
    e.begin()
    b = e.b
    st = b.node("GeometryNodeInputSceneTime")
    frame, secs = b.out(st, "Frame"), b.out(st, "Seconds")
    still = b.lt(b.math("ABSOLUTE", secs), 1e-9)
    fps = b.switch("FLOAT", still, b.div(frame, b.switch("FLOAT", still, secs, 1.0)), 24.0)
    # playing backwards the last frame is the hit: the pieces come together and arrive on End Frame
    shown = b.switch("FLOAT", e.g("Reverse"), b.sub(frame, e.g("Hit Frame")), b.sub(e.g("End Frame"), frame))
    t = b.mul(b.div(shown, fps), e.g("Speed"))
    # speed 1, eases down, stays slow, eases up again; written as its exact integral
    slow = b.mul(e.g("Slow Motion"), 0.95)
    RAMP, FREE = 0.16, 0.10

    def area(x):
        c = b.maxf(x, 0.0)
        return b.switch("FLOAT", b.lt(c, RAMP), b.sub(c, RAMP / 2), b.div(b.sq(c), 2 * RAMP))
    after = b.sub(t, FREE)
    tau = b.sub(t, b.mul(slow, b.sub(area(after), area(b.sub(after, b.add(e.g("Slow Length"), RAMP))))))
    pace = b.sub(1.0, b.mul(slow, b.sub(b.clamp01(b.div(after, RAMP)), b.clamp01(b.div(b.sub(after, b.add(e.g("Slow Length"), RAMP)), RAMP)))))
    hit = b.compare("GREATER_THAN", t, 1e-5)

    mot = b.node("GeometryNodeObjectInfo", transform_space="ORIGINAL")
    b.put(mot, "Object", e.g("Motion"))
    motion = b.out(mot, "Geometry")
    at = b.minf(b.mul(b.maxf(tau, 0.0), e.g("Rate")), b.sub(e.g("Samples"), 1.0))
    s0 = b.math("FLOOR", at)
    s1 = b.minf(b.add(s0, 1.0), b.sub(e.g("Samples"), 1.0))
    mix = b.sub(at, s0)

    going = b.compare("GREATER_THAN", e.g("Disappear"), 1e-4)
    left = b.switch("FLOAT", going, 1.0, b.one_minus(b.smoothstep(b.clamp01(b.div(b.sub(t, e.g("Disappear")), 0.6)))))

    def attr(kind, name):
        n = b.node("GeometryNodeInputNamedAttribute", data_type=kind)
        b.put(n, "Name", name)
        return b.out(n, "Attribute")

    def moved(pos, body, m, minv, shift=None):
        def pick(kind, value, s):
            n = b.node("GeometryNodeSampleIndex", data_type=kind, domain="POINT")
            b.put(n, "Geometry", motion)
            b.put(n, "Value", value)
            b.put(n, "Index", b.add(b.mul(body, e.g("Samples")), s))
            return b.out(n, "Value")
        place, turn = b.position(), attr("QUATERNION", "bufx_turn")
        p0, p1 = pick("FLOAT_VECTOR", place, s0), pick("FLOAT_VECTOR", place, s1)
        rest = pick("FLOAT_VECTOR", attr("FLOAT_VECTOR", "bufx_rest"), 0)
        mr = b.node("ShaderNodeMix", data_type="ROTATION")
        b.put(mr, "Factor", mix)
        b.put(mr, "A", pick("QUATERNION", turn, s0))
        b.put(mr, "B", pick("QUATERNION", turn, s1))
        w = b.xpoint(pos, m)
        if shift is not None:
            w = b.vadd(w, shift)
        w = b.vscale(b.vsub(w, rest), left)
        w = b.rotate_vec(w, b.out(mr, "Result"))
        mid = b.vadd(p0, b.vscale(b.vsub(p1, p0), mix))
        # a drop that lands spreads: flat and wide, and what would be under the floor lies on it
        reach = pick("FLOAT", attr("FLOAT", "bufx_reach"), 0)
        size = b.maxf(reach, 1e-9)
        x, y, z = b.sep(w)
        mx, my, mz = b.sep(mid)
        high = b.sub(mz, e.g("Liquid Floor"))
        flat = b.smoothstep(b.clamp01(b.one_minus(b.div(high, size))))
        thin = b.maxf(b.one_minus(b.mul(flat, 0.72)), b.minf(b.div(b.mul(e.g("Liquid Grain"), 1.5), size), 1.0))
        wide = b.div(1.0, b.math("SQRT", thin))
        low = b.add(e.g("Liquid Floor"), b.mul(e.g("Liquid Grain"), 0.7))
        up = b.add(b.add(mz, b.mul(z, thin)), b.mul(b.mul(size, 0.15), flat))
        drop = b.combine(b.add(mx, b.mul(x, wide)), b.add(my, b.mul(y, wide)), b.maxf(up, low))
        w = b.switch("VECTOR", b.compare("GREATER_THAN", reach, 1e-9), b.vadd(w, mid), drop)
        return b.xpoint(w, minv)

    pi = b.node("GeometryNodeObjectInfo", transform_space="ORIGINAL")
    b.put(pi, "Object", e.g("Pieces"))
    m = b.out(pi, "Transform")
    inv = b.node("FunctionNodeInvertMatrix")
    b.put(inv, "Matrix", m)
    minv = b.out(inv, "Matrix")
    pieces = b.out(pi, "Geometry")
    # at the hit the liquid still has the shape of the drink, its drops round off in the first moments
    calm = b.one_minus(b.smoothstep(b.clamp01(b.div(tau, 0.22))))
    at_rest = b.vadd(b.position(), b.vscale(attr("FLOAT_VECTOR", breaker.FULL_ATTR), calm))
    broken = b.set_position(pieces, position=moved(at_rest, attr("INT", breaker.PIECE_ATTR), m, minv))
    broken = b.switch("GEOMETRY", b.compare("GREATER_THAN", e.g("Liquid Grain"), 1e-9), broken, _liquid(e, broken, attr, motion, s0, pace, m, minv, calm, b.one_minus(b.smoothstep(b.clamp01(b.div(tau, 0.75))))))

    # a thrown object: flies from its own place to the hit, then goes on as one body (or in pieces)
    f = b.clamp01(b.div(b.sub(frame, e.g("Start Frame")), b.maxf(b.sub(e.g("Hit Frame"), e.g("Start Frame")), 1.0)))
    f = b.switch("FLOAT", e.g("Reverse"), f, 1.0)
    ax = b.node("FunctionNodeAxisAngleToRotation")
    b.put(ax, "Axis", b.normalize(e.g("Fly Turn")))
    b.put(ax, "Angle", b.mul(f, b.length(e.g("Fly Turn"))))
    w = b.vsub(b.xpoint(b.position(), m), e.g("Center"))
    w = b.vadd(b.vadd(b.rotate_vec(w, b.out(ax, "Rotation")), e.g("Center")), b.vscale(e.g("Fly"), f))
    w = b.vadd(w, b.combine(0.0, 0.0, b.mul(e.g("Fly Height"), b.mul(4.0, b.mul(f, b.one_minus(f))))))
    flies = b.compare("GREATER_THAN", b.length(e.g("Fly")), 1e-9)
    before = b.switch("GEOMETRY", flies, e.geo, b.set_position(e.geo, position=b.xpoint(w, minv)))
    whole = b.compare("GREATER_EQUAL", e.g("Body"), -0.5)
    one = b.set_position(e.geo, position=moved(b.position(), e.g("Body"), m, minv, e.g("Fly")))
    after_hit = b.switch("GEOMETRY", whole, broken, one)
    # no helper (deleted by hand, or appended without it): show the product instead of nothing
    size = b.node("GeometryNodeAttributeDomainSize", component="MESH")
    b.put(size, "Geometry", motion)
    after_hit = b.switch("GEOMETRY", b.lt(left, 1e-4), after_hit, None)
    ok = b.bool_and(hit, b.compare("GREATER_THAN", b.out(size, "Point Count"), 0.5))
    return e.finish_raw(b.switch("GEOMETRY", ok, before, after_hit))


def _liquid(e, broken, attr, motion, s0, pace, m, minv, calm, early):
    """The drops flow into one body where they are close: it stretches, tears and lies in puddles."""
    b = e.b
    grain = e.g("Liquid Grain")
    drops, dry = b.separate(broken, b.compare("GREATER_THAN", attr("FLOAT", breaker.INNER_ATTR), 1.5))

    def step(kind, grid, **kw):
        n = b.node(kind)
        b.put(n, 0, grid)
        for k, v in kw.items():
            b.put(n, k, v)
        return n.outputs[0]
    world = b.set_position(drops, position=b.xpoint(b.position(), m))
    n = b.node("GeometryNodeMeshToSDFGrid")
    b.put(n, "Mesh", world)
    b.put(n, "Voxel Size", grain)
    b.put(n, "Band Width", 9)
    # wider, rounded, back again: what was close stays joined, in sheets just after the hit, by necks later
    web = b.mul(early, 4.0)
    wider, back = b.mul(grain, b.add(2.6, web)), b.mul(grain, b.sub(b.sub(-2.0, b.mul(calm, 1.0)), web))
    out = b.node("GeometryNodeGridToMesh")
    if nmod.has("GeometryNodeSDFGridOffset"):
        grid = step("GeometryNodeSDFGridOffset", n.outputs[0], Distance=wider)
        grid = step("GeometryNodeSDFGridMean", grid, Width=1, Iterations=3)
        grid = step("GeometryNodeSDFGridOffset", grid, Distance=back)
        b.put(out, 0, grid)
        b.put(out, "Threshold", 0.0)
    else:
        # Blender 4: the surface at that distance, rounded as a mesh, and the same way back
        far = b.node("GeometryNodeGridToMesh")
        b.put(far, 0, n.outputs[0])
        b.put(far, "Threshold", wider)
        even = b.node("GeometryNodeBlurAttribute", data_type="FLOAT_VECTOR")
        b.put(even, "Value", b.position())
        b.put(even, "Iterations", 3)
        again = b.node("GeometryNodeMeshToSDFGrid")
        b.put(again, "Mesh", b.set_position(far.outputs[0], position=b.out(even, "Value")))
        b.put(again, "Voxel Size", grain)
        b.put(again, "Band Width", 9)
        b.put(out, 0, again.outputs[0])
        b.put(out, "Threshold", back)
    smooth = b.node("GeometryNodeSetShadeSmooth", domain="FACE")
    b.put(smooth, 0, out.outputs[0])
    b.put(smooth, "Shade Smooth", True)
    # speed of the drop next to each point: motion blur needs it, the mesh is a new one on every frame
    at = b.node("GeometryNodeSampleNearestSurface", data_type="INT")
    b.put(at, "Mesh", world)
    b.put(at, "Value", attr("INT", breaker.PIECE_ATTR))
    b.put(at, "Sample Position", b.position())

    def place(s):
        k = b.node("GeometryNodeSampleIndex", data_type="FLOAT_VECTOR", domain="POINT")
        b.put(k, "Geometry", motion)
        b.put(k, "Value", b.position())
        b.put(k, "Index", b.add(b.mul(b.out(at, "Value"), e.g("Samples")), s))
        return b.out(k, "Value")
    speed = b.vsub(place(b.minf(b.add(s0, 1.0), b.sub(e.g("Samples"), 1.0))), place(s0))
    speed = b.vscale(speed, b.mul(b.mul(e.g("Rate"), pace), b.mul(e.g("Speed"), b.switch("FLOAT", e.g("Reverse"), 1.0, -1.0))))
    # a pattern in the drink (foam, pulp) stays with the drop it was on
    def from_drop(name):
        k = b.node("GeometryNodeSampleNearestSurface", data_type="FLOAT_VECTOR")
        b.put(k, "Mesh", world)
        b.put(k, "Value", attr("FLOAT_VECTOR", name))
        b.put(k, "Sample Position", b.position())
        return b.out(k, "Value")
    body, speed = b.capture(smooth.outputs[0], "VECTOR", b.xdir(speed, minv), "speed")
    body, gen = b.capture(body, "VECTOR", from_drop("bufx_gen"), "gen")
    body, own = b.capture(body, "VECTOR", from_drop("bufx_obj"), "own")
    body = b.set_material(b.set_position(body, position=b.xpoint(b.position(), minv)), e.g("Liquid Material"))
    put = b.node("GeometryNodeStoreNamedAttribute", data_type="FLOAT_VECTOR", domain="POINT")
    b.put(put, "Geometry", body)
    b.put(put, "Name", "velocity")
    b.put(put, "Value", speed)
    for name, value in (("bufx_gen", gen), ("bufx_obj", own)):
        more = b.node("GeometryNodeStoreNamedAttribute", data_type="FLOAT_VECTOR", domain="POINT")
        b.put(more, "Geometry", put.outputs[0])
        b.put(more, "Name", name)
        b.put(more, "Value", value)
        put = more
    return b.join(dry, put.outputs[0])


def build_blast():
    return _player("Detonation", "The product bursts from the inside")


def _changed(self, context):
    """Play settings are passed on at once, everything else makes the break again a moment later."""
    if _busy or not isinstance(self.id_data, bpy.types.Object):
        return
    push(self.id_data)


def _remake(self, context):
    if _busy or not isinstance(self.id_data, bpy.types.Object):
        return
    wait_for(self.id_data)


def wait_for(helper):
    if bpy.app.background:
        return
    if not bpy.app.timers.is_registered(_tick):
        _wait.clear()      # opening a file ends the timer: what waited then is not in this one
        bpy.app.timers.register(_tick, first_interval=0.15)
    _wait[helper.name] = 3
    helper[HALF] = True


HALF = "bufx_wait"      # on the helper: a setting has moved, its pieces are not made anew yet
_step = {"back": True, "busy": False, "at": 0.0}


def _window():
    return bpy.context.window or next(iter(bpy.context.window_manager.windows), None)


def note():
    """An undo step for what a timer has made. Without it Blender steps back to meshes that are gone."""
    w = _window()
    if w is not None and not bpy.app.background:
        with bpy.context.temp_override(window=w):
            bpy.ops.ed.undo_push(message="Build-Up FX")


def _halves():
    return [o for o in bpy.data.objects if o.get(HALF)]


def _go_on():
    """Undo and redo never stop between a setting and its pieces: one step more the same way."""
    _step["busy"] = True
    try:
        w, n = _window(), 0
        while w is not None and _halves() and n < 50:
            n += 1
            with bpy.context.temp_override(window=w):
                try:
                    if (bpy.ops.ed.undo if _step["back"] else bpy.ops.ed.redo)() != {"FINISHED"}:
                        break
                except RuntimeError:      # there is no step that way
                    break
            w = _window()
    finally:
        _step["busy"], _step["at"] = False, time.time()
    _wait.clear()
    for h in _halves():
        wait_for(h)
    return None


def _stepped(back):
    _step["at"] = time.time()
    if _step["busy"] or bpy.app.background:
        return
    _wait.clear()      # nothing may still be waiting to change what this step brought back
    if _halves() and not bpy.app.timers.is_registered(_go_on):
        _step["back"] = back
        bpy.app.timers.register(_go_on, first_interval=0.0)


@persistent
def _undone(*_):
    _stepped(True)


@persistent
def _redone(*_):
    _stepped(False)


@persistent
def _opened(*_):
    """Saved before the pieces were made anew: now they are."""
    for h in _halves():
        wait_for(h)


def _tick():
    if bpy.context.mode != "OBJECT":
        return 0.3
    made = False
    # never in the middle of a drag: the user is still holding something
    if any(op.bl_idname.startswith("TRANSFORM_OT") for w in bpy.context.window_manager.windows for op in w.modal_operators):
        return 0.15
    for name in list(_wait):
        _wait[name] -= 1
        if _wait[name] <= 0:
            del _wait[name]
            h = bpy.data.objects.get(name)
            if h is not None and kind_of(h):
                made = True
                h.pop(HALF, None)
                try:
                    rebuild(bpy.context, h)
                except Exception as ex:      # a timer has nobody to report to
                    print("Build-Up FX:", ex)
    if made:
        note()
    return 0.15 if _wait else None


class BUFXF_Blast(bpy.types.PropertyGroup):
    """The settings of a burst: in the scene before Apply, on the helper of the product after it."""
    count: IntProperty(name="Pieces", default=70, min=4, max=400, update=_remake,
                       description="How many big pieces it breaks into")
    force: FloatProperty(name="Force", default=1.0, min=0.0, max=6.0, update=_remake,
                         description="How hard it is hit")
    kind: EnumProperty(name="Breaks Like", update=_remake, default="AUTO", items=[
        ("AUTO", "Auto", "Glass or solid, read from the material"),
        ("GLASS", "Glass", "Thin sharp shards"),
        ("SOLID", "Solid", "Rough chunks")])
    crumbs: FloatProperty(name="Small Bits", default=0.5, min=0.0, max=1.0, subtype="FACTOR", update=_remake,
                          description="How many small bits come off the breaks")
    mess: FloatProperty(name="Messiness", default=0.5, min=0.0, max=1.0, subtype="FACTOR", update=_remake,
                        description="How much the pieces differ in speed and turning")
    gravity: FloatProperty(name="Gravity", default=1.0, min=0.0, max=3.0, update=_remake,
                           description="1 is normal, 0 floats")
    floor: BoolProperty(name="Floor", default=True, update=_remake, description="Pieces land on a floor under the product")
    floor_z: FloatProperty(name="Floor Offset", default=0.0, unit="LENGTH", update=_remake,
                           description="Moves the floor up or down from the lowest point of the product")
    inside: PointerProperty(name="Inside", type=bpy.types.Material, update=_remake,
                            description="Material of the broken faces. Empty: made from the product's own material")
    seed: IntProperty(name="Variation", default=0, min=0, update=_remake, description="Another way to break")
    hit_frame: IntProperty(name="Hit Frame", default=12, update=_changed, description="Frame of the hit")
    speed: FloatProperty(name="Speed", default=1.0, min=0.05, max=5.0, update=_changed,
                         description="Makes the whole break faster or slower")
    slow: FloatProperty(name="Slow Motion", default=0.9, min=0.0, max=1.0, subtype="FACTOR", update=_changed,
                        description="How much it slows down just after the burst")
    hold: FloatProperty(name="Slow Length", default=1.2, min=0.0, max=20.0, update=_changed,
                        description="Seconds of slow motion")
    reverse: BoolProperty(name="Reverse", default=False, update=_changed, description="The pieces fly together into the product")
    vanish: FloatProperty(name="Disappear", default=0.0, min=0.0, max=60.0, update=_changed,
                          description="Seconds after the hit when the pieces shrink away. 0: they stay")


def copy_settings(src, dst):
    global _busy
    _busy = True
    try:
        for p in type(dst).__annotations__:
            setattr(dst, p, getattr(src, p))
    finally:
        _busy = False


def helper_of(obj):
    """Motion helper of the burst this object is part of."""
    if obj is None:
        return None
    h = bpy.data.objects.get(obj.get(TAG, ""))
    return h if h is not None and kind_of(h) else None


def members(helper):
    return [o for o in bpy.data.objects if o.get(TAG) == helper.name and not o.get("bufx_generated")]


def generated(helper):
    return [o for o in bpy.data.objects if o.get(TAG) == helper.name and o.get("bufx_generated")]


def _drop(o):
    d = o.data
    bpy.data.objects.remove(o, do_unlink=True)
    if d is not None and d.users == 0:
        bpy.data.meshes.remove(d)


def _parts(helper):
    return next((o for o in generated(helper) if o.get("bufx_generated") == "parts"), None)


def set_product(helper, objs):
    """Write down what the product is made of. Names can change, so a hidden empty points at every part too: a muted
    constraint stays with its object under any name, a duplicate does not get it, and a deleted object is let go."""
    helper["bufx_product"] = "\n".join(o.name for o in objs)
    at = _parts(helper)
    if at is None:
        at = bpy.data.objects.new("BUFX Parts", None)
        at["bufx_generated"] = "parts"
        at[TAG] = helper.name
        _hide(at, bpy.context)
    at.constraints.clear()
    for o in objs:
        c = at.constraints.new("COPY_LOCATION")
        c.mute = True
        c.target = o


def product_of(helper):
    """The objects of the product, in the order of Apply. Where one has a new name by now, the notes take it over."""
    from . import get_input
    names = helper.get("bufx_product", "").split("\n")
    at, ours = _parts(helper), members(helper)
    objs = [c.target for c in at.constraints] if at is not None else [bpy.data.objects.get(n) for n in names]
    objs = [o if o in ours else None for o in objs]
    pieces = {q.get("bufx_for"): q for q in generated(helper) if q.get("bufx_generated") == "pieces"}
    for i, (n, o) in enumerate(zip(names, objs)):
        if o is None and n in pieces:      # deleted, or renamed in a file from before: the one that shows these pieces
            objs[i] = next((x for x in ours if x not in objs and get_input(x.modifiers.get(MOD), "Pieces") == pieces[n]), None)
    now = [o.name if o is not None else "" for o in objs]
    if now != names:
        for n, new in zip(names, now):
            if n in pieces:
                pieces[n]["bufx_for"] = new
        helper["bufx_product"] = "\n".join(now)
    return [o for o in objs if o is not None]


def pieces_for(helper, obj):
    return next(q for q in generated(helper) if q.get("bufx_generated") == "pieces" and q.get("bufx_for") == obj.name)


def _clean():
    """Materials made for pieces that are gone."""
    for coll in (bpy.data.materials, bpy.data.node_groups):
        ours = [m for m in coll if m.get("bufx_generated") == "inside"]
        # the count alone is not enough: a modifier that is gone can still be counted as a user
        users = bpy.data.user_map(subset=ours) if any(m.users for m in ours) else {}
        for m in ours:
            if m.users == 0 or not users.get(m, set()) - {m}:      # a material can hold a link to itself
                coll.remove(m)


def drop_pieces(helper):
    for o in generated(helper):
        if o.get("bufx_generated") == "pieces":
            _drop(o)


def put_pieces(context, helper, o, me):
    """World space mesh -> hidden helper that sits where the product is, so it moves along with it."""
    mw = o.matrix_world.copy()
    me.transform(mw.inverted_safe())
    full = me.attributes.get(breaker.FULL_ATTR)
    if full is not None:      # a direction: transform() only moves the points
        turn = mw.inverted_safe().to_3x3()
        for d in full.data:
            d.vector = turn @ Vector(d.vector)
    if mw.determinant() < 0:
        me.flip_normals()
    breaker.pin_materials(me, o)
    return _piece_helper(context, helper, o, me, mw)


def push(helper):
    from . import set_input
    st = helper.bufx_break
    fps = bpy.context.scene.render.fps / bpy.context.scene.render.fps_base
    for o in members(helper):
        mod = o.modifiers.get(MOD)
        if mod is None:
            continue
        for p, sock in PLAY.items():
            set_input(mod, sock, getattr(st, p))
        set_input(mod, "Start Frame", int(helper.get("bufx_start", 1)))
        # the frame everything lies still: where a reversed break is whole again
        tau = helper.get("bufx_settle", 2.0)
        if st.vanish > 0.0:
            set_input(mod, "End Frame", st.hit_frame + int(round((st.vanish + 0.6) / st.speed * fps)))
            continue
        lost = 0.95 * st.slow * (st.hold + 0.16)
        set_input(mod, "End Frame", st.hit_frame + int(round((tau + lost) / st.speed * fps)))


def release(obj):
    """Take obj out of its break. The helpers go with the last object."""
    h = bpy.data.objects.get(obj.get(TAG, "")) if obj.get(TAG) else None
    product = product_of(h) if h is not None else []
    if TAG in obj:
        del obj[TAG]
    if h is None:
        return
    for o in generated(h):
        if o.get("bufx_for") == obj.name:
            _drop(o)
    left = members(h)
    if any(o in product for o in left):
        return
    # nothing of the product is left: a thrown object has nothing to hit any more
    for o in left:
        del o[TAG]
        m = o.modifiers.get(MOD)
        if m is not None:
            o.modifiers.remove(m)
    for o in generated(h):
        _drop(o)
    _clean()


def _hide(o, context):
    from . import _internal_collection
    _internal_collection().objects.link(o)
    o.hide_render = True
    o.hide_select = True


def _crumbs(pieces, drops, kinds, burst, st, lo, hi, floor, rng, n_bodies, samples):
    """Small bits that come off the broken faces. They start on a break, so they are not there before."""
    diag = (hi - lo).length
    n = int(round(500 * st.crumbs))
    faces, acc, tot = [], [], 0.0
    for p in pieces:
        lay = p.bm.faces.layers.float.get(breaker.INNER_ATTR)
        if lay is None:
            continue
        for f in p.bm.faces:
            if f[lay] > 0.5:
                a = f.calc_area()
                c = f.calc_center_median()
                tot += a
                acc.append(tot)
                faces.append((p, f, c))
    import bisect
    import numpy as np
    out, rest, moves = [], [], []
    dt = 1.0 / breaker.SIM_RATE
    g = 9.81 * st.gravity / breaker.SIM_SIZE

    def fly(c, low, drop, bm=None, thin=None, light=1.0):
        """Path of one small bit or drop: thrown, falls, bounces a little (a drop stays where it lands)."""
        jit = Vector((rng.gauss(0, 1), rng.gauss(0, 1), rng.gauss(0, 1) + 0.3))
        even = rng.uniform(0.5, 1.6)
        if drop:
            # neighbours in a liquid go nearly the same way, so it tears into strings and sheets, not into balls
            q = c / (diag * 0.16) + Vector((st.seed * 7.3 + 11.7, 3.1, 5.9))
            fine = breaker.even_noise(q * 3.1 + Vector((4.7, 8.1, 2.9)))
            jit = (breaker.even_noise(q) * 2.6 + fine * 1.5 + jit * 0.22) * light + Vector((0, 0, 0.25))
            even = 1.0 + 0.7 * noise.noise(q * 0.8 + Vector((9.2, 4.4, 1.3))) + rng.uniform(-0.12, 0.12)
        d = (c - burst).length / diag
        away = (c - burst).normalized() if d > 1e-9 else Vector((0, 0, 1))
        v = (away * (1.25 if drop else 1.7) + jit * (0.85 if drop else 0.5)) * st.force * even * 1.15
        v *= diag
        ax = jit.normalized() if jit.length > 1e-6 else Vector((0, 0, 1))
        spin = rng.uniform(4, 22) * (0.15 if drop else 1.0)
        pos, ang, down, hits = c.copy(), 0.0, False, 0
        ps, qs = [], []
        for s in range(samples):
            ps.append(pos.copy())
            qs.append(Quaternion(ax, ang))
            if down:
                continue
            v.z -= g * diag * dt
            v *= 1.0 - 0.35 * dt
            pos = pos + v * dt
            ang += spin * dt
            if floor is None or v.z >= 0.0:
                continue
            if drop:
                # its middle comes to lie on the floor, on the way there it spreads into a puddle (see _player)
                if pos.z < floor:
                    pos.z, down = floor, True
            elif pos.z < floor + low:
                pos.z = floor + low
                hits = hits or s + 1
                v = Vector((v.x * 0.62, v.y * 0.62, -v.z * 0.24))
                spin *= 0.55
                if abs(v.z) < 0.12 * diag:
                    v.z = 0.0
                    v.x, v.y, spin = v.x * 0.8, v.y * 0.8, spin * 0.8
        if hits and bm is not None:
            # a chip ends up lying on its flat side, not standing on its edge
            n = qs[-1] @ thin
            lay = n.rotation_difference(Vector((0, 0, 1 if n.z >= 0 else -1)))
            for s in range(hits, samples):
                u = min((s - hits) / (0.3 * breaker.SIM_RATE), 1.0)
                qs[s] = Quaternion().slerp(lay, u * u * (3 - 2 * u)) @ qs[s]
            breaker._lift(np.array([(v.co - c)[:] for v in bm.verts]), ps, qs, floor)
        moves.append((ps, qs))

    usual = sorted(p.volume for p in drops)[len(drops) // 2] if drops else 1.0
    for p in drops:
        p.body = n_bodies + len(out)
        out.append(p)
        rest.append(p.center.copy())
        fly(p.center, max((v.co - p.center).length for v in p.bm.verts), True,
            light=min(max((usual / max(p.volume, 1e-12)) ** (1 / 5), 0.6), 1.9))      # small drops are thrown further than lumps
    for _ in range(n if faces else 0):
        p, f, c = faces[min(bisect.bisect_left(acc, rng.random() * tot), len(faces) - 1)]
        glass = kinds[p.obj] in ("GLASS", "LIQUID")
        vs = [v.co for v in f.verts]
        w = [rng.random() for _ in vs]
        c = sum((v * k for v, k in zip(vs, w)), Vector()) / sum(w)
        r = diag * (0.0024 if glass else 0.0032) * (0.5 + 4.0 * rng.random() ** 3)
        bm = bmesh.new()
        flat = 0.28 if glass else 0.7
        for _k in range(7):
            q = Vector((rng.gauss(0, 1), rng.gauss(0, 1), rng.gauss(0, 1))).normalized()
            bm.verts.new((q.x * r * rng.uniform(0.7, 1.5), q.y * r, q.z * r * flat))
        res = bmesh.ops.convex_hull(bm, input=bm.verts[:])
        bmesh.ops.delete(bm, geom=list({v for v in res["geom_interior"] + res["geom_unused"] if isinstance(v, bmesh.types.BMVert)}), context="VERTS")
        turn0 = Quaternion((rng.gauss(0, 1), rng.gauss(0, 1), rng.gauss(0, 1), rng.gauss(0, 1))).normalized()
        for v in bm.verts:
            v.co = turn0 @ v.co + c
        bm.normal_update()
        lay = bm.faces.layers.float.new(breaker.INNER_ATTR)
        for q in bm.faces:
            q[lay] = 1.0
        x = breaker.Piece()
        x.obj, x.cell, x.bm, x.body = p.obj, -1, bm, n_bodies + len(out)
        # the material of the break it came from
        k = min(f.material_index, len(p.mats) - 1)
        x.mats = [p.mats[k]] if k >= 0 else []
        x.lo, x.hi, x.center, x.volume = c, c, c, r ** 3
        out.append(x)
        rest.append(c.copy())
        fly(c, r * flat, False, bm, turn0 @ Vector((0, 0, 1)))
    return out, rest, moves


def _piece_helper(context, helper, o, me, mw):
    ph = bpy.data.objects.new(f"BUFX Pieces ({o.name})", me)
    ph["bufx_generated"] = "pieces"
    ph["bufx_for"] = o.name
    ph[TAG] = helper.name
    _hide(ph, context)
    ph.matrix_world = mw
    return ph


def apply(context, objs, st, start):
    """Burst the objects as one product. st: the settings of the scene. Returns a line for the user."""
    from . import _drop_internal_collection, restore_readers
    restore_readers(objs)
    for o in objs:
        m = o.modifiers.get(MOD)
        if m is not None:
            o.modifiers.remove(m)
        release(o)
    scene = context.scene
    now = (scene.frame_current, scene.frame_subframe)
    if now[0] != st.hit_frame:
        scene.frame_set(st.hit_frame)
    trees = {t.name for t in bpy.data.node_groups}
    try:
        # the settings live on the helper that holds the motion
        helper = bpy.data.objects.new("BUFX Break", bpy.data.meshes.new("BUFX Break"))
        helper["bufx_generated"] = "motion"
        set_kind(helper, KEY)
        helper["bufx_start"] = start
        helper[TAG] = helper.name
        _hide(helper, context)
        copy_settings(st, helper.bufx_break)
        set_product(helper, objs)
        for o in objs:
            o[TAG] = helper.name
        helper["bufx_place"] = [c for r in objs[0].matrix_world for c in r]
        return make(context, helper)
    except Exception:
        # nothing half made stays behind: the product is as it was
        for o in objs:
            m = o.modifiers.get(MOD)
            if m is not None:
                o.modifiers.remove(m)
            release(o)
        _drop_internal_collection()
        for t in [t for t in bpy.data.node_groups if t.name not in trees and t.users == 0]:
            bpy.data.node_groups.remove(t)
        raise
    finally:
        if now[0] != st.hit_frame:
            scene.frame_set(now[0], subframe=now[1])


def rebuild(context, helper):
    """The same burst again with changed settings."""
    scene = context.scene
    now = (scene.frame_current, scene.frame_subframe)
    f = helper.bufx_break.hit_frame
    product = product_of(helper)
    set_product(helper, product)
    for o in members(helper):
        if o not in product:
            m = o.modifiers.get(MOD)
            if m is not None:
                o.modifiers.remove(m)
            del o[TAG]
    if now[0] != f:
        scene.frame_set(f)
    try:
        return make(context, helper)
    finally:
        if now[0] != f:
            scene.frame_set(now[0], subframe=now[1])


def make(context, helper):
    try:
        return _make(context, helper)
    finally:
        _clean()


def _make(context, helper):
    """Cut, let it fly, store. Works at the hit frame, on the product as it is there."""
    from . import apply_effect, set_input
    st = helper.bufx_break
    objs = product_of(helper)
    context.view_layer.update()
    rng = random.Random(st.seed * 977 + 5)
    pieces, n_bodies, sources, lo, hi, kinds, drops = breaker.crack(context, objs, (MOD, MOD_FLOAT), st.count, st.kind, None, st.seed, st.inside)
    diag = (hi - lo).length
    floor = lo.z + st.floor_z if st.floor else None
    blow = breaker.Blow(point=(lo + hi) * 0.5, direction=Vector((0, 0, 1)), force=st.force, gravity=st.gravity,
                        burst=True, floor=floor, mess=st.mess, seed=st.seed, seconds=4.0)
    samples, rest, places, turns = breaker.simulate(pieces, n_bodies, lo, hi, blow)
    wets = {p.obj: p.mats[next(iter(p.bm.faces)).material_index] for p in drops if len(p.bm.faces)}
    bits, brest, moves = _crumbs(pieces, drops, kinds, blow.point, st, lo, hi, floor, rng, n_bodies, samples)
    rest += brest
    places += [m[0] for m in moves]
    turns += [m[1] for m in moves]
    helper["bufx_settle"] = max(samples - 1, 30) / breaker.SIM_RATE
    old = helper.data
    reach = [0.0] * len(rest)
    if floor is not None:
        for p in drops:
            reach[p.body] = max(((v.co - p.center).length for v in p.bm.verts), default=0.0)
    helper.data = breaker.motion_mesh("BUFX Break", samples, rest, places, turns, reach)
    bpy.data.meshes.remove(old)
    drop_pieces(helper)
    for i, o in enumerate(objs):
        mine = [p for p in pieces if p.obj == i] + [p for p in bits if p.obj == i]
        me = breaker.join_pieces(mine, sources[i], "BUFX Pieces")
        put_pieces(context, helper, o, me)
        # the drink's material as the pieces have it: a pattern in it is pinned to them
        lay = me.attributes.get(breaker.INNER_ATTR)
        if i in wets and lay is not None:
            k = next((k for k, d in enumerate(lay.data) if d.value > 1.5), None)
            if k is not None and me.polygons[k].material_index < len(me.materials):
                wets[i] = me.materials[me.polygons[k].material_index] or wets[i]
    n = len({p.body for p in pieces})
    for p in pieces + bits:
        p.bm.free()
    for m in sources:
        bpy.data.meshes.remove(m)
    for i, o in enumerate(objs):
        mod = apply_effect(o, KEY, int(helper.get("bufx_start", 1)), st.hit_frame + 48)
        set_input(mod, "Pieces", pieces_for(helper, o))
        set_input(mod, "Motion", helper)
        set_input(mod, "Samples", samples)
        set_input(mod, "Rate", float(breaker.SIM_RATE))
        set_input(mod, "Body", -1)
        wet = wets.get(i)
        set_input(mod, "Liquid Material", wet)
        set_input(mod, "Liquid Grain", diag * 0.006 if wet is not None else 0.0)
        set_input(mod, "Liquid Floor", floor if floor is not None else 0.0)
    push(helper)
    return f"{n} pieces"


def register():
    bpy.app.handlers.undo_post.append(_undone)
    bpy.app.handlers.redo_post.append(_redone)
    bpy.app.handlers.load_post.append(_opened)


def unregister():
    for at, f in ((bpy.app.handlers.undo_post, _undone), (bpy.app.handlers.redo_post, _redone), (bpy.app.handlers.load_post, _opened)):
        if f in at:
            at.remove(f)
    if bpy.app.timers.is_registered(_go_on):
        bpy.app.timers.unregister(_go_on)
    _wait.clear()
    if bpy.app.timers.is_registered(_tick):
        bpy.app.timers.unregister(_tick)
