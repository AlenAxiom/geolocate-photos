#!/usr/bin/env python3
"""由照片里等间距的桥墩、支柱、路灯和地图上的那条线，反推机位、朝向和焦距。需 NumPy。"""
import argparse
import copy
import csv
import json
import math
import sys
from itertools import combinations
from pathlib import Path

import camera
import geo
import layout
import osm_extract
import overpass
from sites import position
from terrain import optional

E, N, H, F, S, D, STEP = range(7)  # East, north, heading, log focal, first pole, spacing, uneven span.
JUMP = (5., 5., .1, .1, 5., 1., 2.)  # Natural size of a change in each unknown.
REGION = 4.61  # 90% of a two-dimensional normal distribution.
BEHIND = 1.e4
SHIFTS = (-.6, -.4, -.2, .2, .4, .6, 1.5)  # Trial lengths of one odd span, in spacings.
MISSING_COST, WRONG_COST, UNEVEN_COST = 4., 14., 9.


# The line on the map.

class Chain:
    """Several map ways joined end to end, on a local plane in metres."""

    def __init__(self, np, xy, ids):
        keep = np.concatenate(([True], abs(np.diff(xy)) > .01))
        self.np, self.z, self.ids = np, xy[keep], ids
        self.s = np.concatenate(([0.], np.cumsum(abs(np.diff(self.z)))))
        self.length = float(self.s[-1])

    def at(self, s):
        np = self.np
        return np.interp(s, self.s, self.z.real)+1j*np.interp(s, self.s, self.z.imag)

    def bend(self):
        """Largest sideways departure from the straight line between both ends."""
        chord = self.z[-1]-self.z[0]
        return float(abs(((self.z-self.z[0])*chord.conjugate()).imag).max()/abs(chord)) if abs(chord) else self.length/2


class Plane:
    """Metres east and north on the WGS 84 ellipsoid. A sphere would misjudge known spacings by up to 0.5%."""

    def __init__(self, lat, lon):
        self.lat, self.lon = lat, lon
        sine, flat = math.sin(math.radians(lat)), 0.00669437999014
        normal = 6378137/math.sqrt(1-flat*sine*sine)
        self.ky = math.radians(normal*(1-flat)/(1-flat*sine*sine))
        self.kx = math.radians(normal)*math.cos(math.radians(lat))

    def xy(self, lat, lon):
        return complex(((lon-self.lon+180) % 360-180)*self.kx, (lat-self.lat)*self.ky)

    def back(self, z):
        return self.lat+z.imag/self.ky, (self.lon+z.real/self.kx+180) % 360-180


def read_lines(items, tags):
    """GeoJSON files, or 'lat,lon lat,lon ...' typed on the command line."""
    wanted = osm_extract.parse_tags(tags) if tags else None
    out = []
    for item in items:
        if not item.lower().endswith((".geojson", ".json")):
            try:
                pts = [geo.point(*map(float, p.split(","))) for p in item.replace(";", " ").split()]
            except (TypeError, ValueError) as exc:
                raise ValueError(f"--line 用 GeoJSON 文件，或加引号的“纬度,经度 纬度,经度”。{exc}") from exc
            if len(pts) < 2:
                raise ValueError("--line 至少需要两个点")
            out.append(("输入", pts))
            continue
        data = json.loads(Path(item).read_text(encoding="utf-8-sig"))
        if data.get("type") not in ("FeatureCollection", "Feature"):
            raise ValueError(f"{item} 需要 GeoJSON。Overpass 原始 JSON 先用 overpass.py --input 转换")
        for k, f in enumerate(data["features"] if data["type"] == "FeatureCollection" else [data]):
            t, g = f.get("properties") or {}, f.get("geometry") or {}
            if wanted and not osm_extract.matches(t, wanted):
                continue
            kind, xy = g.get("type"), g.get("coordinates")
            for line in {"LineString": lambda: [xy], "MultiLineString": lambda: xy}.get(kind, list)():
                if len(line) >= 2:
                    out.append((str(t.get("osm_id") or f.get("id") or k), [position(p) for p in line]))
    if not out:
        raise ValueError("没有读到折线，检查 --line 文件和 --tag 条件")
    return out


def join(np, lines, gap):
    """Pair up ends that touch, straightest first, then walk along the pairs."""
    ends = []  # (point, outward direction)
    for _, z in lines:
        far = [next((p for p in seq if abs(p-seq[0]) > 1), seq[-1]) for seq in (z, z[::-1])]
        ends += [(z[0], z[0]-far[0]), (z[-1], z[-1]-far[1])]
    pairs = []
    order = sorted(range(len(ends)), key=lambda k: ends[k][0].real)
    for n, i in enumerate(order):
        for j in order[n+1:]:
            if ends[j][0].real-ends[i][0].real > gap:
                break
            if i//2 != j//2 and abs(ends[i][0]-ends[j][0]) <= gap:
                turn = ends[i][1]*(-ends[j][1]).conjugate()
                pairs.append((abs(math.atan2(turn.imag, turn.real)), abs(ends[i][0]-ends[j][0]), i, j))
    mate = {}
    for turn, _, i, j in sorted(pairs):
        if turn < math.radians(50) and i not in mate and j not in mate:
            mate[i], mate[j] = j, i
    done, out = set(), []
    # Open ends first, so that closed loops are cut only when nothing else is left.
    for start in sorted(range(len(ends)), key=lambda k: k in mate):
        if start//2 in done:
            continue
        end, xy, ids = start, [], []
        while end is not None and end//2 not in done:
            done.add(end//2)
            name, z = lines[end//2]
            xy.append(z if end % 2 == 0 else z[::-1])
            if name not in ids:
                ids.append(name)
            end = mate.get(end ^ 1)
        out.append(Chain(np, np.concatenate(xy), ids))
    return [c for c in out if c.length > 1]


# Photo readings.

def read_marks(a):
    """Rows of x, optional y and optional pole number."""
    rows = []
    if a.marks:
        with a.marks.open(encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f)
            if "x" not in (reader.fieldnames or []):
                raise ValueError(f"{a.marks.name} 的表头需要 x，可选 y 和 k（第几根）")
            for r in reader:
                rows.append([float(r[c]) if r.get(c) else None for c in ("x", "y", "k")])
    else:
        rows = [[x, None, None] for x in a.x]
    rows.sort()
    if any(not -a.width <= r[0] <= 2*a.width or None not in r and not float(r[2]).is_integer() for r in rows):
        raise ValueError("横坐标超出画面太多，或柱子编号 k 不是整数")
    if len({r[0] for r in rows}) != len(rows) or len(rows) < 4:
        raise ValueError("至少要量四根横坐标不同的柱子。三根总能凑出解，没有任何检验作用")
    if len(rows) > 40:
        raise ValueError("最多 40 根，远处挤在一起的几根误差大，可以不量")
    if len({r[2] is None for r in rows}) > 1:
        raise ValueError("k 列要么全填，要么全空")
    return rows


def numbering(count, missing, wrong, given=None):
    """Every way to number the poles from left to right, allowing gaps and false poles."""
    out = []
    for lost in range(wrong+1):
        for skip in combinations(range(count), lost):
            used = [i for i in range(count) if i not in skip]
            if len(used) < 4:
                continue
            if given is not None:
                k = [given[i]-given[used[0]] for i in used]
                out.append((used, k if k[-1] > 0 else [-v for v in k], 0))
                continue
            for gaps in range(missing+1):
                for spread in compositions(gaps, len(used)-1):
                    k, total = [0], 0
                    for g in spread:
                        total += 1+g
                        k.append(total)
                    out.append((used, k, gaps))
    return out


def compositions(total, slots):
    if slots == 1:
        yield (total,)
        return
    for first in range(total+1):
        for rest in compositions(total-first, slots-1):
            yield (first, *rest)


class Observed:
    """Everything measured in the photo, plus the bounds on the unknowns."""

    def __init__(self, np, a, plane):
        rows = read_marks(a)
        self.np, self.a, self.plane = np, a, plane
        self.x = np.array([r[0] for r in rows])
        self.given = [int(r[2]) for r in rows] if rows[0][2] is not None else None
        self.cx = a.width/2
        self.tilted = a.horizon_y is not None
        if self.tilted:
            if a.height is None:
                raise ValueError("--horizon-y 需要同时给 --height")
            self.vh = a.horizon_y-a.height/2
            self.v = np.array([self.vh if r[1] is None else r[1]-a.height/2 for r in rows])
        self.sigma, self.slack = a.tolerance, a.position_error
        self.marks = [("place", plane.xy(*geo.point(lat, lon)), x) for lat, lon, x in a.landmark or []]
        # A bearing is a landmark infinitely far away.
        self.marks += [("bearing", complex(math.sin(math.radians(az)), math.cos(math.radians(az))), x)
                       for az, x in a.bearing or []]
        if a.fov is not None or a.focal35 is not None:
            low = high = camera.lens(a.width, a.fov, a.focal35)[1]
        else:
            wide, narrow = max(a.fov_range), min(a.fov_range)
            low, high = geo.focal_px(a.width, wide), geo.focal_px(a.width, narrow)
        self.focal = math.log(low), math.log(high)
        self.usual = min(max(math.log(geo.focal_px(a.width, 62)), self.focal[0]), self.focal[1])

    def lens(self, logf, used):
        """Focal length seen by each reading. A tilted camera changes it with the row."""
        np = self.np
        f = np.exp(logf)[..., None]
        extra = len(self.marks)
        if not self.tilted:
            return np.broadcast_to(f, (*f.shape[:-1], len(used)+extra))
        tilt = np.arctan(self.vh/f)
        v = np.concatenate((self.v[used], np.full(extra, self.vh)))
        return f*np.cos(tilt)+v*np.sin(tilt)

    def pixels(self, used):
        return self.np.concatenate((self.x[used], [m[2] for m in self.marks]))-self.cx


class Fit:
    """Least squares for many starting points at once. One numbering, one line, one direction."""

    def __init__(self, seen, chain, used, k, sign, spacing, anchor=None, split=None, penalty=0.):
        np = self.np = seen.np
        self.seen, self.chain, self.sign, self.used, self.split = seen, chain, sign, list(used), split
        self.k = np.asarray(k, dtype=float)
        self.u = seen.pixels(self.used)
        self.spacing, self.anchor, self.penalty = spacing, anchor, penalty
        self.after = np.arange(len(used)) >= split if split is not None else np.zeros(len(used), dtype=bool)
        self.free = [E, N, H, S]+([F] if seen.focal[1]-seen.focal[0] > 1.e-9 else [])
        self.free += [D] if spacing[1]-spacing[0] > 1.e-9 else []
        self.free += [STEP] if split is not None else []
        self.jump = np.array(JUMP)
        self.places = np.array([m[1] for m in seen.marks if m[0] == "place"], dtype=complex)
        self.far = np.array([m[1] for m in seen.marks if m[0] == "bearing"], dtype=complex)

    def chainage(self, t):
        return t[..., S, None]+self.sign*(self.k*t[..., D, None]+self.after*t[..., STEP, None])

    def outside(self, t):
        """How far the row of poles runs past the drawn line, in spacings."""
        s = self.chainage(t)
        np = self.np
        return np.maximum(np.maximum(-s, s-self.chain.length), 0).max(axis=-1)/t[..., D]

    def view(self, t):
        """Camera frame positions, pixel predictions, and the variance of each reading."""
        np = self.np
        turn = np.exp(1j*t[..., H, None])
        at = t[..., E, None]+1j*t[..., N, None]
        parts = [(self.chain.at(self.chainage(t))-at)*turn]
        if len(self.places):
            parts.append((self.places-at)*turn)
        if len(self.far):
            parts.append(self.far*turn*1.e7)
        q = np.concatenate(parts, axis=-1)
        f = self.seen.lens(t[..., F], self.used)
        front = np.maximum(q.imag, .1)
        u = f*q.real/front
        # A pole half a metre off its nominal place matters far more when it is close.
        near = np.where(q.imag > .1, self.seen.slack*np.hypot(f, u)/np.maximum(abs(q), .1), 0)
        return q, np.where(q.imag > .1, u, BEHIND), self.seen.sigma**2+near**2

    def priors(self, t):
        out = []
        if self.anchor is not None:
            # Poles sit at whole multiples of the span, give or take the abutment.
            out.append((t[..., S]-self.anchor)/(.1*t[..., D]))
        if self.split is not None:
            out.append(t[..., STEP]/(3*t[..., D]))
        out.append(5*self.np.maximum(self.outside(t)-.3, 0))
        return self.np.stack(out, axis=-1)

    def parts(self, t, var=None):
        _, u, now = self.view(t)
        var = now if var is None else var
        return self.np.concatenate(((u-self.u)/self.np.sqrt(var), self.priors(t)), axis=-1), now

    def cost(self, t):
        """Chi-square, with a mild preference for ordinary lenses while the field of view is unknown."""
        return self.misfit(t)+self.lens_prior(t)

    def lens_prior(self, t):
        return ((t[..., F]-self.seen.usual)/.45)**2*(F in self.free)

    def misfit(self, t):
        return (self.parts(t)[0]**2).sum(axis=-1)

    def clip(self, t):
        np = self.np
        t[..., F] = np.clip(t[..., F], *self.seen.focal)
        t[..., D] = np.clip(t[..., D], *self.spacing)
        t[..., S] = np.clip(t[..., S], 0, self.chain.length)
        return t

    def slopes(self, t, var, free):
        np = self.np
        out = []
        for j in free:
            step = np.zeros(7)
            step[j] = 1.e-5*self.jump[j]
            up, down = self.parts(t+step, var)[0], self.parts(t-step, var)[0]
            out.append((up-down)/2.e-5)  # Per natural unit.
        return np.stack(out, axis=-1)

    def refine(self, t, free=None, rounds=40):
        """Damped Gauss-Newton over a batch of rows."""
        np = self.np
        free = self.free if free is None else free
        t = self.clip(np.array(t, dtype=float))
        best, damp = self.cost(t), np.full(len(t), 1.e-3)
        size = self.jump[free]
        for _ in range(rounds):
            r, var = self.parts(t)
            jac = self.slopes(t, var, free)
            if F in free:
                r = np.concatenate((r, ((t[:, F]-self.seen.usual)/.45)[:, None]), axis=1)
                row = np.zeros((len(t), 1, len(free)))
                row[:, 0, free.index(F)] = self.jump[F]/.45
                jac = np.concatenate((jac, row), axis=1)
            normal = jac.swapaxes(1, 2)@jac
            rhs = (jac.swapaxes(1, 2)@r[..., None])[..., 0]
            scale = np.einsum("...ii->...i", normal)*damp[:, None]+1.e-9
            step = -np.linalg.solve(normal+scale[:, :, None]*np.eye(len(free)), rhs[..., None])[..., 0]
            trial = t.copy()
            trial[:, free] += np.clip(step, -60, 60)*size
            trial = self.clip(trial)
            value = self.cost(trial)
            good = value < best
            gain = np.where(good, best-value, 0)
            t[good], best = trial[good], np.where(good, value, best)
            damp = np.clip(np.where(good, damp/6, damp*8), 1.e-9, 1.e9)
            if gain.max() < 1.e-4 and (good | (damp > 1.e3)).all():
                break
        return t, best

    def spread(self, t, free):
        """Covariance of east and north with the listed unknowns free."""
        np = self.np
        _, var = self.parts(t[None])
        jac = self.slopes(t[None], var, free)[0]
        normal = jac.T@jac+1.e-9*np.eye(len(free))
        cov = np.linalg.inv(normal)[:2, :2]
        return cov*np.outer(self.jump[:2], self.jump[:2])


# Search.

def resect(np, points, rays, weight):
    """Camera from bearings only. Row by row, Im((a p + b) conj(ray)) = 0 is linear in a and b."""
    q, c = points*rays.conj(), np.broadcast_to(rays.conj(), points.shape)
    rows = np.stack((q.imag, q.real, c.imag, c.real), axis=-1)*weight[..., None]
    _, vec = np.linalg.eigh(rows.swapaxes(-1, -2)@rows)
    v = vec[..., 0]
    a, b = v[..., 0]+1j*v[..., 1], v[..., 2]+1j*v[..., 3]
    a = np.where(abs(a) < 1.e-12, 1.e-12, a)
    ahead = ((a[..., None]*points+b[..., None])*rays.conj()).real.sum(axis=-1)
    a, b = np.where(ahead < 0, -a, a), np.where(ahead < 0, -b, b)
    return np.angle(a), -b/a


def survey(np, seen, chain, sign, numbers, starts, spacings, focals, budget):
    """Score a grid of first pole, spacing and focal length for each numbering."""
    grid = np.array([(s, d, f) for s in starts for d in spacings for f in focals])
    places = [m[1] for m in seen.marks if m[0] == "place"]
    out = []
    for used, k, split in numbers:
        fit = Fit(seen, chain, used, k, sign, (min(spacings), max(spacings)), split=split)
        for part in np.array_split(grid, max(1, len(grid)*len(numbers)//budget+1)):
            t = np.zeros((len(part), 7))
            t[:, S], t[:, D], t[:, F] = part.T
            keep = fit.outside(t) <= .3
            t = t[keep]
            if not len(t):
                continue
            p = chain.at(fit.chainage(t))
            if places:
                p = np.concatenate((p, np.broadcast_to(places, (len(t), len(places)))), axis=1)
            use = p.shape[1]
            f = seen.lens(t[:, F], used)[:, :use]
            rays = fit.u[:use]+1j*f
            rays = rays/abs(rays)
            middle = p.mean(axis=1)
            size = abs(p-middle[:, None]).max(axis=1)
            local = (p-middle[:, None])/size[:, None]
            weight = np.ones(local.shape)
            for _ in range(2):
                heading, at = resect(np, local, rays, weight)
                away = np.maximum(abs(local-at[:, None]), 1.e-3)*size[:, None]
                # Sideways metres to pixels, in units of the expected error.
                reach = np.hypot(fit.u[:use], f)
                weight = reach**2/f/away/np.sqrt(seen.sigma**2+(seen.slack*reach/away)**2)
            at = at*size+middle
            t[:, E], t[:, N], t[:, H] = at.real, at.imag, heading
            out.append((fit, t, fit.cost(t)))
    return out


def admissible(seen, chain, t):
    """Search limits given by the user, checked for every row."""
    np, a = seen.np, seen.a
    at = t[..., E]+1j*t[..., N]
    gap = np.full(at.shape, np.inf)
    for z, w in zip(chain.z, chain.z[1:]):
        part = np.clip(((at-z)*(w-z).conjugate()).real/abs(w-z)**2, 0, 1)
        gap = np.minimum(gap, abs(at-z-part*(w-z)))
    ok = (gap <= a.max_distance) & (gap >= a.min_distance)
    if a.region:
        ok &= abs(at-seen.plane.xy(*a.region[:2])) <= a.region[2]
    if a.heading:
        low, high = a.heading
        ok &= (np.degrees(t[..., H])-low) % 360 <= ((high-low) % 360 or 360)
    return ok


def starts_for(np, seen, chain, spacing, limit):
    a, lo, hi = seen.a, 0., chain.length
    if a.region:
        s = np.linspace(0, chain.length, max(2, int(chain.length/spacing)+2))
        near = abs(chain.at(s)-seen.plane.xy(*a.region[:2])) <= a.region[2]+a.max_distance
        if not near.any():
            return np.zeros(0)
        lo, hi = s[near][0], s[near][-1]
    return np.linspace(lo, hi, int(np.clip(math.ceil((hi-lo)*2/spacing), 2, limit)))


class Family:
    """One best fit and everything that fits about as well when a weakly known quantity slides."""

    def __init__(self, fit, t, cost):
        np = fit.np
        self.fit, self.t, self.value = fit, t, float(cost)
        self.score = self.value+fit.penalty
        free = len(fit.u)+(fit.anchor is not None)+(fit.split is not None)
        self.dof = free-len(fit.free)
        self.chi2 = float(fit.misfit(t[None])[0])
        self.inflate = max(1., self.chi2/max(self.dof, 1))
        self.limit = REGION*self.inflate
        self.open = {}
        back, ahead = self.slide(t, S, -1), self.slide(t, S, 1)
        path = back[::-1]+[t]+ahead
        rows, tips = path[:], []
        # The ends of the focal and spacing ranges bound the strip that the camera can slide along.
        for j in (F, D):
            for tip in [t]+tips[:2]:
                for way in (-1, 1):
                    got = self.slide(tip, j, way)
                    rows += got
                    tips += got[-1:]
        for tip in tips:
            rows += self.slide(tip, S, -1)+self.slide(tip, S, 1)
        self.path, self.rows = np.array(path), np.array(rows)
        self.outline = self.boundary()
        at = complex(t[E], t[N])
        self.radius = float(abs(self.outline-at).max())

    def slide(self, t, j, way):
        """Walk one unknown away from the optimum, refitting the others, until the fit gets worse."""
        fit, np = self.fit, self.fit.np
        if j not in fit.free:
            return []
        others = [v for v in fit.free if v != j]
        low, high = {F: fit.seen.focal, D: fit.spacing, S: (0, fit.chain.length)}[j]
        step = {F: .02, D: .01*t[D], S: .1*t[D]}[j]
        least = {F: .01, D: .005*t[D], S: .05*t[D]}[j]
        known = fit.anchor is not None and j == D  # Set by the bridge length.
        out, here = [], t
        for _ in range(100):
            goal = here[j]+way*step
            edge = goal <= low or goal >= high
            trial = here.copy()
            trial[j] = min(max(goal, low), high)
            if j == S:
                # Carry the camera along with the row of poles, turning as the line turns.
                was, now = (fit.chain.at(fit.chainage(v)) for v in (here, trial))
                turn = (now[-1]-now[0])*(was[-1]-was[0]).conjugate()
                turn /= max(abs(turn), 1.e-9)
                if turn.real < .997 and step > 2*least:
                    step /= 2  # Small turns only, so that the traced path follows the bend.
                    continue
                at = now.mean()+(complex(here[E], here[N])-was.mean())*turn
                trial[E], trial[N], trial[H] = at.real, at.imag, here[H]-math.atan2(turn.imag, turn.real)
            got, _ = fit.refine(trial[None], others, 12)
            grown = float(fit.misfit(got)[0])-self.chi2
            fits = grown <= self.limit and fit.outside(got)[0] <= .35
            if fits and admissible(fit.seen, fit.chain, got)[0]:
                here = got[0]
                out.append(here)
                step *= 1.6 if grown < .5*self.limit else 1
                if edge or j != F and fit.outside(got)[0] > .2:
                    self.open[j] = not known
                    break
                continue
            step /= 2.5
            if step < least:
                if fits:
                    self.open[j] = not known  # Stopped by a limit, not by the photo.
                break
        return out

    def boundary(self):
        """Hull of the traced cameras, each widened by its own error ellipse."""
        np = self.fit.np
        ring = np.exp(1j*np.linspace(0, 2*np.pi, 16, endpoint=False))
        points = []
        rows = self.rows if len(self.rows) <= 120 else self.rows[np.linspace(0, len(self.rows)-1, 120).astype(int)]
        for t in rows:
            at = complex(t[E], t[N])
            fixed = [E, N, H] if self.open.get(S) else [E, N, H, S]
            fixed += [STEP] if self.fit.split is not None else []
            try:
                root = np.linalg.cholesky(self.fit.spread(t, fixed)+1.e-6*np.eye(2))*math.sqrt(self.limit)
                off = root[0, 0]*ring.real+1j*(root[1, 0]*ring.real+root[1, 1]*ring.imag)
            except np.linalg.LinAlgError:
                off = np.zeros(1)
            cap = abs(at-self.fit.chain.at(t[S]))+self.fit.chain.length
            points.append(at+off*np.minimum(1, cap/np.maximum(abs(off), 1.e-9)))
        return hull(np, np.concatenate(points))

    def covers(self, other):
        """Whether another start ended up in the same place."""
        at = complex(other[E], other[N])
        gap = abs(self.rows[:, E]+1j*self.rows[:, N]-at)
        near = self.rows[gap.argmin()]
        slack = max(1., .05*abs(at-self.fit.chain.at(other[S])))
        turn = abs((near[H]-other[H]+math.pi) % (2*math.pi)-math.pi)
        return bool(inside(self.fit.np, self.outline, at, slack) or gap.min() < slack) and turn < .2


def hull(np, z):
    """Convex hull, counter-clockwise."""
    pts = sorted({(round(float(p.real), 3), round(float(p.imag), 3)) for p in z})
    if len(pts) < 3:
        return np.array([complex(*p) for p in pts])

    def half(seq):
        out = []
        for p in seq:
            while len(out) > 1 and ((out[-1][0]-out[-2][0])*(p[1]-out[-2][1])
                                    - (out[-1][1]-out[-2][1])*(p[0]-out[-2][0])) <= 0:
                out.pop()
            out.append(p)
        return out[:-1]
    return np.array([complex(*p) for p in half(pts)+half(pts[::-1])])


def inside(np, ring, at, slack):
    if len(ring) < 3:
        return False
    edge = np.roll(ring, -1)-ring
    return bool(((edge.conj()*(at-ring)).imag >= -slack*abs(edge)).all())


def spacing_options(a, chain):
    """(range, anchors) for every spacing hypothesis on this line."""
    if a.spans:
        d = chain.length/a.spans
        return [((d*.98, d*1.02), d)]
    if a.spacing_range:
        return [(tuple(sorted(a.spacing_range)), None)]
    return [((d, d), None) for d in a.spacing]


def polish(np, seen, chain, scored, spacing, module, penalty, picks):
    """Refine the few best, well separated grid points of every numbering."""
    ends = []
    for fit, t, cost in scored:
        picked, zooms = [], np.unique(t[:, F])
        for f in zooms:
            own = np.flatnonzero(t[:, F] == f)
            mine = []
            for i in own[np.argsort(cost[own])[:200]]:
                if len(mine) >= (picks if len(zooms) == 1 else 2):
                    break
                if all(abs(t[i, S]-t[j, S]) > chain.length/30 for j in mine):
                    mine.append(i)
            picked += mine
        t, k = t[picked].copy(), fit.k
        if fit.split is not None:
            whole = np.arange(len(k), dtype=float)
            t[:, STEP] = (k[-1]-whole[-1])*t[:, D]
            k = whole
        more = penalty[tuple(fit.used), tuple(fit.k)] if fit.split is None else UNEVEN_COST
        ready = Fit(seen, chain, fit.used, k, fit.sign, spacing, split=fit.split, penalty=more)
        if len(zooms) > 1:
            # Settle everything else first, so that each focal length keeps a chance of its own.
            held, _ = ready.refine(t, [v for v in ready.free if v != F], 15)
            got, value = ready.refine(held)
            got = np.concatenate((got, held))
            value = np.concatenate((value, ready.cost(held)))
        else:
            got, value = ready.refine(t)
        if not module:
            ends += [(float(v)+more, ready, r, float(v)) for r, v in zip(got, value)]
            continue
        # Arches start at the abutments, so only whole numbers of spans are possible.
        for n in sorted({f(row[S]/module) for row in got for f in (math.floor, math.ceil)}):
            pinned = Fit(seen, chain, fit.used, k, fit.sign, spacing, n*module, fit.split, more)
            start = got[abs(got[:, S]/module-n) < 1.5]
            start[:, S] = n*module
            r, v = pinned.refine(start, rounds=25)
            i = int(v.argmin())
            ends.append((float(v[i])+more, pinned, r[i], float(v[i])))
    return ends


def search_line(np, seen, chain, numbers):
    """Best fits on one line."""
    a = seen.a
    focals = np.linspace(*seen.focal, 1 if seen.focal[0] == seen.focal[1] else 9)
    penalty = {(tuple(used), tuple(map(float, k))): MISSING_COST*gaps+WRONG_COST*(len(seen.x)-len(used))
               for used, k, gaps in numbers}
    ends = []
    for spacing, module in spacing_options(a, chain):
        middle = sum(spacing)/2
        starts = starts_for(np, seen, chain, middle, 160)
        if chain.length < middle*(min(k[-1] for _, k, _ in numbers)-.3) or not len(starts):
            continue
        widths = np.linspace(*spacing, 1 if module or spacing[0] == spacing[1] else 5)

        def few(values, count):
            return values[np.linspace(0, len(values)-1, min(len(values), count)).astype(int)]
        for sign in (1, -1):
            plain = [(used, k, None) for used, k, _ in numbers]
            if len(plain) > 12:
                # Straight lines rank numberings the same way wherever the poles start. Landmarks would not.
                alone = copy.copy(seen)
                alone.marks = []
                rough = survey(np, alone, chain, sign, plain, few(starts, max(3, min(24, 20000//len(plain)))),
                               [middle], few(focals, 3), 1 << 16)
                rank = {}
                for fit, _, cost in rough:
                    key = tuple(fit.used), tuple(fit.k)
                    rank[key] = min(rank.get(key, np.inf), float(cost.min())+penalty[key])
                plain = [(list(used), list(k), None) for used, k in sorted(rank, key=rank.get)[:14]]
            found = polish(np, seen, chain, survey(np, seen, chain, sign, plain, starts, widths, focals, 1 << 16),
                           spacing, module, penalty, 6)
            count = len(seen.x)
            good = count-3+3*math.sqrt(2*count)
            if a.wrong and count >= 6 and seen.given is None and (
                    not found or min(float((fit.parts(t[None])[0]**2).sum()) for _, fit, t, _ in found) > good
                    or min(found, key=lambda e: e[0])[1].penalty > 0):
                odd = [(list(range(count)), [i+(h if i >= j else 0) for i in range(count)], j)
                       for j in range(1, count) for h in SHIFTS]
                scored = survey(np, seen, chain, sign, odd, few(starts, 24), [middle], few(focals, 3), 1 << 16)
                scored.sort(key=lambda e: float(e[2].min()))
                found += polish(np, seen, chain, scored[:16], spacing, module, penalty, 3)
            ends += found
    return ends


def solve(a):
    np = optional("numpy")
    check(a)
    lines = read_lines(a.line, a.tag)
    if a.region:
        lat, lon = a.region[:2]
        reach = a.region[2]+a.max_distance
        origin = Plane(lat, lon)
    else:
        lat, lon = lines[0][1][len(lines[0][1])//2]
        origin, reach = Plane(lat, lon), None
    flat = [(name, np.array([origin.xy(*p) for p in pts])) for name, pts in lines]
    chains = join(np, flat, a.join)
    if reach:
        chains = [c for c in chains if abs(c.at(np.arange(0, c.length, 20))-0).min() <= reach]
    if not chains:
        raise ValueError("--region 附近没有线，检查坐标是否先纬度后经度")
    if len(chains) > a.max_lines:
        raise ValueError(f"接起来后还有 {len(chains)} 条互不相连的线，超过 --max-lines {a.max_lines}。"
                         "可用 --tag、--region 缩小，或调大上限")
    if not a.region and max(c.length for c in chains) > 30000:
        raise ValueError("线超过 30 km，请用 --region 给出大致区域")
    seen = Observed(np, a, origin)
    count = len(seen.x)
    ways = numbering(count, a.missing, a.wrong if count > 5 else 0, seen.given)
    results, warnings = [], []
    if count == 4 or count == 5 and a.wrong:
        warnings.append("柱子不多，没有去试“其中一根认错”的情形，量到六根以上才会试")
    for chain in chains:
        results += [(score, fit, t, v) for score, fit, t, v in search_line(np, seen, chain, ways)
                    if fit.outside(t[None])[0] <= .35 and admissible(seen, chain, t[None])[0]
                    and fit.view(t[None])[0].imag.min() > .1]
    if not results:
        raise ValueError("没有符合条件的机位。先去掉没把握的柱子（最多容许一根认错），再检查间距、线够不够长、--region、--heading 和 --max-distance，或放宽 --fov-range")
    results.sort(key=lambda r: r[0])
    best, families, tried = results[0][0], [], 0
    for score, fit, t, value in results:
        if len(families) > a.top or tried >= 60:  # One more than shown, to know whether there are others.
            break
        if families:
            slack = 2*REGION*families[0].inflate+8
            if score > best+slack+60:
                break
            if float(fit.misfit(t[None])[0])+fit.penalty-families[0].chi2-families[0].fit.penalty > slack:
                continue
        if any(f.fit.chain is fit.chain and f.covers(t) for f in families):
            continue
        tried += 1
        families.append(Family(fit, t, value))
    families.sort(key=lambda f: f.score)
    more = len(families) > a.top
    rows = [describe(seen, f, n, families[0]) for n, f in enumerate(families[:a.top], 1)]
    if families[0].chi2 > 9*max(families[0].dof, 1):
        warnings.append("拟合误差明显大于给定的量点误差。柱子可能不等距、认错了线，或镜头畸变大")
    if len(rows) > 1:
        warnings.append(f"有 {len(rows)} 组解都说得通，要靠别的线索区分")
    if more:
        warnings.append("还有更多解没有列出，可调大 --top")
    return {"count": len(rows), "resolved": len(families) == 1 and rows[0]["fixed"], "solutions": rows,
            "lines": [{"ids": c.ids[:20], "length_m": round(c.length, 1), "bend_m": round(c.bend(), 1)} for c in chains],
            "need": needs(seen, families), "warnings": warnings,
            "note": "坐标是相机位置，不是柱子位置。range 是按给定误差估出的 90% 范围，线画歪或柱子不等距时会偏小。"}


def needs(seen, families):
    out = []
    if any(f.open.get(S) for f in families):
        out.append("线太直，沿线方向定不下来。加一处有坐标的地标或能对上号的桥头 --landmark，或整座桥的跨数 --spans")
    if any(f.open.get(F) for f in families):
        out.append("焦距顶到了范围边缘，它和离线的远近互相补偿。用 --fov 给视场角，或缩小 --fov-range")
    if any(f.open.get(D) for f in families):
        out.append("间距顶到了范围边缘，它和距离成比例变化。查出实际间距后用 --spacing")
    sides = {(id(f.fit.chain), f.fit.sign) for f in families}
    if any((c, -s) in sides for c, s in sides):
        out.append("线的两侧都有解，朝向大致相反。用 --heading 给出朝向范围，或看太阳、背景地物排除一侧")
    return out


def describe(seen, family, rank, top):
    np, fit, t, plane = seen.np, family.fit, family.t, seen.plane
    q, u, _ = fit.view(t[None])
    n = len(fit.used)
    s = fit.chainage(t[None])[0]
    here = fit.chain.at(s)
    # How far along the line each pole would have to move to match its reading.
    eps = .01*t[D]
    moved = fit.chain.at(s+eps)-complex(t[E], t[N])
    p = moved*np.exp(1j*t[H])
    f = seen.lens(t[None][:, F], fit.used)[0, :n]
    rate = (f*p.real/np.maximum(p.imag, .1)-u[0, :n])/eps*fit.sign
    miss = u[0]-fit.u
    off = np.where(abs(rate) > 1.e-6, -miss[:n]/np.where(abs(rate) > 1.e-6, rate, 1), np.nan)
    poles, odd = [], []
    for i in range(n):
        lat, lon = plane.back(complex(here[i]))
        row = {"x": float(seen.x[fit.used[i]]), "k": int(fit.k[i]), "predicted_x": round(float(u[0, i]+seen.cx), 2),
               "residual_px": round(float(miss[i]), 2), "off_m": None if np.isnan(off[i]) else round(float(off[i]), 2),
               "lat": round(lat, 7), "lon": round(lon, 7), "distance_m": round(float(abs(q[0, i])), 1)}
        limit = 3*math.hypot(seen.sigma, seen.slack*math.hypot(f[i], fit.u[i])/abs(q[0, i]))
        row["fits"] = bool(abs(miss[i]) <= limit)
        if not row["fits"]:
            odd.append(row["x"])
        poles.append(row)
    line = fit.chain.at(np.arange(0, fit.chain.length+1, max(1., fit.chain.length/4000)))
    at = complex(t[E], t[N])
    near = int(abs(line-at).argmin())
    ahead = line[min(near+1, len(line)-1)]-line[max(near-1, 0)]
    gap = float(abs(line[near]-at))
    side = "left" if (ahead.conjugate()*(at-line[near])).imag > 0 else "right"
    nearest = min(p["distance_m"] for p in poles)
    fixed = not any(family.open.values()) and family.radius <= max(50., .5*nearest)
    rows = family.rows
    turn = (np.degrees(rows[:, H]-t[H])+180) % 360-180
    lat, lon = plane.back(at)
    out = {"rank": rank, "fixed": fixed, "lat": round(lat, 7), "lon": round(lon, 7),
           "heading_deg": round(math.degrees(t[H]) % 360, 3),
           "fov_deg": round(2*math.degrees(math.atan(seen.cx/math.exp(t[F]))), 3), "focal_px": round(math.exp(t[F]), 2),
           "spacing_m": round(float(t[D]), 3), "distance_to_line_m": round(gap, 1), "side_of_line": side,
           "rmse_px": round(float(np.sqrt((miss[:n]**2).mean())), 3), "relative_cost": round(family.score-top.score, 2),
           "missing": int(fit.k[-1]-fit.k[0])+1-n, "rejected_x": [float(seen.x[i]) for i in range(len(seen.x)) if i not in fit.used],
           "misfit_x": odd, "poles": poles,
           "range": {"radius_m": round(family.radius, 1),
                     "heading_deg": [round((math.degrees(t[H])+float(v)) % 360, 2) for v in (turn.min(), turn.max())],
                     "fov_deg": sorted(round(2*math.degrees(math.atan(seen.cx/math.exp(float(v)))), 2)
                                       for v in (rows[:, F].min(), rows[:, F].max())),
                     "spacing_m": [round(float(rows[:, D].min()), 3), round(float(rows[:, D].max()), 3)],
                     "area": [[round(v, 7) for v in plane.back(complex(z))] for z in family.outline],
                     "open": [{F: "fov", D: "spacing", S: "along_line"}[j] for j in sorted(family.open) if family.open[j]]},
           "line_ids": fit.chain.ids[:20]}
    if len(seen.marks):
        out["landmark_residual_px"] = [round(float(v), 2) for v in miss[n:]]
    if fit.split is not None:
        out["uneven_span"] = {"between_x": [float(seen.x[fit.split-1]), float(seen.x[fit.split])],
                              "length_m": round(float(t[D]+t[STEP]), 2)}
    if not fixed:
        path = family.path if family.open.get(S) else rows[np.argsort(rows[:, F])]
        out["path"] = [[round(v, 7) for v in plane.back(complex(r[E], r[N]))] for r in path]
        out["note"] = "只是这组解里的一个例子，机位可在 path 附近、area 之内移动"
    return out


def check(a):
    if not a.width > 0:
        raise ValueError("--width 须为正")
    if a.spacing and min(a.spacing) <= 0 or a.spacing_range and min(a.spacing_range) <= 0:
        raise ValueError("间距须为正")
    if a.spacing_range and max(a.spacing_range) > 3*min(a.spacing_range):
        raise ValueError("--spacing-range 上限不宜超过下限的三倍，范围太大时机位没有意义")
    if a.top < 1:
        raise ValueError("--top 至少为 1")
    if a.spans is not None and a.spans < 4:
        raise ValueError("--spans 是整条线的跨数，至少为 4")
    if not all(0 < v < 175 for v in a.fov_range) or a.fov_range[0] == a.fov_range[1]:
        raise ValueError("--fov-range 需要两个 0 到 175 之间的不同度数")
    if not (0 <= a.missing <= 4 and 0 <= a.wrong <= 1):
        raise ValueError("--missing 为 0–4，--wrong 为 0 或 1")
    if a.tolerance <= 0 or a.position_error < 0 or not 0 <= a.min_distance < a.max_distance:
        raise ValueError("误差须为正，且 --min-distance 小于 --max-distance")
    if a.region:
        geo.point(*a.region[:2])
        if a.region[2] <= 0:
            raise ValueError("--region 依次为纬度、经度、半径（米）")


def features(result):
    out = []
    for r in result["solutions"]:
        tags = {"name": f"机位 {r['rank']}"+("" if r["fixed"] else "（示例，未定）"), "heading_deg": r["heading_deg"],
                "fov_deg": r["fov_deg"], "spacing_m": r["spacing_m"], "rmse_px": r["rmse_px"],
                "radius_m": r["range"]["radius_m"], "fixed": r["fixed"]}
        out.append(overpass.feature("Point", [r["lon"], r["lat"]], tags))
        if len(r["range"]["area"]) > 2:
            ring = [[lon, lat] for lat, lon in r["range"]["area"]]
            out.append(overpass.feature("LineString", ring+ring[:1], {"name": f"机位 {r['rank']} 的范围"}))
        if len(r.get("path", ())) > 1:
            out.append(overpass.feature("LineString", [[lon, lat] for lat, lon in r["path"]],
                                        {"name": f"机位 {r['rank']} 可沿此线移动"}))
        out += [overpass.feature("Point", [p["lon"], p["lat"]], {"name": f"{r['rank']}-柱{p['k']}", "x": p["x"]})
                for p in r["poles"]]
    return out


def write_outputs(a, result):
    for path in (a.out, a.geojson, a.kml):
        if path and path.exists():
            raise ValueError(f"输出文件已存在 {path}")
    if a.out:
        layout.save(a.out, lambda f: f.write(json.dumps(result, ensure_ascii=False, indent=1).encode()))
    if a.geojson:
        data = {"type": "FeatureCollection", "attribution": overpass.COPYRIGHT, "features": features(result)}
        layout.save(a.geojson, lambda f: f.write(json.dumps(data, ensure_ascii=False).encode()))
    if a.kml:
        layout.save(a.kml, lambda f: f.write(overpass.as_kml(features(result), "等间距反推的机位").encode()))


# Reading poles off a horizontal band.

def poles_in(np, grey, least, most, count):
    """Vertical stripes that differ from both sides, scored at several widths."""
    profile = np.median(grey, axis=0)
    total = np.concatenate(([0.], np.cumsum(profile)))
    size = len(profile)
    best, width = np.zeros(size), np.zeros(size)
    w = float(least)
    while w <= most:
        half = max(1, int(round(w/2)))
        at = np.arange(2*half, size-2*half)
        if not len(at):
            break
        inner = (total[at+half]-total[at-half])/(2*half)
        left = (total[at-half]-total[at-2*half])/half
        right = (total[at+2*half]-total[at+half])/half
        # Must be darker, or brighter, than the left and the right side alike.
        dark, light = np.minimum(left, right)-inner, inner-np.maximum(left, right)
        value = np.where(dark > light, dark, -light)
        better = abs(value) > abs(best[at])
        best[at[better]], width[at[better]] = value[better], 2*half
        w *= 1.3
    found = []
    for tone in (1, -1):
        score = best*tone
        for i in np.argsort(-score):
            if score[i] <= 2:
                break
            if all(abs(i-j) > .6*max(width[i], v) for j, _, v, t in found if t == tone):
                found.append((int(i), float(score[i]), float(width[i]), tone))
    # A row of poles shares one tone. The gaps between them have the other.
    groups = [sorted(sorted((f for f in found if f[3] == tone), key=lambda f: -f[1])[:count]) for tone in (1, -1)]
    return [[(i-.5 if v % 2 == 0 else float(i), s, v) for i, s, v, _ in g] for g in groups]


def marks(a):
    np, image, draw = optional("numpy"), optional("PIL.Image"), optional("PIL.ImageDraw")
    ops = optional("PIL.ImageOps")
    if a.out.exists() or a.csv and a.csv.exists():
        raise ValueError("输出文件已存在，请换个文件名")
    kind = {".png": "PNG", ".jpg": "JPEG", ".jpeg": "JPEG"}.get(a.out.suffix.lower())
    if not kind:
        raise ValueError("--out 请用 .png 或 .jpg")
    with image.open(a.photo) as raw:
        photo = ops.exif_transpose(raw).convert("RGB")
    top, bottom = a.band
    left, right = a.columns or (0, photo.width)
    if not (0 <= top < bottom <= photo.height and 0 <= left < right <= photo.width):
        raise ValueError(f"--band 或 --columns 超出画面，画面为 {photo.width}×{photo.height}")
    if not 1 <= a.min_width <= a.max_width:
        raise ValueError("--min-width 不能大于 --max-width")
    grey = np.asarray(photo.crop((left, top, right, bottom)).convert("L"), dtype=float)
    dark, light = poles_in(np, grey, a.min_width, a.max_width, a.count)
    chosen = {"dark": dark, "light": light}.get(a.tone) or max((dark, light), key=lambda g: sum(v[1] for v in g))
    rows = [{"x": round(x+left+.5, 1), "strength": round(s, 1), "width_px": round(v, 1)} for x, s, v in chosen]
    # Two copies of the band: untouched, and with numbered lines.
    margin = max(60, (bottom-top)//2)
    y0, y1 = max(0, top-margin), min(photo.height, bottom+margin)
    zoom = max(1, min(4, round(1600/(right-left))))
    strip = photo.crop((left, y0, right, y1)).resize(((right-left)*zoom, (y1-y0)*zoom))
    page = image.new("RGB", (strip.width, strip.height*2+30), "white")
    page.paste(strip, (0, 0))
    page.paste(strip, (0, strip.height+30))
    pen = draw.Draw(page)
    for y in (top, bottom):
        pen.line((0, (y-y0)*zoom, strip.width, (y-y0)*zoom), fill="#30c8ff")
    for n, r in enumerate(rows, 1):
        x = (r["x"]-left)*zoom
        pen.line((x, strip.height+18, x, page.height), fill="#ff3b30")
        pen.text((x-6, strip.height+3+(n % 2)*12), str(n), fill="black")
    layout.save(a.out, lambda f: page.save(f, kind))
    if a.csv:
        text = "x\n"+"".join(f"{r['x']}\n" for r in rows)
        layout.save(a.csv, lambda f: f.write(text.encode()))
    return {"image": [photo.width, photo.height], "band": [top, bottom], "marks": rows, "check": str(a.out),
            "note": "只是明暗条纹，树、窗缝和阴影也会被挑出来。对着检查图删改后再交给 solve"}


def main():
    p = argparse.ArgumentParser(description=__doc__+" 坐标 WGS84，命令行先纬度后经度。")
    sub = p.add_subparsers(dest="command", required=True)
    q = sub.add_parser("solve", help="由柱子横坐标和地图上的线求机位，离线")
    q.add_argument("--line", nargs="+", required=True, metavar="FILE|COORDS",
                   help="GeoJSON，或加引号的“纬度,经度 纬度,经度 …”。拆成多段的线会接起来")
    q.add_argument("--tag", action="append", metavar="KEY[=V1,V2]", help="只用带这种标签的线，如 railway=rail，可重复")
    q.add_argument("--join", type=float, default=3, help="端点相距多少米以内算相连，默认 3")
    q.add_argument("--max-lines", type=int, default=6, help="最多同时试几条互不相连的线，默认 6")
    q.add_argument("--width", type=float, required=True, help="原图宽度，像素")
    q.add_argument("--height", type=float, help="原图高度，只在给 --horizon-y 时需要")
    q.add_argument("--horizon-y", type=float, help="画面中间水平线的纵坐标。镜头明显仰俯时给")
    data = q.add_mutually_exclusive_group(required=True)
    data.add_argument("--x", type=float, nargs="+", help="各根柱子的横坐标，至少四个")
    data.add_argument("--marks", type=Path, help="CSV，表头 x，可选 y（量点纵坐标）和 k（第几根，全填或全空）")
    gap = q.add_mutually_exclusive_group(required=True)
    gap.add_argument("--spacing", type=float, nargs="+", help="间距，米。可给几个常见值分别试")
    gap.add_argument("--spacing-range", type=float, nargs=2, metavar=("LO", "HI"), help="间距范围，米")
    gap.add_argument("--spans", type=int, help="这条线正好是整座桥时，全桥等分成几跨")
    lens = q.add_mutually_exclusive_group()
    lens.add_argument("--fov", type=float, help="水平视场角，度")
    lens.add_argument("--focal35", type=float, help="35 mm 等效焦距")
    lens.add_argument("--fov-range", type=float, nargs=2, default=[20, 100], metavar=("LO", "HI"),
                      help="水平视场角范围，默认 20 100")
    q.add_argument("--landmark", type=float, nargs=3, action="append", metavar=("LAT", "LON", "X"),
                   help="有坐标的地标和它的横坐标，可重复")
    q.add_argument("--bearing", type=float, nargs=2, action="append", metavar=("AZ", "X"),
                   help="已知真方位的远处目标和它的横坐标，如太阳、远山，可重复")
    q.add_argument("--region", type=float, nargs=3, metavar=("LAT", "LON", "METRES"), help="机位的大致区域")
    q.add_argument("--heading", type=float, nargs=2, metavar=("LO", "HI"), help="朝向范围，从 LO 顺时针到 HI")
    q.add_argument("--missing", type=int, default=2, help="中间最多漏量几根，默认 2")
    q.add_argument("--wrong", type=int, default=1, help="最多几根是误认的，0 或 1，默认 1")
    q.add_argument("--tolerance", type=float, default=2, help="量点误差，像素，默认 2")
    q.add_argument("--position-error", type=float, default=.3, help="柱子偏离等距位置的误差，米，默认 0.3")
    q.add_argument("--min-distance", type=float, default=2, help="机位离线至少多远，米，默认 2")
    q.add_argument("--max-distance", type=float, default=2000, help="机位离线最多多远，米，默认 2000")
    q.add_argument("--top", type=int, default=8, help="最多列几组解，默认 8")
    q.add_argument("-o", "--out", type=Path, help="另存 JSON")
    q.add_argument("--geojson", type=Path, help="另存机位、范围和柱子位置")
    q.add_argument("--kml", type=Path, help="同上，供 Google Earth 使用")
    q.set_defaults(run=solve)
    q = sub.add_parser("marks", help="从照片一条横带里找可能的柱子，画检查图，需 Pillow")
    q.add_argument("photo", type=Path, help="本地照片，不会上传")
    q.add_argument("--band", type=int, nargs=2, required=True, metavar=("TOP", "BOTTOM"), help="横带的上下两行，选背景最干净的一段")
    q.add_argument("--columns", type=int, nargs=2, metavar=("LEFT", "RIGHT"), help="只看这段列")
    q.add_argument("--tone", choices=("auto", "dark", "light"), default="auto", help="柱子比背景暗还是亮，默认自动")
    q.add_argument("--min-width", type=float, default=3, help="柱子最细几像素，默认 3")
    q.add_argument("--max-width", type=float, default=80, help="柱子最粗几像素，默认 80")
    q.add_argument("--count", type=int, default=30, help="最多挑几根，默认 30")
    q.add_argument("--csv", type=Path, help="另存 solve 用的 CSV")
    q.add_argument("-o", "--out", type=Path, required=True, help="检查图，.png 或 .jpg")
    q.set_defaults(run=marks)
    a = p.parse_args()
    try:
        if a.command == "solve":
            for path in (a.out, a.geojson, a.kml):
                if path and path.exists():
                    raise ValueError(f"输出文件已存在 {path}")
        result = a.run(a)
        if a.command == "solve":
            write_outputs(a, result)
        print(json.dumps(result, ensure_ascii=False, allow_nan=False, indent=1))
    except (ValueError, OSError, KeyError, TypeError, ArithmeticError) as exc:
        p.error(str(exc))


if __name__ == "__main__":
    sys.exit(main())
