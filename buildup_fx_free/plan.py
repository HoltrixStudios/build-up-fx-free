# Build-Up FX Free: when several objects are selected, each one pops as one rigid piece. This measures the real

import numpy as np
from mathutils import Vector
from mathutils.bvhtree import BVHTree


def _near(bvh, p, tol):
    r = bvh.find_nearest(Vector(p))
    return r[3] is not None and r[3] <= tol

MAX_VERTS = 3000
SURFACE_SAMPLES = 2000


def _is_stack(w, tri, most=16):
    """True when the loose parts of one mesh stand one on top of the other (a joined base,
    post and cap): sorted by height, each part starts about where the one below it ends.
    Loose parts side by side or scattered through a volume (bubbles in a serum, rivets
    round a rim) are not a stack and do not open up."""
    n = len(w)
    lab = np.arange(n)
    for _ in range(200):
        m = np.minimum(np.minimum(lab[tri[:, 0]], lab[tri[:, 1]]), lab[tri[:, 2]])
        new = lab.copy()
        for k in range(3):
            np.minimum.at(new, tri[:, k], m)
        new = new[new]
        if np.array_equal(new, lab):
            break
        lab = new
    used = np.unique(lab[tri.ravel()])
    if len(used) < 2 or len(used) > most:
        return False
    z = w[:, 2]
    rng = []
    for u in used:
        zs = z[lab == u]
        rng.append((float(zs.min()), float(zs.max())))
    rng.sort()
    for (a0, a1), (b0, b1) in zip(rng, rng[1:]):
        h = max(min(a1 - a0, b1 - b0), 1e-12)
        if min(a1, b1) - b0 > 0.25 * h:
            return False
    return True


class Unit:
    """One object: world space BVH, sample points and bounds of its evaluated mesh."""

    def __init__(self, obj, dg, seed):
        self.obj = obj
        mw = obj.matrix_world.copy()
        ev = obj.evaluated_get(dg)
        me = ev.to_mesh()
        n = len(me.vertices)
        co = np.empty(n * 3, dtype=np.float64)
        me.vertices.foreach_get("co", co)
        co = co.reshape(-1, 3)
        me.calc_loop_triangles()
        nt = len(me.loop_triangles)
        tri = np.empty(nt * 3, dtype=np.int64)
        me.loop_triangles.foreach_get("vertices", tri)
        tri = tri.reshape(-1, 3)
        # closed: every edge has a face on both sides (solid parts). An unwelded CAD shell or
        # a sheet has open edges, and its loose pieces are patches of one skin, not parts
        ne, nl = len(me.edges), len(me.loops)
        self.closed = False
        self.lift_parts = False
        if ne and nl:
            ei = np.empty(nl, dtype=np.int64)
            me.loops.foreach_get("edge_index", ei)
            self.closed = not bool(np.any(np.bincount(ei, minlength=ne) == 1))
        ev.to_mesh_clear()
        a = np.array(mw)
        w = co @ a[:3, :3].T + a[:3, 3]
        if np.linalg.det(a[:3, :3]) < 0:
            # mirrored object: flip the winding so face normals still point outward
            tri = tri[:, ::-1]
        self.ok = n > 0 and nt > 0
        if not self.ok:
            self.lo = self.hi = self.c = a[:3, 3].copy()
            self.pts = np.zeros((0, 3))
            self.sub = self.pts
            self.bvh = None
            return
        self.lo, self.hi = w.min(axis=0), w.max(axis=0)
        self.c = 0.5 * (self.lo + self.hi)
        self.lift_parts = self.closed and _is_stack(w, tri)
        self.bvh = BVHTree.FromPolygons(w.tolist(), tri.tolist())
        rng = np.random.default_rng(seed)
        step = max(1, n // MAX_VERTS)
        pts = [w[::step]]
        tw = w[tri]
        area = 0.5 * np.linalg.norm(np.cross(tw[:, 1] - tw[:, 0], tw[:, 2] - tw[:, 0]), axis=1)
        # flat faces give a part's exact insertion axes (a bolt's head, a pipe's flange, a
        # piston's face): the normals that carry the most area
        self.axes = []
        if area.sum() > 0:
            nrm = np.cross(tw[:, 1] - tw[:, 0], tw[:, 2] - tw[:, 0])
            ln = np.linalg.norm(nrm, axis=1)
            ok = ln > 0
            un = nrm[ok] / ln[ok][:, None]
            q = np.round(un * 40.0).astype(np.int64)
            sums = {}
            for key, a_, v in zip(map(tuple, q), area[ok], un):
                acc = sums.setdefault(key, [0.0, np.zeros(3)])
                acc[0] += a_
                acc[1] += a_ * v
            for _a, vsum in sorted(sums.values(), key=lambda x: -x[0])[:8]:
                nv = np.linalg.norm(vsum)
                if nv > 0:
                    self.axes.append(vsum / nv)
        if area.sum() > 0:
            pick = rng.choice(nt, size=SURFACE_SAMPLES, p=area / area.sum())
            r1 = np.sqrt(rng.random(SURFACE_SAMPLES))[:, None]
            r2 = rng.random(SURFACE_SAMPLES)[:, None]
            t = tw[pick]
            pts.append((1 - r1) * t[:, 0] + r1 * (1 - r2) * t[:, 1] + r1 * r2 * t[:, 2])
        self.vol = abs(float(np.einsum("ij,ij->i", tw[:, 0] - self.c, np.cross(tw[:, 1] - self.c, tw[:, 2] - self.c)).sum())) / 6.0
        self.pts = np.concatenate(pts)
        self.sub = self.pts[:: max(1, len(self.pts) // 600)]


def _entering_hit(bvh, p, d, length, eps):
    """True if the ray from p along d enters the solid of bvh within length. Exits (the
    start point was already inside, an overlap that existed at rest) are stepped over."""
    o = Vector(p) + d * eps
    left = length
    for _ in range(8):
        loc, nrm, _i, dist = bvh.ray_cast(o, d, left)
        if loc is None:
            return False
        if nrm.dot(d) < 0.0:
            return True
        left -= dist + eps
        if left <= 0:
            return False
        o = loc + d * eps
    return True


def _box_hits(pts, d, length, lo, hi):
    """Mask of points whose segment p + t d (0 <= t <= length) touches the box."""
    with np.errstate(divide="ignore", invalid="ignore"):
        inv = np.where(np.abs(d) > 1e-12, 1.0 / np.where(np.abs(d) > 1e-12, d, 1.0), np.inf)
        t1 = (lo - pts) * inv
        t2 = (hi - pts) * inv
    tmin = np.where(np.abs(d) > 1e-12, np.minimum(t1, t2), np.where((pts >= lo) & (pts <= hi), -np.inf, np.inf))
    tmax = np.where(np.abs(d) > 1e-12, np.maximum(t1, t2), np.where((pts >= lo) & (pts <= hi), np.inf, -np.inf))
    enter = np.max(tmin, axis=1)
    leave = np.min(tmax, axis=1)
    return (enter <= leave) & (leave >= 0.0) & (enter <= length)


class Planner:
    def __init__(self, objs, dg, seed=0):
        self.units = [Unit(o, dg, 1000 + i) for i, o in enumerate(objs)]
        ok = [u for u in self.units if u.ok]
        if ok:
            self.lo = np.min([u.lo for u in ok], axis=0)
            self.hi = np.max([u.hi for u in ok], axis=0)
        else:
            self.lo = self.hi = np.zeros(3)
        self.diag = max(float(np.linalg.norm(self.hi - self.lo)), 1e-6)
        self.eps = 1e-6 * self.diag
        self.pad = 1e-4 * self.diag
        self.far = 50.0 * self.diag
        self.groups = [[i] for i, u in enumerate(self.units) if u.ok]
        self.seed = seed
        self._cache = {}
        self._inside, self._ov, self._us = {}, {}, {}
        self._rest_ov = {}

    def gbox(self, g):
        lo = np.min([self.units[i].lo for i in g], axis=0)
        hi = np.max([self.units[i].hi for i in g], axis=0)
        return lo, hi

    def gcenter(self, g):
        lo, hi = self.gbox(g)
        return 0.5 * (lo + hi)

    def pivot_candidates(self, g):
        lo, hi = self.gbox(g)
        c = 0.5 * (lo + hi)
        h = 0.5 * (hi - lo)
        out = [c]
        for k in range(3):
            for f in (1.0, -1.0, 0.5, -0.5):
                q = c.copy()
                q[k] += f * h[k]
                out.append(q)
        return out

    def pivot(self, g):
        """Scale pivot of a group: the centre of the overlap of its members' boxes. Scaling
        about a point inside every member's own box keeps each member inside its final
        bounds, and one shared pivot keeps the members from cutting into each other."""
        fixed = getattr(self, "pivot_fixed", {}).get(tuple(g))
        if fixed is not None:
            return fixed
        lo = np.max([self.units[i].lo for i in g], axis=0)
        hi = np.min([self.units[i].hi for i in g], axis=0)
        if np.all(lo <= hi):
            return 0.5 * (lo + hi)
        return self.gcenter(g)

    def merge(self, a, b):
        ga, gb = self.groups[a], self.groups[b]
        self.groups[a] = sorted(ga + gb)
        del self.groups[b]

    def cone_cuts(self, ga, gb):
        """True if group ga, shrinking toward its own pivot, can cut group gb at rest."""
        piv = self.pivot(ga)
        alo, ahi = self.gbox(ga)
        for j in gb:
            ub = self.units[j]
            if np.any(ub.hi < alo - self.pad) or np.any(ahi + self.pad < ub.lo):
                continue
            for i in ga:
                ua = self.units[i]
                v = piv - ua.pts
                L = np.linalg.norm(v, axis=1)
                m = L > self.eps
                if np.any(m):
                    dirs = v[m] / L[m][:, None]
                    m2 = np.zeros(len(m), dtype=bool)
                    m2[np.where(m)[0]] = _box_hits(ua.pts[m], dirs, L[m], ub.lo - self.pad, ub.hi + self.pad)
                    m = m2
                for p, vv, ll in zip(ua.pts[m], v[m], L[m]):
                    if _entering_hit(ub.bvh, p, Vector(vv / ll), ll, self.eps):
                        return True
                # points of b inside the cone of a: the ray from the pivot through them hits a
                q = ub.pts[np.all((ub.pts >= alo - self.pad) & (ub.pts <= ahi + self.pad), axis=1)]
                for p in q:
                    vv = p - piv
                    ll = float(np.linalg.norm(vv))
                    if ll <= self.eps:
                        return True
                    if _entering_hit(ua.bvh, p, Vector(vv / ll), self.far, self.eps):
                        return True
        return False

    def merge_drinks(self):
        """A drink stays in its glass: a full, closed body inside a see-through part moves with that part."""
        from . import breaker
        slack = 0.015 * self.diag
        see = {}
        for i, u in enumerate(self.units):
            if u.ok and any(len(g) and i in g for g in self.groups):
                slot, mat = breaker.main_material(u.obj.data, u.obj)
                see[i] = breaker.material_kind(mat, u.obj.data, slot) != "SOLID"
        for i, u in enumerate(self.units):
            if i not in see:
                continue
            box_u = float(np.prod(u.hi - u.lo))
            # a drink that is open, or modelled as a thin skin, has no volume to go by: see-through is enough
            vol = max(u.vol if u.closed else 0.0, 0.6 * box_u if see[i] else 0.0)
            if vol < 0.3 * box_u:
                continue
            for j, q in enumerate(self.units):
                box = float(np.prod(q.hi - q.lo)) if j in see else 0.0
                if (j == i or not see.get(j) or box < 1.02 * box_u or vol < 0.08 * box
                        or np.any(u.lo < q.lo - slack) or np.any(u.hi > q.hi + slack)):
                    continue
                a = next(k for k, g in enumerate(self.groups) if i in g)
                b = next(k for k, g in enumerate(self.groups) if j in g)
                if a != b:
                    self.merge(min(a, b), max(a, b))
                break

    def merge_skins(self):
        """A part that is a skin on another part (a printed label on a bottle, a decal, a
        sticker) moves with that part: every point of it lies within 0.5 percent of the
        product size of the other part's surface (a ring or bezel sitting on a case is thicker
        than that and still flies on its own) and its box sits inside the other part's box.
        Sent its own way it would slide through the glass it is printed on."""
        tol = 0.01 * self.diag
        skin = 0.005 * self.diag
        changed = True
        while changed:
            changed = False
            for gi in list(self.groups):
                if len(gi) != 1:
                    continue
                ui = self.units[gi[0]]
                if ui.bvh is None or not len(ui.sub):
                    continue
                di = float(np.linalg.norm(ui.hi - ui.lo))
                for gj in self.groups:
                    if gj is gi:
                        continue
                    host = None
                    for j in gj:
                        uj = self.units[j]
                        if uj.bvh is None or float(np.linalg.norm(uj.hi - uj.lo)) <= di:
                            continue
                        if np.any(ui.lo < uj.lo - tol) or np.any(ui.hi > uj.hi + tol):
                            continue
                        if all(_near(uj.bvh, p, skin) for p in ui.sub):
                            host = j
                            break
                    if host is not None:
                        a, b = self.groups.index(gi), self.groups.index(gj)
                        self.merge(min(a, b), max(a, b))
                        changed = True
                        break
                if changed:
                    break


