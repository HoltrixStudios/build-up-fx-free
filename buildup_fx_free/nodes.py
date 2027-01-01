# Build-Up FX Free: the node groups of the effects.

import bpy

PREFIX = "BUFX "
BUMP_RHO = 0.45      # every bounce reaches this share of the height of the one before
BUMP_TIME = BUMP_RHO ** 0.5   # and lasts this share of its time, as gravity has it (equal times looked like floating)
# inputs the Apply operator fills in for a multi object selection; hidden from the panel
PLAN_SOCKETS = ("Plan", "Plan Offset", "Plan Pivot", "Plan Share", "Plan Lead", "Plan Next", "Plan Order", "Plan Part Time", "Plan Spin From", "Parts Apart", "Use Range", "Range Low", "Range High", "Range Size", "Range Min", "Range Max", "Range Home")
PINS = 6       # materials per object that can keep their textures in place
PIN_SOCKETS = ("Keep Textures", "Texture Middle", "Texture Size") + tuple(f"Texture {w} {k + 1}" for k in range(PINS) for w in ("Slot", "Material"))



def has(kind):
    """Does this Blender have this node? 4.2 lacks a few that came with later versions."""
    return hasattr(bpy.types, kind)


OLD_NAMES = {"Factor": "Fac", "Mesh": "Geometry"}     # names of sockets in Blender 4


class Builder:
    def __init__(self, tree):
        self.tree = tree
        self.col = 0

    def node(self, bl_type, **props):
        n = self.tree.nodes.new(bl_type)
        for k, v in props.items():
            setattr(n, k, v)
        n.location = (self.col * 180, -len(self.tree.nodes) * 12)
        self.col += 1
        return n

    @staticmethod
    def _live(sockets, key):
        if isinstance(key, int):
            return sockets[key]
        for name in (key, OLD_NAMES.get(key)):
            for s in sockets:
                if s.name == name and s.enabled:
                    return s
        raise KeyError(key)

    def inp(self, node, key):
        return self._live(node.inputs, key)

    def out(self, node, key=0):
        return self._live(node.outputs, key)

    def put(self, node, key, value):
        s = self.inp(node, key)
        if isinstance(value, bpy.types.NodeSocket):
            self.tree.links.new(value, s)
        elif value is not None:
            s.default_value = value

    def math(self, op, a, b=None, c=None, clamp=False):
        n = self.node("ShaderNodeMath", operation=op, use_clamp=clamp)
        for i, v in enumerate((a, b, c)):
            if v is not None:
                self.put(n, i, v)
        return n.outputs[0]

    def add(self, a, b):
        return self.math("ADD", a, b)

    def sub(self, a, b):
        return self.math("SUBTRACT", a, b)

    def mul(self, a, b):
        return self.math("MULTIPLY", a, b)

    def div(self, a, b):
        return self.math("DIVIDE", a, b)

    def clamp01(self, a):
        return self.math("ADD", a, 0.0, clamp=True)

    def one_minus(self, a):
        return self.math("SUBTRACT", 1.0, a)

    def sq(self, a):
        return self.math("MULTIPLY", a, a)

    def sqrt(self, a):
        return self.math("SQRT", self.maxf(a, 0.0))

    def maxf(self, a, b):
        return self.math("MAXIMUM", a, b)

    def minf(self, a, b):
        return self.math("MINIMUM", a, b)

    def ease_out(self, a):
        return self.one_minus(self.sq(self.one_minus(a)))

    def smoothstep(self, a):
        return self.mul(self.sq(a), self.sub(3.0, self.mul(2.0, a)))

    def compare(self, op, a, b):
        n = self.node("FunctionNodeCompare", data_type="FLOAT", operation=op)
        self.put(n, "A", a)
        self.put(n, "B", b)
        return self.out(n, "Result")

    def bool_and(self, a, b):
        n = self.node("FunctionNodeBooleanMath", operation="AND")
        self.put(n, 0, a)
        self.put(n, 1, b)
        return n.outputs[0]

    def bool_not(self, a):
        n = self.node("FunctionNodeBooleanMath", operation="NOT")
        self.put(n, 0, a)
        return n.outputs[0]

    def switch(self, kind, cond, if_false, if_true):
        n = self.node("GeometryNodeSwitch", input_type=kind)
        self.put(n, "Switch", cond)
        self.put(n, "False", if_false)
        self.put(n, "True", if_true)
        return self.out(n, "Output")

    def vmath(self, op, a, b=None, scale=None):
        n = self.node("ShaderNodeVectorMath", operation=op)
        if a is not None:
            self.put(n, 0, a)
        if b is not None:
            self.put(n, 1, b)
        if scale is not None:
            self.put(n, 3, scale)
        return n

    def vadd(self, a, b):
        return self.vmath("ADD", a, b).outputs[0]

    def vsub(self, a, b):
        return self.vmath("SUBTRACT", a, b).outputs[0]

    def vscale(self, a, s):
        return self.vmath("SCALE", a, scale=s).outputs[0]

    def dot(self, a, b):
        return self.out(self.vmath("DOT_PRODUCT", a, b), "Value")

    def length(self, a):
        return self.out(self.vmath("LENGTH", a), "Value")

    def normalize(self, a):
        return self.vmath("NORMALIZE", a).outputs[0]

    def sep(self, vec):
        n = self.node("ShaderNodeSeparateXYZ")
        self.put(n, 0, vec)
        return n.outputs[0], n.outputs[1], n.outputs[2]

    def combine(self, x, y, z):
        n = self.node("ShaderNodeCombineXYZ")
        self.put(n, 0, x)
        self.put(n, 1, y)
        self.put(n, 2, z)
        return n.outputs[0]

    def rotate_vec(self, vec, rot):
        n = self.node("FunctionNodeRotateVector")
        self.put(n, "Vector", vec)
        self.put(n, "Rotation", rot)
        return self.out(n, "Vector")

    def seconds(self):
        return self.out(self.node("GeometryNodeInputSceneTime"), "Seconds")

    def bounds(self, geo):
        n = self.node("GeometryNodeBoundBox")
        self.put(n, "Geometry", geo)
        return self.out(n, "Min"), self.out(n, "Max")

    def position(self):
        return self.node("GeometryNodeInputPosition").outputs[0]

    def island(self):
        return self.out(self.node("GeometryNodeInputMeshIsland"), "Island Index")

    def random(self, kind, lo, hi, ident, seed):
        n = self.node("FunctionNodeRandomValue", data_type=kind)
        self.put(n, "Min", lo)
        self.put(n, "Max", hi)
        if not isinstance(ident, bpy.types.NodeSocket):
            # an unlinked ID socket is the point index, not its default value: a constant
            # ID must come from a node, or one "shared" value differs at every point
            c = self.node("FunctionNodeInputInt")
            c.integer = int(ident)
            ident = c.outputs[0]
        self.put(n, "ID", ident)
        self.put(n, "Seed", seed)
        return self.out(n, "Value")

    def accumulate_total(self, kind, value, group):
        n = self.node("GeometryNodeAccumulateField", data_type=kind, domain="POINT")
        self.put(n, "Value", value)
        self.put(n, "Group ID", group)
        return self.out(n, "Total")

    def piece_id(self, center):
        """Random ID of a loose piece taken from its rounded centre, not its island index:
        pieces that sit on the same spot (a mirror copy on top of the original, a ring
        around its post) get the same random values and move together instead of cutting
        through each other."""
        # round to the nearest step (snap floors): symmetric parts have centres at 0 give
        # or take float noise, and a floor would split -1e-12 and +1e-12 into two steps
        snap = self.node("ShaderNodeVectorMath", operation="SNAP")
        self.put(snap, 0, self.vadd(center, (0.5e-4, 0.5e-4, 0.5e-4)))
        self.put(snap, 1, (1e-4, 1e-4, 1e-4))
        if not has("FunctionNodeHashValue"):
            h = self.node("ShaderNodeTexWhiteNoise", noise_dimensions="3D")
            self.put(h, "Vector", self.vscale(snap.outputs[0], 1000.0))
            return self.math("FLOOR", self.mul(self.out(h, "Value"), 8388607.0))
        h = self.node("FunctionNodeHashValue", data_type="VECTOR")
        self.put(h, "Value", snap.outputs[0])
        return self.out(h, "Hash")

    def piece_center(self, group):
        total = self.accumulate_total("FLOAT_VECTOR", self.position(), group)
        count = self.accumulate_total("FLOAT", 1.0, group)
        return self.vscale(total, self.div(1.0, count))

    def stats(self, geo, value):
        n = self.node("GeometryNodeAttributeStatistic", data_type="FLOAT", domain="POINT")
        self.put(n, "Geometry", geo)
        self.put(n, "Attribute", value)
        return self.out(n, "Min"), self.out(n, "Max")

    def normalized(self, geo, value):
        lo, hi = self.stats(geo, value)
        span = self.maxf(self.sub(hi, lo), 1e-6)
        return self.clamp01(self.div(self.sub(value, lo), span))

    def stagger(self, p, order, spread, geo=None):
        # If all points share the same order (e.g. a 1-island mesh), use the full Start..End window
        s = self.minf(spread, 0.98)
        if geo is not None:
            lo, hi = self.stats(geo, order)
            # order is normalized to 0..1, so a real spread spans about 1; float noise on
            # equal values (islands at the same height) is divided by the tiny span floor of
            # normalized() and can reach 1e-3, which must still count as one shared order
            has_span = self.compare("GREATER_THAN", self.sub(hi, lo), 0.01)
            s = self.switch("FLOAT", has_span, 0.0, s)
        return self.clamp01(self.div(self.sub(p, self.mul(order, s)), self.one_minus(s)))

    def set_position(self, geo, position=None, offset=None):
        n = self.node("GeometryNodeSetPosition")
        self.put(n, "Geometry", geo)
        if position is not None:
            self.put(n, "Position", position)
        if offset is not None:
            self.put(n, "Offset", offset)
        return n.outputs[0]

    def capture(self, geo, kind, value, name="v", domain="POINT"):
        """Capture a field on geo before the points move. A field read by a node further
        down (a Delete after a Set Position) is evaluated on the moved points, so anything
        built from position() there would read the moved place instead of the rest."""
        n = self.node("GeometryNodeCaptureAttribute", domain=domain)
        n.capture_items.new(kind, name)
        self.put(n, "Geometry", geo)
        self.put(n, name, value)
        return self.out(n, "Geometry"), self.out(n, name)

    def delete(self, geo, selection, domain="POINT"):
        n = self.node("GeometryNodeDeleteGeometry", domain=domain)
        self.put(n, "Geometry", geo)
        self.put(n, "Selection", selection)
        return n.outputs[0]

    def join(self, *geos):
        n = self.node("GeometryNodeJoinGeometry")
        for g in geos:
            self.tree.links.new(g, n.inputs[0])
        return n.outputs[0]

    def separate(self, geo, selection, domain="FACE"):
        n = self.node("GeometryNodeSeparateGeometry", domain=domain)
        self.put(n, "Geometry", geo)
        self.put(n, "Selection", selection)
        return self.out(n, "Selection"), self.out(n, "Inverted")

    def diagonal(self, geo):
        lo, hi = self.bounds(geo)
        return self.maxf(self.length(self.vsub(hi, lo)), 1e-9)

    def triangulate(self, geo, selection=None):
        n = self.node("GeometryNodeTriangulate")
        self.put(n, "Mesh", geo)
        if selection is not None:
            self.put(n, "Selection", selection)
        return n.outputs[0]

    def set_material(self, geo, material):
        n = self.node("GeometryNodeSetMaterial")
        self.put(n, "Geometry", geo)
        self.put(n, "Material", material)
        return n.outputs[0]

    def split_if(self, geo, cond):
        n = self.node("GeometryNodeSplitEdges")
        self.put(n, "Mesh", geo)
        return self.switch("GEOMETRY", cond, geo, n.outputs[0])

    def self_matrix(self):
        so = self.node("GeometryNodeSelfObject")
        oi = self.node("GeometryNodeObjectInfo", transform_space="ORIGINAL")
        self.put(oi, "Object", so.outputs[0])
        m = self.out(oi, "Transform")
        inv = self.node("FunctionNodeInvertMatrix")
        self.put(inv, "Matrix", m)
        return m, self.out(inv, "Matrix")

    def xpoint(self, vec, mat):
        n = self.node("FunctionNodeTransformPoint")
        self.put(n, "Vector", vec)
        self.put(n, "Transform", mat)
        return self.out(n, "Vector")

    def xdir(self, vec, mat):
        n = self.node("FunctionNodeTransformDirection")
        self.put(n, "Direction", vec)
        self.put(n, "Transform", mat)
        return self.out(n, "Direction")

    def zof(self, vec):
        return self.sep(vec)[2]

    def lt(self, a, b):
        return self.compare("LESS_THAN", a, b)

    def _bump_coords(self, l, l1, kf, end=1.0):
        u = self.clamp01(self.div(self.sub(l, l1), self.maxf(self.sub(end, l1), 1e-4)))
        # bounce k starts at (1 - r^k) / (1 - r^kf) of the time
        whole = self.one_minus(self.math("POWER", BUMP_TIME, kf))
        gone = self.math("LOGARITHM", self.maxf(self.one_minus(self.mul(u, whole)), 1e-6), BUMP_TIME)
        k = self.minf(self.maxf(self.math("FLOOR", self.add(gone, 1e-5)), 0.0), self.sub(kf, 1.0))
        rk = self.math("POWER", BUMP_TIME, k)
        s = self.clamp01(self.div(self.sub(self.mul(u, whole), self.one_minus(rk)), self.mul(rk, 1.0 - BUMP_TIME)))
        return k, s

    def _bump_h(self, k, h0):
        return self.mul(h0, self.math("POWER", BUMP_RHO, k))

    def _bump_val(self, k, s, h0):
        return self.mul(self._bump_h(k, h0), self.mul(4.0, self.mul(s, self.one_minus(s))))

    def settle_curve(self, l, l1, bounces, h0, approach="in", end=1.0):
        kf = self.maxf(bounces, 1.0)
        h0e = self.switch("FLOAT", self.compare("GREATER_THAN", bounces, 0.5), 0.0, h0)
        x = self.clamp01(self.div(l, l1))
        if approach == "in":
            appr = self.one_minus(self.sq(x))
        elif approach == "go":
            appr = self.one_minus(self.mul(x, self.add(0.5, self.mul(x, 0.5))))
        else:
            appr = self.sq(self.one_minus(x))
        k, s = self._bump_coords(l, l1, kf, end)
        bump = self._bump_val(k, s, h0e)
        return self.switch("FLOAT", self.lt(l, l1), bump, appr)


class Effect:
    """Sets up Timeline + Live 3D Controller progress and clean start/end guards."""

    def __init__(self, name, description, with_controller=True):
        self.name = PREFIX + name
        self.with_controller = with_controller
        tree = bpy.data.node_groups.get(self.name)
        if tree is None:
            tree = bpy.data.node_groups.new(self.name, "GeometryNodeTree")
        tree.nodes.clear()
        tree.interface.clear()
        tree.is_modifier = True
        tree.description = description
        self.tree = tree
        self.b = Builder(tree)
        self.params = []
        self._socket("Geometry", "NodeSocketGeometry", "OUTPUT")
        self._socket("Geometry", "NodeSocketGeometry")
        self.param("Start Frame", "NodeSocketInt", 1, "Frame the effect starts")
        self.param("End Frame", "NodeSocketInt", 48, "Frame the object is complete")
        self.param("Reverse", "NodeSocketBool", False, "Play backwards: object takes itself apart")
        self.param("Smooth", "NodeSocketBool", True, "Ease in and out")
        if with_controller:
            self.param("Controller", "NodeSocketObject", None, "Optional 3D Controller empty: drag it across the model to build live")
            self.param("Falloff", "NodeSocketFloat", 1.0, "Controller transition softness in scene units", 0.001, 50.0)

    def _socket(self, name, kind, in_out="INPUT"):
        return self.tree.interface.new_socket(name=name, in_out=in_out, socket_type=kind)

    def param(self, name, kind, default, tip="", lo=None, hi=None, hidden=False):
        item = self._socket(name, kind)
        if hidden and hasattr(item, "hide_in_modifier"):
            item.hide_in_modifier = True
        if default is not None:
            item.default_value = default
        if lo is not None:
            item.min_value = lo
        if hi is not None:
            item.max_value = hi
        item.description = tip
        self.params.append(name)
        return item

    def plan_params(self, pivot=False, spin=False, after=False):
        """Hidden inputs set by Apply when several objects are selected: every object then
        moves as one rigid piece along a path the operator checked against the others."""
        self.param("Plan", "NodeSocketBool", False, "Set by Apply for multi object selections", hidden=True)
        self.param("Plan Offset", "NodeSocketVector", (0.0, 0.0, 0.0), "World space move of this object", hidden=True)
        self.param("Plan Lead", "NodeSocketFloat", 0.0, "Frames between this object and the first one", hidden=True)
        if after:
            self.param("Plan Next", "NodeSocketFloat", -1.0, "Frames until the next object lands on this one, below 0 = none does", hidden=True)
        if pivot:
            self.param("Plan Pivot", "NodeSocketVector", (0.0, 0.0, 0.0), "Object space pivot", hidden=True)
        if spin:
            self.param("Plan Spin From", "NodeSocketFloat", 1.0, "Spin and grow only while farther than this", hidden=True)

    def _p_from_frame(self, frame):
        b = self.b
        mr = b.node("ShaderNodeMapRange", data_type="FLOAT", clamp=True)
        b.put(mr, 0, frame)
        b.put(mr, 1, self.g("Start Frame"))
        b.put(mr, 2, self.g("End Frame"))
        raw = mr.outputs[0]
        p = b.switch("FLOAT", self.g("Smooth"), raw, b.smoothstep(raw))
        return b.switch("FLOAT", self.g("Reverse"), p, b.one_minus(p))

    def begin(self):
        b = self.b
        self.gin = b.node("NodeGroupInput")
        self.gout = b.node("NodeGroupOutput")
        self.frame = b.out(b.node("GeometryNodeInputSceneTime"), "Frame")
        self.p = self._p_from_frame(self.frame)
        self.geo = self.keep_textures(self.g("Geometry"))

        if self.with_controller:
            # the controller is read in the world, like the model: a model with unapplied
            # non-uniform scale, a turn or a parent sweeps exactly where the controller is
            oi = b.node("GeometryNodeObjectInfo", transform_space="ORIGINAL")
            b.put(oi, "Object", self.g("Controller"))
            self.ctrl_loc = b.out(oi, "Location")
            self.ctrl_dir = b.normalize(b.rotate_vec((0.0, 0.0, 1.0), b.out(oi, "Rotation")))
            self.ctrl_m, _inv = b.self_matrix()
            # Unlinked Object socket returns Scale=(0,0,0), any real Empty has length > 0
            self.has_ctrl = b.compare("GREATER_THAN", b.length(b.out(oi, "Scale")), 0.0001)
        else:
            self.has_ctrl = None

    def keep_textures(self, geo):
        """Materials that go by the place of the product (pins.py): every point remembers where it was
        before anything moved, and the faces get the copies of the materials that read it."""
        b = self.b
        self.param("Keep Textures", "NodeSocketBool", False, "Set by Apply: textures stay where they were on the product", hidden=True)
        self.param("Texture Middle", "NodeSocketVector", (0.0, 0.0, 0.0), hidden=True)
        self.param("Texture Size", "NodeSocketVector", (1.0, 1.0, 1.0), hidden=True)
        share = b.vmath("DIVIDE", b.vsub(b.position(), self.g("Texture Middle")), b.vscale(self.g("Texture Size"), 2.0)).outputs[0]
        out = geo
        for name, value in (("bufx_gen", b.vadd(share, (0.5, 0.5, 0.5))), ("bufx_obj", b.position())):
            old = b.node("GeometryNodeInputNamedAttribute", data_type="FLOAT_VECTOR")
            b.put(old, "Name", name)
            n = b.node("GeometryNodeStoreNamedAttribute", data_type="FLOAT_VECTOR", domain="POINT")
            b.put(n, "Geometry", out)
            b.put(n, "Selection", b.bool_not(b.out(old, "Exists")))      # an effect before this one knows better
            b.put(n, "Name", name)
            b.put(n, "Value", value)
            out = n.outputs[0]
        at = b.node("GeometryNodeInputMaterialIndex").outputs[0]
        for k in range(PINS):
            self.param(f"Texture Slot {k + 1}", "NodeSocketInt", -1, hidden=True)
            self.param(f"Texture Material {k + 1}", "NodeSocketMaterial", None, hidden=True)
            c = b.node("FunctionNodeCompare", data_type="INT", operation="EQUAL")
            b.put(c, "A", at)
            b.put(c, "B", self.g(f"Texture Slot {k + 1}"))
            n = b.node("GeometryNodeSetMaterial")
            b.put(n, "Geometry", out)
            b.put(n, "Selection", b.out(c, "Result"))
            b.put(n, "Material", self.g(f"Texture Material {k + 1}"))
            out = n.outputs[0]
        return b.switch("GEOMETRY", self.g("Keep Textures"), geo, out)

    def g(self, name):
        return self.gin.outputs[name]

    def ctrl_progress(self, sample_pos):
        """Per-point/per-piece 0..1 progress driven by dragging the 3D Controller empty."""
        b = self.b
        d = b.dot(b.vsub(b.xpoint(sample_pos, self.ctrl_m), self.ctrl_loc), self.ctrl_dir)
        falloff = b.maxf(self.g("Falloff"), 0.02)
        raw = b.clamp01(b.sub(0.5, b.div(d, falloff)))
        sm = b.switch("FLOAT", self.g("Smooth"), raw, b.smoothstep(raw))
        return b.switch("FLOAT", self.g("Reverse"), sm, b.one_minus(sm))

    def local_progress(self, sample_pos, order, stagger_amount, geo=None):
        """Uses Live Controller field if linked, else clean staggered timeline progress."""
        b = self.b
        time_local = b.stagger(self.p, order, stagger_amount, geo=geo)
        if not self.with_controller:
            return time_local
        return b.switch("FLOAT", self.has_ctrl, time_local, self.ctrl_progress(sample_pos))

    def finish_raw(self, result, scale=True):
        """Everything ends here. The product can be there between two frames only: it grows in
        and shrinks out quickly. scale=False: an effect
        that clears itself away keeps its size, the last of a scanned can shrank inside the line."""
        b = self.b
        if "Show From" not in self.params:
            self.param("Show From", "NodeSocketInt", -1000000, hidden=True)
            self.param("Show Until", "NodeSocketInt", 1000000, hidden=True)
        a = b.div(b.sub(self.frame, self.g("Show From")), 8.0)
        z = b.div(b.sub(self.g("Show Until"), self.frame), 8.0)
        k = b.clamp01(b.minf(a, z) if scale else b.mul(b.minf(a, z), 1e4))
        lo, hi = b.bounds(result)
        mid = b.vscale(b.vadd(lo, hi), 0.5)
        small = b.set_position(result, position=b.vadd(mid, b.vscale(b.vsub(b.position(), mid), b.smoothstep(k))))
        small = b.switch("GEOMETRY", b.compare("LESS_EQUAL", k, 1e-5), small, None)
        out = b.switch("GEOMETRY", b.compare("GREATER_EQUAL", k, 1.0), small, result)
        self.tree.links.new(out, self.gout.inputs[0])
        return self.tree

    def off_floor(self, result):
        """The underside of a product lies in the same plane as the floor it stands on. While an effect lets
        you look inside, that shows as a black disc: until the end the underside sits a hair higher. A trace of
        that stays on the finished product (3 thousandths of a millimetre at 10 cm): back in the plane of the
        floor, or of the glass a drink stands in, clear parts changed their brightness on the last frame."""
        self.lifts = True
        b = self.b
        m, minv = b.self_matrix()
        lo, hi = b.bounds(b.set_position(self.geo, position=b.xpoint(b.position(), m)))
        d = b.length(b.vsub(hi, lo))
        w = b.xpoint(b.position(), m)
        k = b.switch("FLOAT", self.has_ctrl, b.maxf(b.clamp01(b.mul(b.one_minus(self.p), 12.0)), 0.02), 1.0)
        up = b.combine(0.0, 0.0, b.mul(b.mul(d, 0.0015), k))
        flat = b.lt(b.sub(b.zof(w), b.zof(lo)), b.mul(d, 0.0004))
        return b.set_position(result, position=b.switch("VECTOR", flat, b.position(), b.xpoint(b.vadd(w, up), minv)))

    def finish(self, result, guard_geo=None, guard_pos=None, allow_empty=True, scale=True):
        b = self.b
        if self.with_controller:
            g_geo = self.geo if guard_geo is None else guard_geo
            g_pos = b.position() if guard_pos is None else guard_pos
            cmin, cmax = b.stats(g_geo, self.ctrl_progress(g_pos))
            eff_min = b.switch("FLOAT", self.has_ctrl, self.p, cmin)
            eff_max = b.switch("FLOAT", self.has_ctrl, self.p, cmax)
        else:
            eff_min, eff_max = self.p, self.p
        done = b.compare("GREATER_EQUAL", eff_min, 0.9999)
        empty_raw = b.compare("LESS_EQUAL", eff_max, 0.0001)
        empty = empty_raw if allow_empty is True else b.bool_and(empty_raw, allow_empty)
        whole = self.off_floor(self.geo) if getattr(self, "lifts", False) else self.geo
        full = b.switch("GEOMETRY", done, result, whole)
        return self.finish_raw(b.switch("GEOMETRY", empty, full, None), scale)


def _piece_transform(b, center, scale, offset=None, axis=None, angle=None):
    pos = b.position()
    if axis is not None:
        n = b.node("ShaderNodeVectorRotate", rotation_type="AXIS_ANGLE")
        b.put(n, "Vector", pos)
        b.put(n, "Center", center)
        b.put(n, "Axis", axis)
        b.put(n, "Angle", angle)
        pos = n.outputs[0]
    pos = b.vadd(center, b.vscale(b.vsub(pos, center), scale))
    if offset is not None:
        pos = b.vadd(pos, offset)
    return pos


def _plan_local(e, geo, local_single):
    """Per point progress: island stagger for one object, the object's own timing (one
    rigid piece) when Apply planned a multi object selection."""
    b = e.b
    lo, hi = b.bounds(geo)
    obj_c = b.vscale(b.vadd(lo, hi), 0.5)
    plan_local = e.p if not e.with_controller else b.switch("FLOAT", e.has_ctrl, e.p, e.ctrl_progress(obj_c))
    return b.switch("FLOAT", e.g("Plan"), local_single, plan_local)


def build_pop_in():
    e = Effect("Pop In", "Parts scale up from nothing with a springy settle, never past their real size")
    e.param("Spring", "NodeSocketFloat", 0.2, "How far each part springs back before it settles. Very small parts grow in without it", 0.0, 0.6)
    e.param("Bounces", "NodeSocketInt", 2, "Number of spring settles", 0, 6)
    e.param("Stagger", "NodeSocketFloat", 0.6, "0 = all at once, 1 = one after another", 0.0, 1.0)
    e.param("Split Faces", "NodeSocketBool", False, "Off = loose parts pop, on = every face pops")
    e.param("Seed", "NodeSocketInt", 0)
    e.plan_params(pivot=True)
    e.param("Plan Share", "NodeSocketFloat", 1.0, "Size of this part, measured by the whole selection", hidden=True)
    e.begin()
    b = e.b
    geo = b.split_if(e.geo, e.g("Split Faces"))
    isl = b.island()
    center = b.piece_center(isl)
    order = b.normalized(geo, b.random("FLOAT", 0.0, 1.0, b.piece_id(center), e.g("Seed")))
    local_single = e.local_progress(center, order, e.g("Stagger"), geo=geo)
    local = _plan_local(e, geo, local_single)
    # hundreds of sprinkles that shrink and grow again within a few frames read as a flicker: the
    # smaller a part is on the product, the less it springs back and the longer it takes to grow
    off = b.vsub(b.position(), center)
    spread = b.math("SQRT", b.div(b.accumulate_total("FLOAT", b.dot(off, off), isl), b.accumulate_total("FLOAT", 1.0, isl)))
    share = b.switch("FLOAT", e.g("Plan"), b.div(b.mul(spread, 2.0), b.maxf(b.diagonal(geo), 1e-9)), e.g("Plan Share"))
    calm = b.one_minus(b.smoothstep(b.clamp01(b.div(b.sub(share, 0.04), 0.06))))
    lands = b.add(0.45, b.mul(calm, 0.55))
    scale = b.clamp01(b.one_minus(b.settle_curve(local, lands, e.g("Bounces"), b.mul(e.g("Spring"), b.one_minus(calm)), approach="out")))
    pivot = b.switch("VECTOR", e.g("Plan"), center, e.g("Plan Pivot"))
    geo_c, hide_c = b.capture(geo, "BOOLEAN", b.compare("LESS_EQUAL", local, 0.001), "hide")
    moved = b.set_position(geo_c, position=_piece_transform(b, pivot, scale))
    return e.finish(b.delete(moved, hide_c), guard_geo=geo, guard_pos=center)


def build_grow():
    e = Effect("Grow", "The object grows up out of the floor: it scales up smoothly from its base to its exact size, each part that stands on the base from its own base, details riding along with the part they sit on")
    e.param("Direction", "NodeSocketVector", (0.0, 0.0, 1.0), "Growth direction in the world (up = grows out of the floor)")
    e.param("Parts Apart", "NodeSocketBool", True, "Set by Apply: the parts on the base stand apart (an array of bottles), so each grows from its own base", hidden=True)
    e.param("Plan", "NodeSocketBool", False, "Set by Apply: this object is one piece of a product made of several selected objects", hidden=True)
    e.param("Plan Pivot", "NodeSocketVector", (0.0, 0.0, 0.0), "Object space base point of the whole product", hidden=True)
    e.begin()
    b = e.b
    # the base is found in the world, at the object's real size and turn: a Y-up import, a
    # centimetre import or a part under a turned parent still grows out of the floor
    m, minv = b.self_matrix()
    d = b.normalize(e.g("Direction"))
    pos = b.position()
    wpos = b.xpoint(pos, m)
    h = b.dot(wpos, d)
    lo, hi = b.stats(e.geo, h)
    span = b.maxf(b.sub(hi, lo), 1e-9)
    # parts that stand on the base (an array of bottles) each grow from their own base point; a
    # one piece product, details included (eyes, a cap), grows as one from one base point, so
    # nothing ever moves against anything else
    isl = b.island()
    foot = b.add(lo, b.mul(span, 0.05))
    if has("GeometryNodeFieldMinAndMax"):
        mm = b.node("GeometryNodeFieldMinAndMax", data_type="FLOAT", domain="POINT")
        b.put(mm, "Value", h)
        b.put(mm, "Group ID", isl)
        base = b.compare("LESS_EQUAL", b.out(mm, "Min"), foot)
    else:
        base = b.compare("GREATER_THAN", b.accumulate_total("FLOAT", b.compare("LESS_EQUAL", h, foot), isl), 0.5)
    mx = b.node("GeometryNodeAttributeStatistic", data_type="FLOAT", domain="POINT")
    b.put(mx, "Geometry", e.geo)
    b.put(mx, "Attribute", b.switch("FLOAT", base, -1.0, isl))
    mn = b.node("GeometryNodeAttributeStatistic", data_type="FLOAT", domain="POINT")
    b.put(mn, "Geometry", e.geo)
    b.put(mn, "Attribute", b.switch("FLOAT", base, 1.0e9, isl))
    # several base pieces grow from their own base points only when they stand apart (Apply
    # measures that on the real shape); touching pieces (a pile of lemon wedges) are one product
    multi = b.bool_and(b.compare("GREATER_THAN", b.out(mx, "Max"), b.out(mn, "Min")), e.g("Parts Apart"))
    gid = b.switch("FLOAT", multi, 0.0, b.add(isl, 1.0))
    side, own = b.vsub(wpos, b.vscale(d, h)), b.switch("FLOAT", base, -1.0, gid)
    if has("GeometryNodeFieldAverage"):
        avg = b.node("GeometryNodeFieldAverage", data_type="FLOAT_VECTOR", domain="POINT")
        b.put(avg, "Value", side)
        b.put(avg, "Group ID", own)
        mean = b.out(avg, "Mean")
    else:
        mean = b.vscale(b.accumulate_total("FLOAT_VECTOR", side, own), b.div(1.0, b.accumulate_total("FLOAT", 1.0, own)))
    # the base point is found in the world and handed back in object space: a uniform scale
    # about it is the same in both
    cen_f = b.xpoint(b.vadd(mean, b.vscale(d, lo)), minv)
    geo_c, cen_a = b.capture(e.geo, "VECTOR", cen_f, "gp")
    m2p = b.node("GeometryNodeMeshToPoints", mode="VERTICES")
    b.put(m2p, "Mesh", geo_c)
    b.put(m2p, "Selection", base)
    # a piece on the base grows from its own base point; a detail higher up rides along with
    # the base piece nearest to its centre, the whole detail with one pivot, so it keeps its shape
    sn = b.node("GeometryNodeSampleNearest", domain="POINT")
    b.put(sn, "Geometry", m2p.outputs[0])
    b.put(sn, "Sample Position", b.piece_center(isl))
    si = b.node("GeometryNodeSampleIndex", data_type="FLOAT_VECTOR", domain="POINT")
    b.put(si, "Geometry", m2p.outputs[0])
    b.put(si, "Value", cen_a)
    b.put(si, "Index", sn.outputs[0])
    pivot = b.switch("VECTOR", base, si.outputs[0], cen_f)
    # several selected objects that form one product (a bottle and its cap, a can and its
    # label) all grow from the one base point of the whole product, so they stay together
    pivot = b.switch("VECTOR", e.g("Plan"), pivot, e.g("Plan Pivot"))
    s = b.clamp01(b.ease_out(b.clamp01(e.p)))
    # under 5 percent of its size the object is not shown: a speck that small reads as nothing
    # and its faces would be too small to shade cleanly
    geo_h, hide = b.capture(e.geo, "BOOLEAN", b.compare("LESS_THAN", s, 0.05), "hide")
    moved = b.set_position(geo_h, position=b.vadd(pivot, b.vscale(b.vsub(pos, pivot), s)))
    return e.finish(b.delete(moved, hide), guard_geo=e.geo, guard_pos=pos)


from . import breaks as _brk

EFFECTS = [
    ("DETONATION", "Detonation", _brk.build_blast),
    ("POP_IN", "Pop In", build_pop_in),
    ("GROW", "Grow", build_grow),
]


def get_group(key):
    label, fn = next((label, fn) for k, label, fn in EFFECTS if k == key)
    tree = bpy.data.node_groups.get(PREFIX + label)
    if tree is not None and "Keep Textures" not in tree.interface.items_tree:
        # made by an older version: what wears it keeps it as it is
        tree.name = PREFIX + label + ".old"
        tree = None
    return fn() if tree is None else tree
