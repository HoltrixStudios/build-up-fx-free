# Build-Up FX: cuts a product into closed pieces and drops them with real physics.
# The user's object is never changed. The pieces live in a hidden helper object, their motion in a second one.
import math
import random

import bmesh
import bpy
from mathutils import Matrix, Quaternion, Vector, noise

INNER_NAME = "BUFX Inside"
SIM_SIZE = 2.0        # every product is simulated at this size, so a ring and a car break with the same weight
SIM_RATE = 60        # samples per second of simulated time
INNER_ATTR = "bufx_inside"
PIECE_ATTR = "bufx_piece"
TURN_ATTR = "bufx_turned"       # on a face: the model has it inside out, it goes back like that at the end
FULL_ATTR = "bufx_full"         # on a drop: from its round shape back to the block it was cut as


def even_noise(p):
    """Smooth noise as a vector. Blender's own noise_vector gives other numbers in every session, this one never does."""
    p = Vector(p)
    return Vector((noise.noise(p + Vector((9.32, -1.53, -7.95))), noise.noise(p), noise.noise(p + Vector((6.23, 13.17, -3.71)))))


def _principled(mat):
    if mat is None or not mat.use_nodes or mat.node_tree is None:
        return None
    return next((n for n in mat.node_tree.nodes if n.type == "BSDF_PRINCIPLED"), None)


def _linear(c):
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def _source_of(sock, depth=0):
    """What feeds a socket: ("IMAGE", node, output name) or ("COLOR", rgba), or None when it cannot be told."""
    if sock is None or not sock.is_linked or depth > 12:
        return None
    link = sock.links[0]
    n = link.from_node
    if n.type == "TEX_IMAGE":
        return ("IMAGE", n, link.from_socket.name) if n.image is not None else None
    if n.type == "RGB":
        return ("COLOR", tuple(n.outputs[0].default_value))
    found = [r for r in (_source_of(s, depth + 1) for s in n.inputs) if r is not None]
    for r in found:
        if r[0] == "IMAGE":
            return r
    if n.type == "VALTORGB":
        return ("COLOR", tuple(n.color_ramp.evaluate(0.5 if n.inputs[0].is_linked else n.inputs[0].default_value)))
    return found[0] if found else None


def _image_mean(img, me, slot):
    """Average color of the part of the picture that the faces of me with this material show. A picture of
    many colors (a printed label) has no color of its own: its average is a muddy mix, so it comes back grey."""
    import numpy as np
    small = None
    try:
        small = img.copy()
        small.scale(256, 256)
        px = np.empty(256 * 256 * 4, dtype=np.float32)
        small.pixels.foreach_get(px)
        px = px.reshape(256, 256, 4)
        uv = me.uv_layers.active
        if uv is None:
            got, w = px.reshape(-1, 4), None
        else:
            polys = [p for p in me.polygons if p.material_index == slot] or me.polygons[:]
            polys = polys[::max(1, len(polys) // 1500)]
            at = np.array([[sum(uv.uv[i].vector[k] for i in p.loop_indices) / p.loop_total for k in (0, 1)] for p in polys])
            at = (np.mod(at, 1.0) * 255).astype(int)
            got, w = px[at[:, 1], at[:, 0]], np.array([max(p.area, 1e-12) for p in polys])
        c = [float(x) for x in np.average(got, axis=0, weights=w)]
        hue = got[:, :3] - got[:, :3].mean(axis=1, keepdims=True)
        if float(np.average(np.abs(hue - np.average(hue, axis=0, weights=w)).sum(axis=1), weights=w)) > 0.22:
            c[:3] = [sum(c[:3]) / 3] * 3
        if img.colorspace_settings.name == "sRGB" and not img.is_float:
            c = [_linear(x) for x in c[:3]] + c[3:]
        return tuple(c)
    except (RuntimeError, ValueError, IndexError, TypeError):
        return None
    finally:
        if small is not None:
            bpy.data.images.remove(small)


def _shown(sock, me, slot, alpha=False):
    """The value of a color or alpha input as it looks on me, also when a picture drives it. None = cannot be told."""
    src = _source_of(sock)
    if src is None:
        if sock.is_linked:
            return None
        return sock.default_value if alpha else tuple(sock.default_value)[:3]
    if src[0] == "COLOR":
        return None if alpha else src[1][:3]
    c = _image_mean(src[1].image, me, slot)
    if c is None:
        return None
    return (c[3] if src[2] == "Alpha" else sum(c[:3]) / 3) if alpha else c[:3]


def main_material(me, obj=None):
    """(slot, material) that covers most of the mesh. obj: its own slots count when given."""
    area = {}
    for p in me.polygons:
        area[p.material_index] = area.get(p.material_index, 0.0) + p.area
    slot = max(area, key=area.get) if area else 0
    if obj is not None:
        return (slot, obj.material_slots[slot].material) if slot < len(obj.material_slots) else (slot, None)
    return (slot, me.materials[slot]) if slot < len(me.materials) else (slot, None)


def material_kind(mat, me, slot):
    """GLASS, LIQUID or SOLID, read from the material."""
    if mat is None:
        return "SOLID"
    trans, ior = 0.0, 1.45
    bsdf = _principled(mat)
    if bsdf is not None:
        trans = bsdf.inputs["Transmission Weight"].default_value
        ior = bsdf.inputs["IOR"].default_value
        if trans < 0.5:
            a = _shown(bsdf.inputs["Alpha"], me, slot, alpha=True)
            if a is not None and a < 0.75:
                trans = 1.0
    elif mat.use_nodes and mat.node_tree is not None:
        node = next((n for n in mat.node_tree.nodes if n.type in ("BSDF_GLASS", "BSDF_REFRACTION")), None)
        if node is not None:
            trans, ior = 1.0, node.inputs["IOR"].default_value
    if trans < 0.5:
        return "SOLID"
    return "LIQUID" if ior < 1.40 else "GLASS"


def inside_material(name, first, kind, me, slot, shell=False):
    """Material of the broken faces. Glass breaks into glass. A solid gets its own color, a little lighter, in
    a material of its own so it can be changed; metal stays metal."""
    src = _principled(first)
    pic = src is not None and (_source_of(src.inputs["Base Color"]) or ("",))[0] == "IMAGE"
    clear = src is None or src.inputs["Transmission Weight"].default_value >= 0.5
    if kind in ("GLASS", "LIQUID") and first is not None and not pic and (clear or kind == "LIQUID"):
        return first
    name = f"{INNER_NAME}{' Shell' if shell else ''} ({first.name if first is not None else name})"
    mat = bpy.data.materials.get(name)
    if mat is not None:
        return mat
    mat = bpy.data.materials.new(name)
    mat["bufx_generated"] = "inside"
    mat.use_nodes = True
    bsdf = _principled(mat)
    col, metal, rough = None, 0.0, 0.72
    if src is not None:
        col = _shown(src.inputs["Base Color"], me, slot)
        if not src.inputs["Metallic"].is_linked:
            metal = src.inputs["Metallic"].default_value
        elif shell:      # a picture says where it is metal
            metal = _shown(src.inputs["Metallic"], me, slot, alpha=True) or 0.0
    elif first is not None:
        col = tuple(first.diffuse_color)[:3]
    if col is None:
        col = (0.35, 0.34, 0.33)
    if kind == "SOLID":
        if metal > 0.5:
            rough = 0.35
            if src.inputs["Base Color"].is_linked:
                # printed metal: the bare metal under the print
                bare = [_principled(m) for m in me.materials if m is not None and m is not first]
                bare = [n.inputs["Base Color"].default_value for n in bare if n is not None and not n.inputs["Base Color"].is_linked
                        and not n.inputs["Metallic"].is_linked and n.inputs["Metallic"].default_value > 0.5]
                col = tuple(bare[0])[:3] if bare else (0.6, 0.6, 0.6)
        else:
            metal = 0.0
            col = tuple(min(0.85, 0.06 + 0.94 * c) for c in col)
    else:
        rough, metal = 0.05, 0.0
        bsdf.inputs["Transmission Weight"].default_value = src.inputs["Transmission Weight"].default_value if src is not None else 0.0
        bsdf.inputs["IOR"].default_value = src.inputs["IOR"].default_value if src is not None else 1.45
        if kind == "GLASS" and src is not None:
            a = _shown(src.inputs["Alpha"], me, slot, alpha=True)
            bsdf.inputs["Alpha"].default_value = 1.0 if a is None else max(a, 0.1)
    if shell and kind == "SOLID":
        # looking into a can or a box: a bright inside lights itself up from all sides and looked like a white lid
        k = min(1.0, 0.4 / max(*col, 1e-6))
        col, rough = tuple(k * c for c in col), max(rough, 0.5)
    bsdf.inputs["Base Color"].default_value = (*col, 1.0)
    bsdf.inputs["Roughness"].default_value = rough
    bsdf.inputs["Metallic"].default_value = metal
    mat.diffuse_color = (*col, 1.0)
    return mat


class Part:
    """One loose part of one object: its mesh, what it is made of and the material of its broken faces."""
    __slots__ = ("me", "thin", "kind", "mat", "shell", "sheet")


def _filled(me, limit):
    """me with its small holes closed (a drink that is open where the neck of the bottle was cut off), or None."""
    bm = bmesh.new()
    bm.from_mesh(me)
    rim = [e for e in bm.edges if len(e.link_faces) == 1]
    out = None
    if rim:
        lo, hi = _bounds([v.co for e in rim for v in e.verts])
        if (hi - lo).length < limit:
            bmesh.ops.holes_fill(bm, edges=rim, sides=0)
            bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
            if _closed(bm):
                if bm.calc_volume(signed=True) < 0:
                    bmesh.ops.reverse_faces(bm, faces=bm.faces[:])
                out = me.copy()
                bm.to_mesh(out)
    bm.free()
    return out


def _is_metal(mat):
    n = _principled(mat)
    return n is not None and not n.inputs["Metallic"].is_linked and n.inputs["Metallic"].default_value > 0.5


def _hollow(out, flat, slack):
    """A glass body right inside another one of the same object and the same material is no drink: it is the
    inner wall of a hollow bottle. Both become one part with an empty middle."""
    for f in sorted(flat, key=lambda f: f[3]):
        p, lo, hi, box, vol, _slot, first, o, closed = f
        if p.thin or closed is not None or p.kind == "SOLID" or vol <= 0.0:
            continue
        near = [g for g in flat if g is not f and g[7] is o and g[6] is first and not g[0].thin and g[8] is None
                and g[3] > box * 1.02 and vol > g[4] * 0.3 and vol < g[4]
                and all(lo[k] > g[1][k] - slack and hi[k] < g[2][k] + slack for k in range(3))]
        if not near:
            continue
        g = min(near, key=lambda g: g[3])
        if any(h[7] is not o and h[0].kind != "SOLID" and h[3] > g[3] * 1.02
               and all(g[1][k] > h[1][k] - slack and g[2][k] < h[2][k] + slack for k in range(3)) for h in flat):
            continue      # the pair stands in a bottle of its own: a drink made of two bodies
        bm = bmesh.new()
        bm.from_mesh(p.me)
        if bm.calc_volume(signed=True) > 0:
            bmesh.ops.reverse_faces(bm, faces=bm.faces[:])
        bm.to_mesh(p.me)
        bm.free()
        bm = bmesh.new()
        bm.from_mesh(g[0].me)
        if bm.calc_volume(signed=True) < 0:
            bmesh.ops.reverse_faces(bm, faces=bm.faces[:])
        n = len(bm.faces)
        bm.from_mesh(p.me)
        # the inner wall was turned here too: what faced out in the model faces out again at the end
        lay = bm.faces.layers.float.get(TURN_ATTR) or bm.faces.layers.float.new(TURN_ATTR)
        bm.faces.ensure_lookup_table()
        for face in bm.faces[n:]:
            face[lay] = 0.0 if face[lay] > 0.5 else 1.0
        bm.to_mesh(g[0].me)
        bm.free()
        bpy.data.meshes.remove(p.me)
        for ps in out:
            if p in ps:
                ps.remove(p)
        flat.remove(f)
        flat[flat.index(g)] = g[:4] + (g[4] - vol,) + g[5:]


def read_parts(objs, src, diag, kind="AUTO", inside=None, splash=False):
    """[[Part, ...] for every object]. A drink is known by where it is: a full, closed body inside a
    see-through one. The material alone does not tell: many models give the bottle the light bending of
    water, or the drink an ordinary picture."""
    out, flat = [], []
    for o, me in zip(objs, src):
        ps = []
        for m, thin in solid_parts(me, diag):
            p = Part()
            p.me, p.thin = m, thin
            slot, first = main_material(m)
            p.kind = material_kind(first, m, slot)
            lo, hi = _bounds([v.co for v in m.vertices])
            box = max((hi - lo).x, 1e-9) * max((hi - lo).y, 1e-9) * max((hi - lo).z, 1e-9)
            vol, p.shell = 0.0, False
            closed = _filled(m, 0.45 * (hi - lo).length) if thin and p.kind != "SOLID" and len(flat) < 400 else None
            if closed is not None or not thin:
                me_ = m
                m = closed or m
                bm = bmesh.new()
                bm.from_mesh(m)
                vol = abs(bm.calc_volume())
                bm.free()
                m = me_
            ps.append(p)
            flat.append((p, lo, hi, box, vol, slot, first, o, closed))
        out.append(ps)
    slack = diag * 0.015
    _hollow(out, flat, slack)
    see = {id(f[0]): f[0].kind != "SOLID" for f in flat}
    for p, lo, hi, box, vol, slot, first, o, closed in flat:
        drink = vol > box * 0.3 and any(
            q is not p and see[id(q)] and b > box * 1.02 and vol > b * 0.08
            and all(lo[k] > qlo[k] - slack and hi[k] < qhi[k] + slack for k in range(3))
            for q, qlo, qhi, b, *_ in flat)
        if kind in ("AUTO", "GLASS"):
            p.kind = "LIQUID" if drink else "GLASS" if p.kind == "LIQUID" or kind == "GLASS" else p.kind
        else:
            p.kind = kind
        if closed is not None:
            spare = closed
            if drink:
                p.me, p.thin, spare = closed, False, p.me
            bpy.data.meshes.remove(spare)
        # a can or a tin is sheet metal, also when it was modelled as a full body
        p.shell = kind == "AUTO" and p.kind == "SOLID" and vol > box * 0.45 and _is_metal(first) and (hi - lo).length > diag * 0.4
        p.sheet = not p.shell and closed is None and (p.thin or vol < box * 0.15)      # with or without a thickness
        p.thin = p.thin or p.shell
        p.mat = inside or inside_material(o.name, first, p.kind, p.me, slot)
        if p.kind == "SOLID" and p.me.attributes.get(TURN_ATTR) is not None:
            p.me.attributes.remove(p.me.attributes[TURN_ATTR])      # only light that goes through sees the difference
    # a sheet that stands in the drink and is as large as the drink is its bubbles or its foam: it goes with the splash
    wet = [f for f in flat if f[0].kind == "LIQUID"] if splash else []
    for p, lo, hi, box, *_ in flat:
        if p.sheet and any(box > b * 0.3 and all(lo[k] > qlo[k] - slack and hi[k] < qhi[k] + slack for k in range(3))
                           for _q, qlo, qhi, b, *_ in wet):
            for ps in out:
                if p in ps:
                    ps.remove(p)
            bpy.data.meshes.remove(p.me)
    return out


def world_mesh(context, obj, skip):
    """The product exactly as it is shown (all modifiers of the user, none of ours), in world space."""
    off = [m for m in obj.modifiers if m.name in skip and m.show_viewport]
    for m in off:
        m.show_viewport = False
    try:
        dg = context.evaluated_depsgraph_get()
        dg.update()
        ev = obj.evaluated_get(dg)
        me = bpy.data.meshes.new_from_object(ev, preserve_all_data_layers=True, depsgraph=dg)
        mats = [s.material for s in ev.material_slots]
    finally:
        for m in off:
            m.show_viewport = True
    # one by one: clearing the list would give every face the first material
    while len(me.materials) < len(mats):
        me.materials.append(None)
    for i, m in enumerate(mats):
        me.materials[i] = m.original if m is not None else None
    me.transform(obj.matrix_world)
    if obj.matrix_world.determinant() < 0:
        me.flip_normals()
    return me


def _islands(bm):
    """Loose parts as lists of faces."""
    bm.faces.ensure_lookup_table()
    seen, out = set(), []
    for f in bm.faces:
        if f in seen:
            continue
        stack, part = [f], []
        seen.add(f)
        while stack:
            a = stack.pop()
            part.append(a)
            for e in a.edges:
                for g in e.link_faces:
                    if g not in seen:
                        seen.add(g)
                        stack.append(g)
        out.append(part)
    return out


def _bounds(verts):
    lo = Vector((min(v[i] for v in verts) for i in range(3)))
    hi = Vector((max(v[i] for v in verts) for i in range(3)))
    return lo, hi


def _closed(bm):
    return all(len(e.link_faces) == 2 for e in bm.edges)


def _one_by_one(bm, groups):
    """bm cut into its loose parts (groups of face numbers), one after the other, each as its own bmesh. Halved
    again and again: a full copy for every part needed 6 GB for 300 sprinkles, and closed Blender with 1000."""
    if not groups:      # an object without faces
        bm.free()
        return
    if len(groups) == 1:
        yield bm
        return
    mid = len(groups) // 2
    for some in (groups[:mid], groups[mid:]):
        keep = set().union(*some)
        b = bm.copy()
        b.faces.index_update()
        left = [f.index for f in b.faces if f.index in keep]
        bmesh.ops.delete(b, geom=[f for f in b.faces if f.index not in keep], context="FACES")
        if len(some) > 1:
            b.faces.index_update()
            new = {old: i for i, old in enumerate(left)}
            some = [{new[i] for i in g} for g in some]
        yield from _one_by_one(b, some)
    bm.free()


def solid_parts(me, diag):
    """Every loose part of the product as its own closed mesh. A single sheet (a label, a can without
    thickness) gets a thin wall, or it could not be cut into real pieces."""
    bm = bmesh.new()
    bm.from_mesh(me)
    loose = [v for v in bm.verts if not v.link_faces]
    if loose:
        bmesh.ops.delete(bm, geom=loose, context="VERTS")
    # an imported model is often split along every sharp edge or seam: close those first
    if not _closed(bm):
        bmesh.ops.remove_doubles(bm, verts=bm.verts[:], dist=diag * 2e-6)
        bmesh.ops.dissolve_degenerate(bm, edges=bm.edges[:], dist=diag * 1e-7)
    parts = []
    groups = _islands(bm)
    bm.faces.index_update()
    groups = [{f.index for f in g} for g in groups]
    for b in _one_by_one(bm, groups):
        b.normal_update()
        was = [f.normal.copy() for f in b.faces]
        bmesh.ops.recalc_face_normals(b, faces=b.faces[:])
        thin = not _closed(b)
        if not thin and b.calc_volume(signed=True) < 0:
            bmesh.ops.reverse_faces(b, faces=b.faces[:])
        b.normal_update()
        turned = [f.normal.dot(n) < 0.0 for f, n in zip(b.faces, was)]
        if any(turned):
            lay = b.faces.layers.float.new(TURN_ATTR)
            for f, t in zip(b.faces, turned):
                f[lay] = float(t)
        m = bpy.data.meshes.new("bufx_part")
        b.to_mesh(m)
        b.free()
        for mt in me.materials:
            m.materials.append(mt)
        parts.append((m, thin))
    return parts


def _surface_points(me, n, rng, weight=None):
    """n random points on the surface, spread by area (times weight(point))."""
    tris = me.loop_triangles
    me.calc_loop_triangles()
    acc, tot = [], 0.0
    for t in tris:
        w = t.area
        if weight is not None:
            w *= weight(t.center)
        tot += w
        acc.append(tot)
    if tot <= 0.0:
        return []
    import bisect
    out = []
    for _ in range(n):
        t = tris[min(bisect.bisect_left(acc, rng.random() * tot), len(tris) - 1)]
        a, b, c = (me.vertices[i].co for i in t.vertices)
        u, v = rng.random(), rng.random()
        if u + v > 1.0:
            u, v = 1.0 - u, 1.0 - v
        out.append(a + (b - a) * u + (c - a) * v)
    return out


def _spread(points, n):
    """n of the points, each as far as possible from the ones before (no two cells on one spot)."""
    if len(points) <= n:
        return points
    pick = [points[0]]
    d = [(p - pick[0]).length_squared for p in points]
    while len(pick) < n:
        i = max(range(len(points)), key=d.__getitem__)
        pick.append(points[i])
        q = points[i]
        for k, p in enumerate(points):
            e = (p - q).length_squared
            if e < d[k]:
                d[k] = e
    return pick


def make_seeds(meshes, lo, hi, count, kind, hit, rng):
    """Where the pieces are: small ones around the hit, bigger ones further away."""
    diag = (hi - lo).length
    near = int(count * ((0.55 if kind == "GLASS" else 0.66) if hit is not None else 0.0))
    far = max(count - near, 3)
    share = [max(sum(p.area for p in m.polygons), 1e-12) for m in meshes]
    tot = sum(share)

    def gather(n, weight, over):
        pts = []
        for m, s in zip(meshes, share):
            k = max(2, int(math.ceil(n * over * s / tot)))
            pts += _surface_points(m, k, rng, weight)
        rng.shuffle(pts)
        return pts

    # far pieces: loosely spread, so their sizes differ
    seeds = _spread(gather(far, None, 2.2 if kind == "GLASS" else 1.25), far)
    if near:
        sig = diag * (0.15 if kind == "GLASS" else 0.13)
        seeds += _spread(gather(near, lambda c: math.exp(-((c - hit).length / sig)), 1.7), near)
    if kind != "GLASS":
        # a solid also breaks inside, not only along its skin
        mid = (lo + hi) * 0.5
        seeds = [p.lerp(mid, rng.uniform(0.0, 0.45)) for p in seeds]
    out = []
    for p in seeds:
        p = p + Vector([rng.uniform(-1, 1) for _ in range(3)]) * diag * 0.004
        if all((p - q).length > diag * 0.004 for q in out):
            out.append(p)
    return out


def _rough_field(p, size, amount, seed):
    s = Vector((seed * 3.1, seed * 1.7, seed * 2.3))
    q = p / size
    d = even_noise(q * 5.0 + s) * 0.62 + even_noise(q * 15.0 + s) * 0.30 + even_noise(q * 38.0 + s) * 0.17 + even_noise(q * 80.0 + s) * 0.07
    return p + d * (size * amount)


def _refine(bm, step, most=9000):
    """Split long edges in the middle again and again. Every triangle is split in the same few ways, so the
    mesh stays closed; Blender's own subdivide and triangulate leaves double faces on straight edges."""
    bm.verts.index_update()
    co = [v.co.copy() for v in bm.verts]
    tris = [tuple(v.index for v in f.verts) for f in bm.faces]
    for _ in range(7):
        mid, out = {}, []

        def half(a, b):
            k = (a, b) if a < b else (b, a)
            if k not in mid:
                mid[k] = -1
                if (co[a] - co[b]).length > step:
                    mid[k] = len(co)
                    co.append((co[a] + co[b]) * 0.5)
            return mid[k]
        for a, b, c in tris:
            x, y, z = half(a, b), half(b, c), half(c, a)
            n = (x >= 0) + (y >= 0) + (z >= 0)
            if n == 0:
                out.append((a, b, c))
            elif n == 3:
                out += [(a, x, z), (x, b, y), (z, y, c), (x, y, z)]
            else:
                while (x < 0) if n == 1 else (z >= 0):      # turn it so the split edges come first
                    a, b, c, x, y, z = b, c, a, y, z, x
                out += [(a, x, c), (x, b, c)] if n == 1 else [(x, b, y), (a, x, y), (a, y, c)]
        done = len(out) == len(tris)
        tris = out
        if done or len(tris) > most:
            break
    bm.clear()
    vs = [bm.verts.new(c) for c in co]
    for t in tris:
        bm.faces.new([vs[i] for i in t])


def make_cells(seeds, lo, hi, rough, seed):
    """One closed cell per seed. Together they fill the box. With rough > 0 the walls are uneven like a
    real break; neighbours share the same unevenness, so the pieces fit back together."""
    size = (hi - lo).length
    pad = size * 0.06
    cells, flats = [], []
    for i, s in enumerate(seeds):
        b = bmesh.new()
        bmesh.ops.create_cube(b, size=1.0)
        for v in b.verts:
            v.co = Vector((lo[k] - pad if v.co[k] < 0 else hi[k] + pad for k in range(3)))
        for q in sorted((q for j, q in enumerate(seeds) if j != i), key=lambda q: (q - s).length_squared):
            d = (q - s).length
            if d * 0.5 > max((v.co - s).length for v in b.verts):
                break
            r = bmesh.ops.bisect_plane(b, geom=b.verts[:] + b.edges[:] + b.faces[:], plane_co=(q + s) * 0.5,
                                       plane_no=(q - s) / d, clear_outer=True, dist=size * 1e-7)
            cut = [g for g in r["geom_cut"] if isinstance(g, bmesh.types.BMEdge) and g.is_valid]
            if len(cut) >= 3:
                bmesh.ops.edgeloop_fill(b, edges=cut)
        # a hair-thin sliver can leave a cut open: the hull of the corners is the same cell, always closed
        bmesh.ops.remove_doubles(b, verts=b.verts[:], dist=size * 1e-6)
        co = [v.co.copy() for v in b.verts]
        b.clear()
        for c in co:
            b.verts.new(c)
        if len(co) < 4:
            b.free()
            continue
        res = bmesh.ops.convex_hull(b, input=b.verts[:])
        bmesh.ops.delete(b, geom=list({v for v in res["geom_interior"] + res["geom_unused"] if isinstance(v, bmesh.types.BMVert)}), context="VERTS")
        bmesh.ops.recalc_face_normals(b, faces=b.faces[:])
        flats.append([(f.normal.copy(), f.calc_center_median()) for f in b.faces])
        if rough > 0.0:
            _refine(b, size / 48.0)
            for v in b.verts:
                v.co = _rough_field(v.co, size, rough, seed)
        bmesh.ops.recalc_face_normals(b, faces=b.faces[:])
        cells.append(b)
    return cells, flats



# Blender 4.2 to 4.4 have no Manifold solver. Fast gives the same pieces, Exact is for what it cannot do
SOLVERS = ("MANIFOLD",) if "MANIFOLD" in bpy.types.BooleanModifier.bl_rna.properties["solver"].enum_items else ("FAST", "EXACT")


class Cutter:
    """Cuts closed meshes with closed cells in a scene of its own. Many cuts run side by side: Blender works
    on several objects at once, one after the other would take minutes on a detailed product."""
    LANES = 16

    def __init__(self, inner_mat, solver=SOLVERS[0]):
        self.inner_mat, self.solver = inner_mat, solver
        self.scene = bpy.data.scenes.new("BUFX cut")
        self.empty = bpy.data.meshes.new("bufx_empty")
        self.lanes = []
        for _ in range(self.LANES):
            cell = bpy.data.objects.new("bufx_cell", bpy.data.meshes.new("bufx_cell"))
            cell.data.materials.append(inner_mat)
            obj = bpy.data.objects.new("bufx_cut", self.empty)
            self.scene.collection.objects.link(cell)
            self.scene.collection.objects.link(obj)
            mod = obj.modifiers.new("b", "BOOLEAN")
            mod.object, mod.solver, mod.material_mode, mod.operation = cell, solver, "TRANSFER", "INTERSECT"
            mod.show_viewport = False    # Blender 5.0 crashes on a cut where both meshes are empty
            self.lanes.append((obj, cell))
        self.skin = bpy.data.objects.new("bufx_skin", self.empty)
        self.scene.collection.objects.link(self.skin)
        self.solid = self.skin.modifiers.new("t", "SOLIDIFY")
        self.scene.frame_set(1)      # a scene that was never shown has no dependency graph yet
        self.dg = self.scene.view_layers[0].depsgraph

    def _get(self, o):
        # without asking for all data layers: that would make Blender do every cut a second time (UVs and
        # colors are kept either way)
        return bpy.data.meshes.new_from_object(o.evaluated_get(self.dg))

    def thicken(self, me, thick):
        self.skin.data = me
        self.solid.thickness = thick
        self.solid.offset = -1.0
        self.solid.use_even_offset = True
        self.solid.use_quality_normals = True
        self.dg.update()
        out = self._get(self.skin)
        self.skin.data = self.empty
        # at a sharp fold (the thread of a bottle neck) the even wall shoots out as a long spike
        n = len(me.vertices)
        if len(out.vertices) >= 2 * n:
            import numpy as np
            co = np.empty(len(out.vertices) * 3, np.float32)
            out.vertices.foreach_get("co", co)
            co = co.reshape(-1, 3)
            step = co[n:2 * n] - co[:n]
            far = np.linalg.norm(step, axis=1)
            long = far > thick * 1.8
            if long.any():
                co[n:2 * n][long] = co[:n][long] + step[long] * (thick * 1.8 / far[long])[:, None]
                out.vertices.foreach_set("co", co.ravel())
                out.update()
        # mark the new inner wall
        m = len(me.polygons)
        if len(out.polygons) >= 2 * m:
            at = out.attributes.get(TURN_ATTR) or out.attributes.new(TURN_ATTR, "FLOAT", "FACE")
            val = [0.0] * len(out.polygons)
            at.data.foreach_get("value", val)
            val[m:2 * m] = [2.0] * m
            at.data.foreach_set("value", val)
        return out

    def cut(self, me, cells):
        """The part of me inside every cell (bmesh), in the same order. A detailed product is first cut into
        blocks that are a little larger than a handful of cells: the cells give the same pieces, much faster."""
        if len(cells) < 12 or len(me.polygons) < 3000:
            return self._cut(me, cells)
        boxes = [_bounds([v.co for v in c.verts]) for c in cells]
        mids = [(a + b) * 0.5 for a, b in boxes]
        groups, todo = [], [list(range(len(cells)))]
        while todo:
            g = todo.pop()
            if len(g) <= 6:
                groups.append(g)
                continue
            lo, hi = _bounds([mids[i] for i in g])
            k = max(range(3), key=lambda k: hi[k] - lo[k])
            g.sort(key=lambda i: mids[i][k])
            todo += [g[:len(g) // 2], g[len(g) // 2:]]
        blocks = []
        for g in groups:
            lo = Vector((min(boxes[i][0][k] for i in g) for k in range(3)))
            hi = Vector((max(boxes[i][1][k] for i in g) for k in range(3)))
            pad = (hi - lo) * 0.01
            b = bmesh.new()
            bmesh.ops.create_cube(b, size=1.0)
            for v in b.verts:
                v.co = Vector((lo[k] - pad[k] if v.co[k] < 0 else hi[k] + pad[k] for k in range(3)))
            blocks.append(b)
        out = [None] * len(cells)
        for g, b, part in zip(groups, blocks, self._cut(me, blocks)):
            for i, m in zip(g, self._cut(part, [cells[i] for i in g])):
                out[i] = m
            bpy.data.meshes.remove(part)
            b.free()
        return out

    def _cut(self, me, cells):
        out = []
        for i in range(0, len(cells), self.LANES):
            batch = cells[i:i + self.LANES]
            for (obj, cell), bm in zip(self.lanes, batch):
                bm.to_mesh(cell.data)
                a = cell.data.attributes.get(INNER_ATTR) or cell.data.attributes.new(INNER_ATTR, "FLOAT", "FACE")
                a.data.foreach_set("value", [1.0] * len(cell.data.polygons))
                cell.data.update()
                full = len(cell.data.polygons) > 0
                obj.data = me if full else self.empty
                obj.modifiers["b"].show_viewport = full and len(me.polygons) > 0
            for obj, _cell in self.lanes[len(batch):]:
                obj.data = self.empty
                obj.modifiers["b"].show_viewport = False
            self.dg.update()
            out += [self._get(obj) for obj, _c in self.lanes[:len(batch)]]
            if self.solver == "FAST":
                for m in out[-len(batch):]:
                    self._inner_slot(m)
        for obj, _c in self.lanes:
            obj.data = self.empty
            obj.modifiers["b"].show_viewport = False
        return out

    def _inner_slot(self, me):
        """This solver does not hand on the material of the cell."""
        at = me.attributes.get(INNER_ATTR)
        if at is None or not len(me.polygons):
            return
        val = [0.0] * len(me.polygons)
        at.data.foreach_get("value", val)
        idx = [0] * len(me.polygons)
        me.polygons.foreach_get("material_index", idx)
        if not me.materials:
            me.materials.append(None)
        if self.inner_mat is not None and self.inner_mat.name not in me.materials:
            me.materials.append(self.inner_mat)
        k = me.materials.find(self.inner_mat.name) if self.inner_mat is not None else 0
        me.polygons.foreach_set("material_index", [k if v > 0.5 else i for v, i in zip(val, idx)])

    def close(self):
        ds = [c.data for _o, c in self.lanes] + [self.empty]
        for o in [x for pair in self.lanes for x in pair] + [self.skin]:
            bpy.data.objects.remove(o)
        for d in ds:
            bpy.data.meshes.remove(d)
        bpy.data.scenes.remove(self.scene)


def _plane_cut(me, planes):
    """Second way for a part that is no clean solid: cut it plane by plane and close every cut. A ring
    shaped cut (the wall of a bottle) is filled as a ring, not as a full disc."""
    bm = bmesh.new()
    bm.from_mesh(me)
    lay = bm.faces.layers.float.get(INNER_ATTR) or bm.faces.layers.float.new(INNER_ATTR)
    idx = len(me.materials)
    done = []
    for n, c in planes:
        if any(n.dot(a) > 0.99999 and abs((c - b).dot(n)) < 1e-6 for a, b in done):
            continue
        done.append((n, c))
        if not bm.verts:
            break
        r = bmesh.ops.bisect_plane(bm, geom=bm.verts[:] + bm.edges[:] + bm.faces[:], plane_co=c, plane_no=n, clear_outer=True)
        cut = [g for g in r["geom_cut"] if isinstance(g, bmesh.types.BMEdge) and g.is_valid and len(g.link_faces) == 1]
        if len(cut) < 3:
            continue
        res = bmesh.ops.triangle_fill(bm, edges=cut, use_beauty=True, use_dissolve=False, normal=n)
        for g in res["geom"]:
            if isinstance(g, bmesh.types.BMFace):
                g[lay] = 1.0
                g.material_index = idx
                g.smooth = False
    out = bpy.data.meshes.new("bufx_piece")
    bm.to_mesh(out)
    bm.free()
    return out



def _pieces(cutter, me, cells, hits):
    got, vol = [], 0.0
    for i, r in zip(hits, cutter.cut(me, [cells[i] for i in hits])):
        b = bmesh.new()
        b.from_mesh(r)
        vol += b.calc_volume() if b.faces else 0.0
        got.append((i, b, r.materials[:]))
        bpy.data.meshes.remove(r)
    return got, vol


def _torn(bm):
    return any(len(e.link_faces) % 2 for e in bm.edges)


def _touching(cutter, on):
    """Exact with or without its slow way for meshes that touch themselves"""
    for o, _cell in cutter.lanes:
        o.modifiers["b"].use_self = on


def _clean(slow, cells):
    """Cells whose uneven walls touch themselves, each made one clean solid. Exact leaves such a cell out."""
    lo, hi = zip(*(_bounds([v.co for v in c.verts]) for c in cells))
    lo, hi = Vector((min(p[k] for p in lo) for k in range(3))), Vector((max(p[k] for p in hi) for k in range(3)))
    b = bmesh.new()
    bmesh.ops.create_cube(b, size=1.0)
    for v in b.verts:
        v.co = (lo + hi) * 0.5 + v.co * ((hi - lo).length * 2.0)
    box = bpy.data.meshes.new("bufx_box")
    b.to_mesh(box)
    b.free()
    _touching(slow, True)
    out = [b for _i, b, _m in _pieces(slow, box, cells, range(len(cells)))[0]]
    _touching(slow, False)
    bpy.data.meshes.remove(box)
    for b in out:
        bmesh.ops.triangulate(b, faces=b.faces[:])
        for f in b.faces:
            f.material_index = 0
    return out


def _agreed(me, cells, hits, first, inner_mat, volume):
    """Blender 4: now and then a single Fast cut goes wrong, the piece is torn, far too big or missing. Exact does not,
    but leaves out the cells that touch themselves. Those are cleaned and cut again, and if all pieces together still do not
    fill the product, all those the two ways did not agree on. A torn piece counts as missing, its volume says nothing."""
    def size(b):
        return b.calc_volume() if b.faces and not _torn(b) else 0.0

    speck = volume * 2e-5
    exact = Cutter(inner_mat, "EXACT")
    try:
        got = _pieces(exact, me, cells, hits)[0]
        vol = [size(b) for _i, b, _m in got]
        doubt = [n for n in range(len(got)) if abs(vol[n] - size(first[n][1])) > max(0.01 * vol[n], speck)]
        empty = [n for n in range(len(got)) if vol[n] <= speck]
        for todo in (empty, [n for n in doubt if n not in empty]):
            if not todo or abs(sum(vol) - volume) <= volume * 0.001:
                continue
            clean = _clean(exact, [cells[hits[n]] for n in todo])
            for n, (_i, b, m) in zip(todo, _pieces(exact, me, clean, range(len(clean)))[0]):
                got[n][1].free()
                got[n], vol[n] = (hits[n], b, m), size(b)
            for b in clean:
                b.free()
        empty = [n for n in empty if vol[n] <= speck]
        if empty and sum(vol) < volume * 0.999:      # left out again: the Fast one if it fills the gap, else the slow way, which is always right
            if abs(sum(vol) + sum(size(first[n][1]) for n in empty) - volume) <= volume * 0.001:
                new = [first[n] for n in empty]
                for n in empty:
                    first[n] = got[n]
            else:
                _touching(exact, True)
                new = _pieces(exact, me, cells, [hits[n] for n in empty])[0]
                for n in empty:
                    got[n][1].free()
            for n, piece in zip(empty, new):
                got[n], vol[n] = piece, size(piece[1])
    finally:
        exact.close()
    for _i, b, _m in first:
        b.free()
    return got, sum(vol)


def cut_parts(parts, cells, flats, inner_mat, diag, thick):
    """[(cell index, bmesh)] for every closed piece of every part."""
    cutter = Cutter(inner_mat)
    boxes = [_bounds([v.co for v in c.verts]) for c in cells]
    mids = None
    out = []
    try:
        for me, thin in parts:
            if thin:
                t = cutter.thicken(me, thick)
                b = bmesh.new()
                b.from_mesh(t)
                if _closed(b):
                    bpy.data.meshes.remove(me)
                    me = t
                else:
                    bpy.data.meshes.remove(t)
                b.free()
            vs = [v.co for v in me.vertices]
            if not vs:
                bpy.data.meshes.remove(me)
                continue
            plo, phi = _bounds(vs)
            b = bmesh.new()
            b.from_mesh(me)
            volume = abs(b.calc_volume()) if _closed(b) else 0.0
            b.free()
            hits = [i for i, (clo, chi) in enumerate(boxes)
                    if all(clo[k] <= phi[k] and chi[k] >= plo[k] for k in range(3))]
            # a part far smaller than the product (a screw, a pearl) stays whole
            if (phi - plo).length < diag * 0.05:
                c = (plo + phi) * 0.5
                b = bmesh.new()
                b.from_mesh(me)
                ms = me.materials[:]
                bpy.data.meshes.remove(me)
                if mids is None:
                    mids = [sum((v.co for v in q.verts), Vector()) / len(q.verts) for q in cells]
                out.append((min(range(len(cells)), key=lambda i: (mids[i] - c).length), b, ms))
                continue
            got, vol = _pieces(cutter, me, cells, hits)
            off_by = 0.02
            if cutter.solver == "FAST" and (abs(vol - volume) > volume * 0.001 or any(_torn(b) for _i, b, _m in got)):
                got, vol = _agreed(me, cells, hits, got, inner_mat, volume)
                off_by = 0.005
            if volume <= 0.0 or abs(vol - volume) > volume * off_by:
                for _i, b, _m in got:
                    b.free()
                got = []
                for i in hits:
                    r = _plane_cut(me, flats[i])
                    b = bmesh.new()
                    b.from_mesh(r)
                    got.append((i, b, me.materials[:] + [inner_mat]))
                    bpy.data.meshes.remove(r)
            for i, b, ms in got:
                if not b.faces:
                    b.free()
                    continue
                out.append((i, b, ms))
            bpy.data.meshes.remove(me)
    finally:
        cutter.close()
    return out


class Piece:
    __slots__ = ("thin", "obj", "cell", "bm", "mats", "center", "volume", "body", "lo", "hi", "open")


def loose_pieces(cut, obj_index, diag):
    """A cell can hold two separate bits (the front and the back wall of a bottle): each is its own piece."""
    out = []
    for cell, bm, mats in cut:
        groups = _islands(bm)
        bms = [bm]
        if len(groups) > 1:
            bms = []
            bm.faces.index_update()
            for g in groups:
                keep = {f.index for f in g}
                b = bm.copy()
                b.faces.ensure_lookup_table()
                bmesh.ops.delete(b, geom=[f for f in b.faces if f.index not in keep], context="FACES")
                bms.append(b)
            bm.free()
        for b in bms:
            if len(b.verts) < 4:
                b.free()
                continue
            p = Piece()
            p.obj, p.cell, p.bm, p.mats = obj_index, cell, b, mats
            # a skin (label, coat of colour, foil): hardly any volume for its surface
            p.thin = abs(b.calc_volume()) < 0.006 * diag * sum(f.calc_area() for f in b.faces) * 0.5
            p.lo, p.hi = _bounds([v.co for v in b.verts])
            p.volume = abs(b.calc_volume())
            p.center = (p.lo + p.hi) * 0.5
            p.body = -1
            out.append(p)
    return out


def _touch(a, b, gap):
    if any(a.lo[k] - gap > b.hi[k] or b.lo[k] - gap > a.hi[k] for k in range(3)):
        return False
    from mathutils.bvhtree import BVHTree
    small, big = (a, b) if len(a.bm.verts) <= len(b.bm.verts) else (b, a)
    tree = BVHTree.FromBMesh(big.bm)
    vs = small.bm.verts[:]
    step = max(1, len(vs) // 400)
    return any(tree.find_nearest(v.co, gap)[0] is not None for v in vs[::step])


def make_bodies(pieces, diag):
    """Pieces of one cell that touch (glass, its label, a thin coat) stay together as one body."""
    by_cell = {}
    for i, p in enumerate(pieces):
        by_cell.setdefault(p.cell, []).append(i)
    n = 0
    big = max((p.volume for p in pieces), default=0.0)
    for ids in by_cell.values():
        root = {i: i for i in ids}

        def find(i):
            while root[i] != i:
                i = root[i]
            return i
        for x, i in enumerate(ids):
            for j in ids[x + 1:]:
                if find(i) != find(j) and _touch(pieces[i], pieces[j], diag * (0.012 if pieces[i].obj != pieces[j].obj and (pieces[i].thin or pieces[j].thin) else 0.002)):
                    root[find(j)] = find(i)
        # a crumb with nearly no volume rides on its nearest neighbour
        for i in ids:
            if pieces[i].volume < big * 1e-5 and len(ids) > 1 and all(find(i) != find(j) for j in ids if j != i):
                j = min((j for j in ids if j != i), key=lambda j: (pieces[j].center - pieces[i].center).length)
                root[find(i)] = find(j)
        names = {}
        for i in ids:
            r = find(i)
            if r not in names:
                names[r] = n
                n += 1
            pieces[i].body = names[r]
    return n


class Blow:
    """What happens at the moment of the hit. Speeds are in product sizes per second."""

    def __init__(self, point=None, direction=(0, 1, 0), force=1.0, spread=1.0, gravity=1.0, radius=0.0, burst=False, floor=None,
                 mess=0.5, seed=0, seconds=3.0):
        self.point, self.direction, self.force, self.spread = point, Vector(direction).normalized(), force, spread
        self.gravity, self.radius, self.burst, self.floor = gravity, radius, burst, floor
        self.mess, self.seed, self.seconds = mess, seed, seconds
        self.fly, self.solid = None, []      # a thrown object, and meshes that hold still


def simulate(pieces, n_bodies, lo, hi, blow):
    """Real physics in a scene of its own, thrown away afterwards. Returns (samples, rest centres, places, turns)."""
    diag = (hi - lo).length
    S = SIM_SIZE / diag
    rng = random.Random(blow.seed * 131 + 7)
    origin = Vector(((lo.x + hi.x) * 0.5, (lo.y + hi.y) * 0.5, blow.floor if blow.floor is not None else lo.z))
    steps = int(blow.seconds * SIM_RATE)
    sc = bpy.data.scenes.new("BUFX physics")
    col = bpy.data.collections.new("BUFX physics")
    junk = [col]
    obs, rest, still = [], [], []
    try:
        sc.render.fps, sc.render.fps_base = SIM_RATE, 1.0
        sc.gravity = (0.0, 0.0, -9.81 * blow.gravity)
        with bpy.context.temp_override(scene=sc):
            bpy.ops.rigidbody.world_add()
        w = sc.rigidbody_world
        w.collection = col
        w.substeps_per_frame = 4
        w.solver_iterations = 20
        w.use_split_impulse = True
        groups = [[] for _ in range(n_bodies)]
        for p in pieces:
            groups[p.body].append(p)
        size = Vector(hi - lo)
        for k, g in enumerate(groups):
            blo = Vector((min(p.lo[i] for p in g) for i in range(3)))
            bhi = Vector((max(p.hi[i] for p in g) for i in range(3)))
            hull = bmesh.new()
            for p in g:
                for q in _outer(p.bm):
                    hull.verts.new(q)
            try:
                r = bmesh.ops.convex_hull(hull, input=hull.verts[:])
                bmesh.ops.delete(hull, geom=list({v for v in r["geom_interior"] + r["geom_unused"] if isinstance(v, bmesh.types.BMVert)}), context="VERTS")
            except Exception:
                pass
            c = sum((v.co for v in hull.verts), Vector()) / max(len(hull.verts), 1)
            for v in hull.verts:
                v.co = (v.co - c) * S * 0.985      # a hair smaller, so neighbours do not start out overlapping
            me = bpy.data.meshes.new("bufx_body")
            hull.to_mesh(me)
            hull.free()
            o = bpy.data.objects.new("bufx_body", me)
            junk.append(o)
            sc.collection.objects.link(o)
            col.objects.link(o)
            rest.append(c)
            obs.append(o)
            rb = o.rigid_body
            rb.collision_shape = "CONVEX_HULL"
            rb.use_margin, rb.collision_margin = True, 0.0
            rb.friction, rb.restitution = 0.75, 0.12
            rb.linear_damping, rb.angular_damping = 0.03, 0.12
            vol = sum(p.volume for p in g) / max(diag ** 3, 1e-18)
            rb.mass = min(max(vol * 400.0, 0.03), 4.0)
            place = (c - origin) * S
            dist = (c - blow.point).length / diag if blow.point is not None else 0.0
            fixed = blow.radius > 0.0 and (c - blow.point).length > blow.radius
            still.append(fixed)
            o.rotation_mode = "QUATERNION"
            if fixed:
                rb.type = "PASSIVE"
                o.location = place
                continue
            jit = Vector((rng.uniform(-1, 1), rng.uniform(-1, 1), rng.uniform(-0.6, 1.0))) * blow.mess
            push = 1
            thrown = blow.fly is not None and k in blow.fly["bodies"]
            if thrown:
                v = blow.fly["vel"] / diag + (jit * 0.5 * blow.force if len(blow.fly["bodies"]) > 1 else Vector((0, 0, 0)))
                wait = 0
            elif blow.burst:
                away = c - blow.point
                away = away.normalized() if away.length > diag * 1e-4 else Vector((0, 0, 1))
                v = (away + jit * 0.45 + Vector((0, 0, 0.18))) * (1.9 * blow.force * rng.uniform(0.55, 1.35))
                wait = 1
            else:
                near = math.exp(-dist / 0.16)
                away = c - blow.point
                away = away - blow.direction * away.dot(blow.direction)
                away = away.normalized() if away.length > diag * 1e-4 else Vector((0, 0, 0))
                v = blow.direction * (2.6 * near) + away * (1.5 * near + 0.16) * blow.spread + jit * (0.9 * near + 0.10)
                v = v * (blow.force * rng.uniform(0.7, 1.3))
                wait = 1 + int(dist * 0.10 * SIM_RATE)
            v = v * SIM_SIZE
            turn = Vector((rng.gauss(0, 1), rng.gauss(0, 1), rng.gauss(0, 1))) * (blow.mess * (2.0 + 1.2 * v.length))
            if thrown and len(blow.fly["bodies"]) == 1:
                turn = blow.fly["spin"].copy()
                rb.mass = 6.0
                if not blow.solid:
                    # it smashes through: loses speed, but nothing that breaks can throw it back
                    v = v * 0.6
                    push = min(max(int(0.3 * SIM_SIZE / max(v.length, 1e-6) * SIM_RATE / 2), 1), 12)
            dt = 2.0 / SIM_RATE
            f0 = 1 + wait
            axis = turn.normalized() if turn.length else Vector((0, 0, 1))
            o.location = place
            if f0 > 2:
                o.keyframe_insert("location", frame=1)
                o.keyframe_insert("rotation_quaternion", frame=1)
            o.keyframe_insert("location", frame=f0)
            o.keyframe_insert("rotation_quaternion", frame=f0)
            for i in range(1, push + 1):
                o.location = place + v * dt * i
                o.rotation_quaternion = Quaternion(axis, turn.length * dt * i)
                o.keyframe_insert("location", frame=f0 + 2 * i)
                o.keyframe_insert("rotation_quaternion", frame=f0 + 2 * i)
            for fc in _fcurves(o):
                if fc.data_path in ("location", "rotation_quaternion"):
                    for kp in fc.keyframe_points:
                        kp.interpolation = "LINEAR"
            rb.kinematic = True
            rb.keyframe_insert("kinematic", frame=1)
            rb.keyframe_insert("kinematic", frame=f0 + 2 * push)
            rb.kinematic = False
            rb.keyframe_insert("kinematic", frame=f0 + 2 * push + 1)
        for m in blow.solid:
            me = m.copy()
            me.transform(Matrix.Scale(S, 4) @ Matrix.Translation(-origin))
            o = bpy.data.objects.new("bufx_solid", me)
            junk.append(o)
            sc.collection.objects.link(o)
            col.objects.link(o)
            o.rigid_body.type = "PASSIVE"
            o.rigid_body.collision_shape = "MESH"
            o.rigid_body.friction = 0.7
        if blow.floor is not None:
            me = bpy.data.meshes.new("bufx_floor")
            q = 60.0
            me.from_pydata([(-q, -q, -1), (q, -q, -1), (q, q, -1), (-q, q, -1), (-q, -q, 1), (q, -q, 1), (q, q, 1), (-q, q, 1)], [],
                           [(3, 2, 1, 0), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7)])
            fl = bpy.data.objects.new("bufx_floor", me)
            fl.location.z = -1.0      # a box shape sits around the object's origin: its top is the floor
            junk.append(fl)
            sc.collection.objects.link(fl)
            col.objects.link(fl)
            fl.rigid_body.type = "PASSIVE"
            fl.rigid_body.collision_shape = "BOX"
            fl.rigid_body.use_margin, fl.rigid_body.collision_margin = True, 0.0
            fl.rigid_body.friction = 0.8
        sc.frame_start, sc.frame_end = 1, steps + 1
        w.point_cache.frame_start, w.point_cache.frame_end = 1, steps + 1
        vl = sc.view_layers[0]
        calm = 0
        places = [[] for _ in obs]
        turns = [[] for _ in obs]
        for f in range(1, steps + 2):
            sc.frame_set(f)
            dg = vl.depsgraph
            for k, o in enumerate(obs):
                m = o.evaluated_get(dg).matrix_world
                places[k].append(m.translation / S + origin)
                q = m.to_quaternion()
                if turns[k] and turns[k][-1].dot(q) < 0:
                    q.negate()
                turns[k].append(q)
            # nothing moves any more: the rest of the time is the same picture
            if f > SIM_RATE * 0.5:
                calm = calm + 1 if all((p[-1] - p[-2]).length < diag * 2e-5 for p in places) else 0
                if calm > SIM_RATE * 0.15:
                    break
        for k in range(len(obs)):          # the first sample is the untouched product, to the last digit
            places[k][0], turns[k][0] = rest[k].copy(), Quaternion()
            if still[k]:
                places[k] = [rest[k].copy()] * len(places[k])
                turns[k] = [Quaternion()] * len(turns[k])
    finally:
        for o in junk[1:]:
            d = o.data
            act = o.animation_data.action if o.animation_data else None
            bpy.data.objects.remove(o)
            bpy.data.meshes.remove(d)
            if act is not None:
                bpy.data.actions.remove(act)
        bpy.data.scenes.remove(sc)
        bpy.data.collections.remove(col)
    if blow.floor is not None:
        _on_floor(pieces, rest, places, turns, still, blow.floor)
        if blow.gravity > 0.0:
            _come_to_rest(places, turns, diag)
    return len(places[0]), rest, places, turns


def _outer(bm, n=56):
    """The points of a piece that stick out furthest in n directions: enough for its collision shape."""
    import numpy as np
    co = np.array([v.co[:] for v in bm.verts])
    if len(co) > n:
        i = np.arange(n) + 0.5
        z, a = 1 - 2 * i / n, i * 2.399963
        d = np.stack([np.cos(a) * np.sqrt(1 - z * z), np.sin(a) * np.sqrt(1 - z * z), z])
        co = co[np.unique(np.argmax((co - co.mean(axis=0)) @ d, axis=0))]
    return [tuple(c) for c in co]


def _come_to_rest(places, turns, diag):
    """Bullet has no rolling friction: a round piece rolls away for ever. Once a piece only rolls or slides,
    its own path is run slower and slower until it lies still."""
    last, ends = len(places[0]) - 1, []
    for k, ps in enumerate(places):
        z, s = ps[-1].z, last
        while s > 0 and abs(ps[s - 1].z - z) < diag * 0.012:
            s -= 1
        n = min(int(0.9 * SIM_RATE), (last - s) * 2)
        if s == 0 or n < 4:
            ends.append(s)
            continue
        p0, q0 = list(ps), list(turns[k])
        for i in range(s + 1, last + 1):
            u = min((i - s) / n, 1.0)
            at = s + n * (u - u * u * 0.5)
            a, f = int(at), at - int(at)
            b = min(a + 1, last)
            ps[i] = p0[a].lerp(p0[b], f)
            turns[k][i] = q0[a].slerp(q0[b], f)
        ends.append(min(s + n, last))
    end = max(ends + [2])
    for k in range(len(places)):
        del places[k][end + 1:], turns[k][end + 1:]


def _on_floor(pieces, rest, places, turns, still, floor):
    """Bullet lets things sink in a little. Lift every body so its real lowest point is never under the floor."""
    import numpy as np
    pts = [[] for _ in rest]
    for p in pieces:
        co = np.array([v.co[:] for v in p.bm.verts])
        pts[p.body].append(co)
    for k, c in enumerate(rest):
        if still[k] or not pts[k]:
            continue
        _lift(np.concatenate(pts[k]) - np.array(c[:]), places[k], turns[k], floor)


def _lift(co, places, turns, floor):
    """co: the points of one body around its middle. No sample may have one of them under the floor."""
    import numpy as np
    q = np.array([t[:] for t in turns])
    w, x, y, z = q[:, 0:1], q[:, 1:2], q[:, 2:3], q[:, 3:4]
    # third row of the turn matrix: the height of every point
    row = np.concatenate([2 * (x * z - w * y), 2 * (y * z + w * x), 1 - 2 * (x * x + y * y)], axis=1)
    low = np.concatenate([(row[i:i + 32] @ co.T).min(axis=1) for i in range(0, len(row), 32)]) + np.array([p.z for p in places])
    up = np.maximum(floor - low, 0.0)
    for s in range(1, len(up)):
        if up[s] > 0.0:
            places[s].z += float(up[s])


def _fcurves(o):
    ad = o.animation_data
    if ad is None or ad.action is None:
        return []
    act = ad.action
    if hasattr(act, "layers") and act.layers:
        out = []
        for la in act.layers:
            for st in la.strips:
                for bag in st.channelbags:
                    out += list(bag.fcurves)
        return out
    return list(getattr(act, "fcurves", []))


PLACED = {"TEX_NOISE", "TEX_VORONOI", "TEX_WAVE", "TEX_MAGIC", "TEX_GRADIENT", "TEX_CHECKER", "TEX_BRICK", "TEX_WHITE_NOISE", "TEX_GABOR"}


def _placed(tree, seen=None):
    """Does this node tree use Generated or Object coordinates? They would change once the product is in pieces."""
    seen = seen if seen is not None else set()
    if tree is None or tree.name in seen:
        return False
    seen.add(tree.name)
    for n in tree.nodes:
        if n.type == "TEX_COORD" and (n.outputs["Generated"].is_linked or (n.outputs["Object"].is_linked and n.object is None)):
            return True
        if n.type in PLACED and "Vector" in n.inputs and not n.inputs["Vector"].is_linked:
            return True
        if n.type == "GROUP" and _placed(n.node_tree, seen):
            return True
    return False


def _pin(tree, done):
    """The same tree, reading the place each point had in the whole product."""
    def attr(name):
        n = tree.nodes.new("ShaderNodeAttribute")
        n.attribute_type, n.attribute_name = "GEOMETRY", name
        return n.outputs["Vector"]
    for n in list(tree.nodes):
        if n.type == "TEX_COORD":
            for out, name in (("Generated", "bufx_gen"), ("Object", "bufx_obj")):
                if out == "Object" and n.object is not None:
                    continue
                for ln in list(n.outputs[out].links):
                    tree.links.new(attr(name), ln.to_socket)
        elif n.type in PLACED and "Vector" in n.inputs and not n.inputs["Vector"].is_linked:
            tree.links.new(attr("bufx_gen"), n.inputs["Vector"])
        elif n.type == "GROUP" and _placed(n.node_tree):
            if n.node_tree.name not in done:
                c = n.node_tree.copy()
                c["bufx_generated"] = "inside"
                done[n.node_tree.name] = c
                _pin(c, done)
            n.node_tree = done[n.node_tree.name]


def pin_materials(me, obj):
    """me: the pieces in the object's own space, still whole. Textures keep sitting where they were."""
    slots = [s.material for s in obj.material_slots]
    todo = {}
    for i in {p.material_index for p in me.polygons}:
        m = slots[i] if i < len(slots) else (me.materials[i] if i < len(me.materials) else None)
        if m is not None and m.use_nodes and _placed(m.node_tree):
            todo[i] = m
    if not todo:
        return
    import numpy as np
    co = np.empty(len(me.vertices) * 3, dtype=np.float32)
    me.vertices.foreach_get("co", co)
    me.attributes.new("bufx_obj", "FLOAT_VECTOR", "POINT").data.foreach_set("vector", co)
    src = obj.data
    loc, size = np.array(src.texspace_location[:]), np.array([max(abs(c), 1e-9) for c in src.texspace_size])
    gen = ((co.reshape(-1, 3) - loc) / (2.0 * size) + 0.5).astype(np.float32)
    me.attributes.new("bufx_gen", "FLOAT_VECTOR", "POINT").data.foreach_set("vector", gen.ravel())
    idx = np.empty(len(me.polygons), dtype=np.int32)
    me.polygons.foreach_get("material_index", idx)
    out = idx.copy()
    # new slots after the old ones: a slot that belongs to the object would win over the mesh
    while len(me.materials) < len(slots):
        me.materials.append(None)
    for i, m in todo.items():
        c = m.copy()
        c.name = f"{m.name} (pieces)"
        c["bufx_generated"] = "inside"
        _pin(c.node_tree, {})
        out[idx == i] = len(me.materials)
        me.materials.append(c)
    me.polygons.foreach_set("material_index", out)



SHADE_ATTR = "bufx_shade"


def _hand_over(me):
    """Blender 4.2: how this mesh is shaded, on every corner, for the tree."""
    import numpy as np
    v = np.empty(len(me.loops) * 3, np.float32)
    me.corner_normals.foreach_get("vector", v)
    a = me.attributes.get(SHADE_ATTR) or me.attributes.new(SHADE_ATTR, "FLOAT_VECTOR", "CORNER")
    a.data.foreach_set("vector", v)


def _keep_shading(me):
    """Blender 4.2: the directions the tree worked out become the normals of the mesh."""
    a = me.attributes.get(SHADE_ATTR)
    if a is None:
        return
    import numpy as np
    v = np.empty(len(me.loops) * 3, np.float32)
    a.data.foreach_get("vector", v)
    me.attributes.remove(a)
    me.polygons.foreach_set("use_smooth", [True] * len(me.polygons))
    me.normals_split_custom_set(v.reshape(-1, 3))


def _normal_tree():
    """Puts the shading of the untouched product back on the outer faces, so nothing shows until it breaks."""
    from . import nodes
    name = "BUFX keep shading"
    t = bpy.data.node_groups.get(name)
    if t is not None:
        return t
    t = bpy.data.node_groups.new(name, "GeometryNodeTree")
    t.interface.new_socket("Geometry", in_out="OUTPUT", socket_type="NodeSocketGeometry")
    t.interface.new_socket("Geometry", in_out="INPUT", socket_type="NodeSocketGeometry")
    t.interface.new_socket("Source", in_out="INPUT", socket_type="NodeSocketObject")
    b = nodes.Builder(t)
    gin, gout = b.node("NodeGroupInput"), b.node("NodeGroupOutput")
    oi = b.node("GeometryNodeObjectInfo", transform_space="ORIGINAL")
    b.put(oi, "Object", gin.outputs["Source"])
    corner = b.node("GeometryNodeFieldOnDomain", data_type="FLOAT_VECTOR", domain="CORNER")
    b.put(corner, "Value", b.position())
    face = b.node("GeometryNodeFieldOnDomain", data_type="FLOAT_VECTOR", domain="FACE")
    b.put(face, "Value", b.position())
    at = b.vadd(b.vscale(b.out(corner, "Value"), 0.97), b.vscale(b.out(face, "Value"), 0.03))
    s = b.node("GeometryNodeSampleNearestSurface", data_type="FLOAT_VECTOR")
    b.put(s, "Mesh", b.out(oi, "Geometry"))
    if nodes.has("GeometryNodeSetMeshNormal"):
        shown = b.out(b.node("GeometryNodeInputNormal"), "Normal")
    else:       # the Normal node is flat on corners there: _hand_over wrote down how both meshes are shaded
        shown = b.node("GeometryNodeInputNamedAttribute", data_type="FLOAT_VECTOR")
        b.put(shown, "Name", SHADE_ATTR)
        shown = b.out(shown, "Attribute")
    b.put(s, "Value", shown)
    b.put(s, "Sample Position", at)
    own = b.node("GeometryNodeInputNormal")
    if "True Normal" in own.outputs:
        own = b.out(own, "True Normal")
    else:
        flat = b.node("GeometryNodeFieldOnDomain", data_type="FLOAT_VECTOR", domain="FACE")
        b.put(flat, "Value", own.outputs[0])
        own = flat.outputs[0]
    want = b.normalize(b.out(s, "Value"))
    inner = b.node("GeometryNodeInputNamedAttribute", data_type="FLOAT")
    b.put(inner, "Name", INNER_ATTR)
    outer = b.bool_and(b.lt(b.out(inner, "Attribute"), 0.5), b.compare("GREATER_THAN", b.dot(own, want), 0.35))
    drop = b.compare("GREATER_THAN", b.out(inner, "Attribute"), 1.5)
    shade = b.switch("VECTOR", drop, b.switch("VECTOR", outer, own, want), shown)
    if nodes.has("GeometryNodeSetMeshNormal"):
        n = b.node("GeometryNodeSetMeshNormal", mode="TANGENT_SPACE", domain="CORNER")
        b.put(n, "Mesh", gin.outputs["Geometry"])
        b.put(n, "Custom Normal", shade)
    else:       # handed on, join_pieces puts it on the mesh
        n = b.node("GeometryNodeStoreNamedAttribute", data_type="FLOAT_VECTOR", domain="CORNER")
        b.put(n, "Geometry", gin.outputs["Geometry"])
        b.put(n, "Name", SHADE_ATTR)
        b.put(n, "Value", shade)
    t.links.new(n.outputs[0], gout.inputs[0])
    return t


def _turn_back(bm, open_):
    """Glass and drinks that are inside out in the model bend the light their own way: it stays like that.
    open_: a bottle that is one sheet in the model loses the inner wall it got for the cut, which would bend
    the light once more."""
    lay = bm.faces.layers.float.get(TURN_ATTR)
    if lay is None:
        return
    cut = bm.faces.layers.float.get(INNER_ATTR)
    skin = [f for f in bm.faces if (cut is None or f[cut] < 0.5) and f[lay] < 1.5]
    turned = [f for f in skin if f[lay] > 0.5]
    if turned:
        bmesh.ops.reverse_faces(bm, faces=bm.faces[:] if len(turned) > 0.9 * len(skin) else turned)
    if open_ and skin:
        bmesh.ops.delete(bm, geom=[f for f in bm.faces if f[lay] > 1.5 and (cut is None or f[cut] < 0.5)], context="FACES")


def join_pieces(pieces, source, name):
    """All pieces of one object in one mesh (world space), each face marked with its body."""
    from . import nodes  # noqa: F401
    mats, out = source.materials[:], bmesh.new()      # same slots as the product, new ones after them
    lay = out.verts.layers.int.new(PIECE_ATTR)
    if any(p.bm.verts.layers.float_vector.get(FULL_ATTR) is not None for p in pieces):
        out.verts.layers.float_vector.new(FULL_ATTR)
    tmp = bpy.data.meshes.new("bufx_tmp")
    for p in pieces:
        idx = []
        for m in p.mats:
            if m not in mats:
                mats.append(m)
            idx.append(mats.index(m))
        for f in p.bm.faces:
            f.material_index = idx[f.material_index] if f.material_index < len(idx) else (idx[-1] if idx else 0)
        _turn_back(p.bm, getattr(p, "open", False))
        p.bm.to_mesh(tmp)
        n = len(out.verts)
        out.from_mesh(tmp)
        out.verts.ensure_lookup_table()
        for v in out.verts[n:]:
            v[lay] = p.body
    bpy.data.meshes.remove(tmp)
    me = bpy.data.meshes.new(name)
    out.to_mesh(me)
    out.free()
    for m in mats:
        me.materials.append(m)
    # shading, in a scene of its own
    sc = bpy.data.scenes.new("BUFX shade")
    old = not nodes.has("GeometryNodeSetMeshNormal")
    if old:
        source = source.copy()
        _hand_over(source)
        _hand_over(me)
    so = bpy.data.objects.new("bufx_src", source)
    ob = bpy.data.objects.new("bufx_dst", me)
    sc.collection.objects.link(so)
    sc.collection.objects.link(ob)
    mod = ob.modifiers.new("n", "NODES")
    mod.node_group = _normal_tree()
    from . import set_input
    set_input(mod, "Source", so)
    sc.frame_set(1)
    dg = sc.view_layers[0].depsgraph
    dg.update()
    res = bpy.data.meshes.new_from_object(ob.evaluated_get(dg))
    _keep_shading(res)
    bpy.data.objects.remove(ob)
    bpy.data.objects.remove(so)
    bpy.data.scenes.remove(sc)
    bpy.data.meshes.remove(me)
    if old:
        bpy.data.meshes.remove(source)
    res.name = name
    return res


def motion_mesh(name, samples, rest, places, turns, reach=None):
    """The whole motion as points: body k at sample s is point k * samples + s. reach: how far a drop goes
    from its middle, 0 for everything that does not spread when it lands."""
    n = len(rest)
    me = bpy.data.meshes.new(name)
    me.vertices.add(n * samples)
    flat = [c for k in range(n) for p in places[k] for c in p]
    me.vertices.foreach_set("co", flat)
    q = me.attributes.new("bufx_turn", "QUATERNION", "POINT")
    q.data.foreach_set("value", [c for k in range(n) for t in turns[k] for c in t])
    r = me.attributes.new("bufx_rest", "FLOAT_VECTOR", "POINT")
    r.data.foreach_set("vector", [c for k in range(n) for _ in range(samples) for c in rest[k]])
    w = me.attributes.new("bufx_reach", "FLOAT", "POINT")
    w.data.foreach_set("value", [(reach[k] if reach else 0.0) for k in range(n) for _ in range(samples)])
    me.update()
    return me


def make_drops(parts, src, index, diag, mat, rng):
    """A liquid does not break into blocks: it comes apart as many soft drops that fill the same space."""
    out = []
    for me, _thin in parts:
        lo, hi = _bounds([v.co for v in me.vertices])
        from mathutils.bvhtree import BVHTree
        bm = bmesh.new()
        bm.from_mesh(me)
        tree = BVHTree.FromBMesh(bm)
        vol = abs(bm.calc_volume())
        bm.free()
        seeds, n = [], 0
        size = min(vol ** (1 / 3), diag * 0.5) if vol > 0.0 else 0.0
        shift = Vector((rng.uniform(-50, 50), rng.uniform(-50, 50), rng.uniform(-50, 50)))
        while len(seeds) < 420 and n < 12000 and vol > 0.0:
            n += 1
            p = Vector((rng.uniform(lo[k], hi[k]) for k in range(3)))
            q, nor, _i, _d = tree.find_nearest(p)
            if q is None or (p - q).dot(nor) > 0.0:
                continue
            # big lumps in some places, fine spray in others, as in a real splash
            u = min(max(0.5 + 0.9 * noise.noise(p / (size * 0.33) + shift), 0.0), 1.0)
            room = size * (0.055 + 0.27 * u * u * (3 - 2 * u))
            if all((p - s).length > room for s in seeds):
                seeds.append(p)
        if len(seeds) < 4:
            bpy.data.meshes.remove(me)
            continue
        cells, flats = make_cells(seeds, lo, hi, 0.0, 0)
        for c, b, ms in cut_parts([(me, False)], cells, flats, mat, diag, diag * 0.004):
            for _ in range(2):
                bmesh.ops.triangulate(b, faces=[f for f in b.faces if len(f.verts) > 3])
                long = [e for e in b.edges if e.calc_length() > diag * 0.012]
                if long and len(b.faces) < 1500:
                    bmesh.ops.subdivide_edges(b, edges=long, cuts=1)
            bmesh.ops.triangulate(b, faces=[f for f in b.faces if len(f.verts) > 3])
            v0 = abs(b.calc_volume())
            full = b.verts.layers.float_vector.new(FULL_ATTR)
            for v in b.verts:
                v[full] = v.co
            for _ in range(5):
                bmesh.ops.smooth_vert(b, verts=b.verts[:], factor=0.5, use_axis_x=True, use_axis_y=True, use_axis_z=True)
            v1 = abs(b.calc_volume())
            mid = sum((v.co for v in b.verts), Vector()) / len(b.verts)
            k = min((v0 * 0.72 / v1) ** (1 / 3), 1.6) if v1 > 0.0 else 1.0
            # long strips pull together: no point is much further out than the ball of the same size
            ball = (v0 * 0.72 / 4.18879) ** (1 / 3)
            for v in b.verts:
                r = v.co - mid
                far = max(r.length * k, 1e-12)
                v.co = mid + r * (k * (ball * (far / ball) ** 0.62) / far)
                v[full] = v[full] - v.co      # way back to its place in the still liquid
            for f in b.faces:
                f.smooth = True
            lay = b.faces.layers.float.get(INNER_ATTR)
            if lay is not None:
                for f in b.faces:
                    f[lay] = 2.0      # own shading, not that of the still liquid
            if mat in ms:
                # a drop has one color: a picture made for the whole drink does not fit it
                for f in b.faces:
                    f.material_index = ms.index(mat)
            p = Piece()
            p.obj, p.cell, p.bm, p.mats, p.body = index, -3, b, ms, -1
            p.lo, p.hi = _bounds([v.co for v in b.verts])
            p.center, p.volume = mid, v0
            out.append(p)
        for c in cells:
            c.free()
    return out


def by_material(parts, lead):
    """[((is a drink, inside material, see-through), [(mesh, thin)])]: parts that are cut in one go."""
    out = {}
    for p in parts:
        out.setdefault((p.kind == "LIQUID" and lead == "GLASS", p.mat, p.kind != "SOLID"), []).append((p.me, p.thin))
    return list(out.items())


def crack(context, objs, skip, count=60, kind="AUTO", point=None, seed=0, inside=None, rough=1.0):
    """Cut all objects of the product with the same cracks. Returns pieces, body count, sources, bounds, kinds."""
    rng = random.Random(seed * 7919 + 137)
    src = [world_mesh(context, o, skip) for o in objs]
    pts = [v.co for m in src for v in m.vertices]
    if not pts:
        raise ValueError("Nothing to break: the selected objects have no faces")
    lo, hi = _bounds(pts)
    diag = max((hi - lo).length, 1e-9)
    parts = read_parts(objs, src, diag, kind, inside, True)
    kinds = [max(ps, key=lambda p: sum(f.area for f in p.me.polygons)).kind if ps else "SOLID" for ps in parts]
    main = max(range(len(objs)), key=lambda i: sum(p.area for p in src[i].polygons))
    lead = "GLASS" if kinds[main] in ("GLASS", "LIQUID") or any(p.shell for p in parts[main]) else "SOLID"
    seeds = make_seeds(src, lo, hi, count, lead, point, rng)
    cells, flats = make_cells(seeds, lo, hi, 0.0 if lead == "GLASS" else 0.030 * rough, seed)
    pieces, drops = [], []
    for i, o in enumerate(objs):
        for (wet, mat, _clear), ps in by_material(parts[i], lead):
            if wet:
                drops += make_drops(ps, src[i], i, diag, mat, rng)
            else:
                pieces += loose_pieces(cut_parts(ps, cells, flats, mat, diag, diag * 0.006), i, diag)
    for c in cells:
        c.free()
    return pieces, make_bodies(pieces, diag), src, lo, hi, kinds, drops
