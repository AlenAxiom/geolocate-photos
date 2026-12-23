#!/usr/bin/env python3
"""按风机、烟囱、水塔等地物在画面里的横向排列，从点位表反查机位、朝向和焦距。离线计算，需 NumPy。"""
import argparse
import csv
import json
import math
import os
import sys
import time
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait
from pathlib import Path

import geo
import horizon
import overpass
import sites
import terrain
import towers

KEEP = 4000  # Distinct correspondences carried between blocks.
BLOCK = 384  # Camera sites solved together.


def tag_test(text):
    """Blank accepts every catalogue point. key=a,b follows osm_extract.py."""
    if not text:
        return lambda tags: True
    key, eq, values = text.partition("=")
    values = {v.strip() for v in values.split(",")} if eq else None
    if not key.strip() or values is not None and "" in values:
        raise ValueError("地物类别写成 键 或 键=值1,值2，如 generator:source=wind")
    return lambda tags: key.strip() in tags and (values is None or str(tags[key.strip()]) in values)


def middle(geom):
    """A footprint or outline stands for the object at the centre of its box."""
    if geom["type"] == "Point":
        return sites.position(geom["coordinates"])
    flat, stack = [], [geom["coordinates"]]
    while stack:
        item = stack.pop()
        if item and isinstance(item[0], (int, float)):
            flat.append(sites.position(item))
        else:
            stack.extend(item)
    lats, lons = zip(*flat)
    if max(lons)-min(lons) > 180:
        raise ValueError("跨 180° 经线的面请先换成点")
    return (min(lats)+max(lats))/2, (min(lons)+max(lons))/2


def catalogue(paths):
    rows, seen = [], set()
    for path in paths:
        if path.stat().st_size > 256 << 20:
            raise ValueError(f"{path.name} 大于 256 MiB，可先按范围或标签筛选")
        if path.suffix.lower() == ".csv":
            with path.open(encoding="utf-8-sig", newline="") as f:
                reader = csv.DictReader(f)
                if not {"lat", "lon"}.issubset(reader.fieldnames or []):
                    raise ValueError(f"{path.name} 需要带 lat,lon 表头")
                items = [(geo.point(float(r["lat"]), float(r["lon"])), r) for r in reader]
        else:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
            if data.get("type") != "FeatureCollection":
                raise ValueError(f"{path.name} 需要 GeoJSON FeatureCollection，或带 lat,lon 表头的 CSV")
            items = [(middle(f["geometry"]), dict(f.get("properties") or {}, id=f.get("id")))
                     for f in data["features"] if f.get("geometry")]
        for pos, tags in items:
            key = round(pos[0], 6), round(pos[1], 6)
            if key not in seen:
                seen.add(key)
                rows.append((pos, tags))
    if not rows:
        raise ValueError("点位表是空的。地图漏标也会得到空表，不能据此排除地点")
    return rows


def observations(a):
    if a.observations:
        with a.observations.open(encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f)
            if "x" not in (reader.fieldnames or []) or set(reader.fieldnames)-{"x", "height_px", "match", "name"}:
                raise ValueError("--observations 的表头为 x，可另加 height_px、match、name")
            rows = [(float(r["x"]), float(r["height_px"]) if r.get("height_px") else None,
                     (r.get("match") or "").strip()) for r in reader]
        if a.height_px or a.match:
            raise ValueError("--height-px 和 --match 只和 --x 同用")
    else:
        n = len(a.x)
        for name, column in (("--height-px", a.height_px), ("--match", a.match)):
            if column and len(column) not in ((1, n) if name == "--match" else (n,)):
                raise ValueError(f"{name} 须与 --x 一一对应")
        match = a.match or [""]
        rows = list(zip(a.x, a.height_px or [None]*n, match*n if len(match) == 1 else match))
    rows.sort()
    xs = [r[0] for r in rows]
    if len(rows) < 3 or len(set(xs)) < len(xs) or not all(0 <= x <= a.width for x in xs):
        raise ValueError("需要至少三个互不相同、落在图内的横坐标")
    if len(rows) > 40:
        raise ValueError("横坐标最多 40 个，可先用间距最有特点的一段")
    if not all(h is None or 0 < h < math.inf for _, h, _ in rows):
        raise ValueError("像高应为正数")
    return rows


class Matcher:
    def __init__(self, a, rows, points):
        self.np = np = terrain.optional("numpy")
        self.a, self.width = a, a.width
        self.cx = a.width/2 if a.cx is None else a.cx
        self.x = np.array([r[0] for r in rows])
        self.u, self.n = self.x-self.cx, len(rows)
        self.height = np.array([r[1] or 0. for r in rows])
        filters = sorted({r[2] for r in rows})
        self.kind = np.array([filters.index(r[2]) for r in rows])
        self.pos = np.array([p for p, _ in points])
        self.member = np.array([[t(tags) for _, tags in points] for t in map(tag_test, filters)])
        for name, found in zip(filters, self.member.any(axis=1)):
            if not found:
                raise ValueError(f"点位表里没有符合 {name} 的地物")
        used = self.member.any(axis=0)
        self.index = np.nonzero(used)[0]
        self.pos, self.member = self.pos[used], self.member[:, used]
        lat, lon = np.radians(self.pos).T
        self.sin, self.cos, self.lon = np.sin(lat), np.cos(lat), lon
        focal = np.array(towers.lenses(a))
        self.low, self.high = float(focal.min()), float(focal.max())
        # A coarse logarithmic grid only finds correspondences. The fit is continuous.
        count = max(1, math.ceil(math.log(self.high/self.low)/.08)) if self.high > self.low else 0
        self.focal = np.geomspace(self.low, self.high, count+1) if count else focal[:1]
        self.half = math.log(self.high/self.low)/count/2 if count else 0
        self.offset = np.arctan2(self.u[:, None], self.focal)
        self.free = 4 if self.high > self.low*1.000001 else 3
        need = self.n-a.missing
        if need < 3:
            raise ValueError("扣掉 --missing 后至少要剩三个能对上的地物")
        rarity = self.member.sum(axis=1)[self.kind]
        self.order = sorted(range(self.n), key=lambda k: (rarity[k], abs(k-(self.n-1)/2)))
        self.factorial = np.concatenate(([0.], np.cumsum(np.log(np.arange(1, len(self.pos)+self.n+2)))))
        self.salt = np.random.default_rng(7).integers(1, 2**63, (self.n,), dtype=np.uint64) | np.uint64(1)

    def polar(self, lat, lon, chosen):
        np = self.np
        lat, dl = np.radians(lat)[:, None], self.lon[chosen]-np.radians(lon)[:, None]
        s, c = np.sin(lat), np.cos(lat)
        y, x = np.sin(dl)*self.cos[chosen], c*self.sin[chosen]-s*self.cos[chosen]*np.cos(dl)
        cosine = s*self.sin[chosen]+c*self.cos[chosen]*np.cos(dl)
        return geo.R*np.arctan2(np.hypot(x, y), cosine), np.arctan2(y, x)

    def block(self, lat, lon, spacing):
        """Correspondences that some camera within one spacing of these sites could see."""
        np, a = self.np, self.a
        mid = float(lat.mean()), float(lon.mean())
        reach = a.max_km*1000
        # Conservative box, then exact distances.
        extent = max(geo.distance(mid, (float(p), float(q))) for p, q in
                     ((lat.min(), lon.min()), (lat.min(), lon.max()), (lat.max(), lon.min()), (lat.max(), lon.max())))
        far = self.polar(np.array([mid[0]]), np.array([mid[1]]), slice(None))[0][0]
        chosen = np.nonzero(far <= reach+extent)[0]
        if len(chosen) < self.n-a.missing:
            return None
        dist, az = self.polar(lat, lon, chosen)
        seen = (dist <= reach) & (dist >= a.min_km*1000)
        enough = seen.sum(axis=1) >= self.n-a.missing
        if not enough.any():
            return None
        seen &= enough[:, None]
        tables = []
        for members in self.member[:, chosen]:
            i, j = np.nonzero(seen & members)
            angle = az[i, j] % math.tau
            # Copies either side of north make neighbours contiguous.
            lo, hi = np.nonzero(angle < 1.6)[0], np.nonzero(angle > math.tau-1.6)[0]
            pick = np.concatenate((np.arange(len(i)), lo, hi))
            angle = np.concatenate((angle, angle[lo]+math.tau, angle[hi]-math.tau))
            key = i[pick]*20.+angle
            order = np.argsort(key)
            tables.append((np.append(key[order], np.inf), i[pick][order], j[pick][order], i, j))
        found = []
        for ref in self.order[:a.missing+1]:
            hit = self.sweep(ref, tables, dist, az, spacing)
            if hit is not None:
                found.append(hit)
        if not found:
            return None
        site, ids, focal, quality = (np.concatenate(v) for v in zip(*found))
        # In an open area the fit may slide freely, so one start per correspondence
        # is enough. Along roads every listed site has to keep its own.
        code = ((ids+2).astype(np.uint64)*self.salt).sum(axis=1)
        if not a.open_area:
            code += (site+1).astype(np.uint64)*np.uint64(0x9E3779B97F4A7C15)
        order = np.lexsort((quality, code))
        first = np.r_[True, code[order][1:] != code[order][:-1]]
        order = order[first]
        if len(order) > 20000:
            order = order[np.argsort(quality[order])[:20000]]
        return dist, az, chosen, site[order], ids[order], focal[order]

    def sweep(self, ref, tables, dist, az, spacing):
        np, a = self.np, self.a
        _, _, _, i, j = tables[self.kind[ref]]
        if not len(i):
            return None
        f = np.tile(np.arange(len(self.focal)), len(i))
        i, anchor = np.repeat(i, len(self.focal)), np.repeat(j, len(self.focal))
        ids = np.full((len(i), self.n), -1, dtype=np.int64)
        ids[:, ref] = anchor
        lost, quality = np.zeros(len(i), dtype=int), np.zeros(len(i))
        for k in (k for k in self.order if k != ref):
            key, owner, member = tables[self.kind[k]][:3]
            da, aa = dist[i, anchor], az[i, anchor]
            turn = self.offset[k, f]-self.offset[ref, f]
            target = i*20.+(aa+turn) % math.tau
            at = np.searchsorted(key, target)
            u2, r2 = self.u[k]/self.focal[f], self.u[ref]/self.focal[f]
            pixel = 1.5*a.tolerance_px/self.focal[f]*np.hypot(1/(1+u2*u2), 1/(1+r2*r2))
            pixel += self.half*np.abs(u2/(1+u2*u2)-r2/(1+r2*r2))
            best, choice = np.full(len(i), np.inf), np.full(len(i), -1)
            # Two readings may share an object for now. review() separates them after the fit.
            for near in (at-1, at):
                inside = (near >= 0) & (near < len(owner))
                near = np.where(inside, near, 0)
                j = member[near] if len(member) else np.zeros(len(i), dtype=int)
                inside &= owner[near] == i if len(owner) else False
                dk = dist[i, j]
                # Inversion: moving the camera by s changes the angle between two
                # points by at most s*|pq|/(dp*dq), to first order.
                gap = np.sqrt(np.maximum(0, dk*dk+da*da-2*dk*da*np.cos(turn)))
                limit = pixel+spacing*gap/(dk*da)
                error = (np.where(inside, key[near], np.inf)-target)/limit
                cost = error*error
                if self.height[k] and self.height[ref] and self.kind[k] == self.kind[ref]:
                    expected = self.height[ref]*da/dk
                    slack = 3*a.height_error_px*np.hypot(1, da/dk)+expected*spacing*(1/da+1/dk)
                    ratio = (expected-self.height[k])/slack
                    cost = np.maximum(cost, ratio*ratio)
                better = inside & (cost <= 1) & (cost < best)
                best, choice = np.where(better, cost, best), np.where(better, j, choice)
            ids[:, k] = choice
            missed = choice < 0
            lost += missed
            quality += np.where(missed, 1, best)
            keep = lost <= a.missing
            if not keep.any():
                return None
            i, anchor, f, ids, lost, quality = (v[keep] for v in (i, anchor, f, ids, lost, quality))
        return i, ids, self.focal[f], quality

    def model(self, q, east, north, valid):
        """Pixels, their derivatives and depth. q = east, north, heading, log focal, log heights."""
        np = self.np
        c, s, f = np.cos(q[:, 2:3]), np.sin(q[:, 2:3]), np.exp(q[:, 3:4])
        e, n = east-q[:, :1], north-q[:, 1:2]
        right, z = e*c-n*s, np.maximum(e*s+n*c, 1.)
        t = right/z
        px = f*t
        jac = np.zeros((len(q), 2*self.n, q.shape[1]))
        jac[:, :self.n, 0], jac[:, :self.n, 1] = f*(t*s-c)/z, f*(t*c+s)/z
        jac[:, :self.n, 2], jac[:, :self.n, 3] = -f*(1+t*t), px
        res = np.zeros((len(q), 2*self.n))
        res[:, :self.n] = px-self.u
        for m in range(q.shape[1]-4):
            on = (self.height > 0) & (self.kind == self.tall[m])
            h = np.where(on, np.exp(q[:, 4+m:5+m])*f/z, 0)
            w = self.a.tolerance_px/self.a.height_error_px
            res[:, self.n:] += w*np.where(on, h-self.height, 0)
            for column, value in ((0, h*s/z), (1, h*c/z), (2, -h*t), (3, h), (4+m, h)):
                jac[:, self.n:, column] += w*value
        mask = np.concatenate((valid, valid), axis=1)
        return res*mask, jac*mask[:, :, None], z

    def fit(self, q, east, north, valid, leash, rounds=12):
        np = self.np
        if self.free == 3:
            q[:, 3] = math.log(self.focal[0])
        damping = np.full(len(q), 1.e-3)
        scale = np.array([100., 100., .01, .02]+[.05]*(q.shape[1]-4))
        pull = self.a.tolerance_px/3/leash if leash else 0

        def cost(res, q):
            return (res*res).sum(axis=1)+pull*pull*(q[:, 0]**2+q[:, 1]**2)
        res, jac, _ = self.model(q, east, north, valid)
        now = cost(res, q)
        for _ in range(rounds):
            js = jac*scale
            if self.free == 3:
                js[:, :, 3] = 0
            h = np.einsum("kij,kil->kjl", js, js)
            g = np.einsum("kij,ki->kj", js, res)
            for axis in (0, 1):
                h[:, axis, axis] += (pull*scale[axis])**2
                g[:, axis] += pull*pull*q[:, axis]*scale[axis]
            d = np.arange(q.shape[1])
            h[:, d, d] += damping[:, None]*h[:, d, d]+1.e-6
            step = -np.linalg.solve(h, g[:, :, None])[:, :, 0]*scale
            step[:, :2] = np.clip(step[:, :2], -2000, 2000)
            step[:, 2:] = np.clip(step[:, 2:], -.3, .3)
            trial = q+step
            trial[:, 3] = np.clip(trial[:, 3], math.log(self.low), math.log(self.high))
            r2, j2, _ = self.model(trial, east, north, valid)
            new = cost(r2, trial)
            good = new < now
            q[good], res[good], jac[good], now[good] = trial[good], r2[good], j2[good], new[good]
            damping = np.where(good, damping*.2, damping*8)
        return q

    def start(self, bearing, valid, focal, dist):
        np = self.np
        off = np.arctan2(self.u, focal[:, None])
        turn = np.where(valid, np.exp(1j*(bearing-off)), 0).sum(axis=1)
        q = np.zeros((len(focal), 4+len(self.tall)))
        q[:, 2], q[:, 3] = np.angle(turn), np.log(focal)
        for m, kind in enumerate(self.tall):
            on = valid & (self.height > 0) & (self.kind == kind)
            size = np.where(on, self.height*dist*np.cos(off), 0).sum(axis=1)/np.maximum(1, on.sum(axis=1))
            q[:, 4+m] = np.log(np.maximum(size/focal, 1.e-3))
        return q

    @property
    def tall(self):
        return sorted({int(k) for k, h in zip(self.kind, self.height) if h > 0})

    def score(self, res, valid, extra):
        """An unmatched reading costs the full limit. Catalogued objects without a
        reading may be hidden or newer than the photo, at an unknown rate. Integrating
        that rate out leaves n! e!/(n+e+1)! for n matches and e unexplained objects."""
        np, a = self.np, self.a
        n = valid.sum(axis=1)
        if a.complete:
            cost = extra*a.max_rmse_px**2
        else:
            total = self.factorial
            cost = 2*(total[n+extra+1]-total[n]-total[extra]-np.log(n+1))*(a.tolerance_px/2)**2
        return np.sqrt(((res*res).sum(axis=1)+(self.n-n)*a.max_rmse_px**2+cost)/self.n)

    def solve(self, lat, lon, number, spacing):
        """Fit every correspondence of a block and return compact records."""
        np, a = self.np, self.a
        hit = self.block(lat, lon, spacing)
        if hit is None:
            return []
        dist, az, chosen, site, ids, focal = hit
        records = []
        for part in range(0, len(site), 4096):
            s, group, f = site[part:part+4096], ids[part:part+4096], focal[part:part+4096]
            for again in range(3):
                valid = group >= 0
                j = np.maximum(group, 0)
                d, bearing = dist[s[:, None], j], az[s[:, None], j]
                if again == 0:
                    q = self.start(bearing, valid, f, d)
                q = self.fit(q, d*np.sin(bearing), d*np.cos(bearing), valid, spacing, 5 if again == 0 else 10)
                res, _, z = self.model(q, d*np.sin(bearing), d*np.cos(bearing), valid)
                rmse = np.sqrt((res*res).sum(axis=1)/valid.sum(axis=1))
                good = rmse <= a.max_rmse_px*(3 if again < 2 else 1)
                good &= (np.hypot(q[:, 0], q[:, 1]) <= a.max_shift_m) & (z > 1).all(axis=1)
                if a.object_m and self.tall:
                    size = np.exp(q[:, 4:])
                    good &= ((size >= a.object_m[0]) & (size <= a.object_m[1])).all(axis=1)
                s, group, q, res, valid, d = (v[good] for v in (s, group, q, res, valid, d))
                if not len(s):
                    break
                extra, revised = self.review(s, q, dist, az, chosen, group)
                if again < 2:
                    group = revised
                    keep = (group >= 0).sum(axis=1) >= self.n-a.missing
                    s, group, q = s[keep], group[keep], q[keep]
                    if not len(s):
                        break
            if not len(s):
                continue
            value = self.score(res, valid, extra)
            for k in np.argsort(value)[:KEEP]:
                records.append((float(value[k]), tuple(int(chosen[v]) if v >= 0 else -1 for v in group[k]),
                                float(lat[s[k]]), float(lon[s[k]]), int(number[s[k]]), q[k].tolist(), int(extra[k])))
        return records

    def review(self, s, q, dist, az, chosen, group):
        """Reassign each observation to its nearest prediction, and count unexplained objects."""
        np, a = self.np, self.a
        extra, revised = np.zeros(len(s), dtype=int), np.full_like(group, -1)
        members = self.member[:, chosen]
        for start in range(0, len(s), 512):
            w = slice(start, start+512)
            d, b = dist[s[w]], az[s[w]]
            e, n = d*np.sin(b)-q[w, :1], d*np.cos(b)-q[w, 1:2]
            c, t = np.cos(q[w, 2:3]), np.sin(q[w, 2:3])
            z, f = e*t+n*c, np.exp(q[w, 3:4])
            ahead = (z > 1) & (d <= a.max_km*1000) & (d >= a.min_km*1000)
            px = np.where(ahead, f*(e*c-n*t)/np.where(ahead, z, 1), np.inf)
            reach = a.max_rmse_px*2
            taken = np.zeros(px.shape, dtype=bool)
            rows = np.arange(len(px))
            for k in range(self.n):
                gap = np.where(members[self.kind[k]] & ~taken, np.abs(px-self.u[k]), np.inf)
                if self.height[k]:
                    m = 4+self.tall.index(self.kind[k])
                    size = np.exp(q[w, m:m+1])*f/np.where(ahead, z, 1)
                    gap = np.hypot(gap, (size-self.height[k])*a.tolerance_px/a.height_error_px)
                j = gap.argmin(axis=1)
                ok = gap[rows, j] <= reach
                revised[w, k] = np.where(ok, j, -1)
                taken[rows[ok], j[ok]] = True
            old = np.maximum(group[w], 0)
            deepest = np.where(group[w] >= 0, d[rows[:, None], old], 0).max(axis=1)
            close = np.abs(px[:, :, None]-self.u).min(axis=2) <= reach
            inside = (px >= -self.cx) & (px <= self.width-self.cx) & (d <= deepest[:, None]*1.02)
            extra[w] = (inside & ~close).sum(axis=1)
        return extra, revised


def blocks(a):
    """Spatially compact blocks of camera sites, and their count."""
    np = terrain.optional("numpy")
    if a.open_area:
        south, west, north, east = sites.bbox_ok(a.bbox)
        dy = math.degrees(a.spacing_m/geo.R)
        side = max(4, min(int(BLOCK**.5), int(a.max_km*500/a.spacing_m)))
        rows = max(1, math.ceil((north-south)/dy))
        for top in range(0, rows, side):
            lats = north-(np.arange(top, min(rows, top+side))+.5)*(north-south)/rows
            dx = dy/math.cos(math.radians(max(abs(lats[0]), abs(lats[-1]))))
            cols = max(1, math.ceil((east-west)/dx))
            for left in range(0, cols, side):
                lons = west+(np.arange(left, min(cols, left+side))+.5)*(east-west)/cols
                lat, lon = (v.ravel() for v in np.meshgrid(lats, lons, indexing="ij"))
                yield lat, lon, np.full(len(lat), -1), None
        return
    listed = []
    for site in sites.candidates(a):
        listed.append(site)
        if len(listed) > 3_000_000:
            raise ValueError("候选机位超过 300 万处，可分区运行或加大 --spacing-m")
    cell = a.max_km/4/111
    order = sorted(range(len(listed)), key=lambda i: (math.floor(listed[i].lat/cell), math.floor(listed[i].lon/cell)))
    start = 0
    while start < len(order):
        end = start+1
        first = listed[order[start]]
        home = math.floor(first.lat/cell), math.floor(first.lon/cell)
        while end < len(order) and end-start < BLOCK:
            s = listed[order[end]]
            if (math.floor(s.lat/cell), math.floor(s.lon/cell)) != home:
                break
            end += 1
        chunk = order[start:end]
        yield (np.array([listed[i].lat for i in chunk]), np.array([listed[i].lon for i in chunk]),
               np.array(chunk), listed)
        start = end


WORKER = None


def prepare(a, rows, points):
    global WORKER
    WORKER = Matcher(a, rows, points)


def work(job):
    lat, lon, number, spacing = job
    np = WORKER.np
    with np.errstate(divide="ignore", invalid="ignore", over="ignore"):
        return len(lat), WORKER.solve(lat, lon, number, spacing)


def reach(a):
    """Farthest a camera can be from its nearest sample."""
    return a.spacing_m/math.sqrt(2) if a.open_area else a.max_shift_m


def search(a, rows, points):
    listed, spacing, best, counts = [None], reach(a), {}, dict(sites=0, fits=0)
    began = last = time.monotonic()

    def jobs():
        for lat, lon, number, source in blocks(a):
            listed[0] = source
            yield lat, lon, number, spacing

    def merge(results):
        nonlocal best, last
        for count, records in results:
            counts["sites"] += count
            counts["fits"] += len(records)
            for r in records:
                old = best.get(r[1])
                if old is None or r[0] < old[0]:
                    best[r[1]] = r
            if len(best) > 3*KEEP:
                best = {r[1]: r for r in sorted(best.values())[:KEEP]}
            if a.progress and time.monotonic()-last > 10:
                last = time.monotonic()
                lead = min(best.values())[0] if best else math.inf
                print(f"已比较 {counts['sites']} 处机位，{len(best)} 组对应，首位 {lead:.2f}，"
                      f"{last-began:.0f} 秒", file=sys.stderr)

    prepare(a, rows, points)
    if a.jobs == 1:
        merge(map(work, jobs()))
    else:
        with ProcessPoolExecutor(a.jobs, initializer=prepare, initargs=(a, rows, points)) as pool:
            pending = set()
            for job in jobs():
                pending.add(pool.submit(work, job))
                if len(pending) >= 8*a.jobs:
                    done, pending = wait(pending, return_when=FIRST_COMPLETED)
                    merge(p.result() for p in done)
            merge(p.result() for p in pending)
    counts.update(correspondences=len(best), elapsed_s=round(time.monotonic()-began, 2))
    return sorted(best.values()), listed[0], counts


def describe(m, record, points, source):
    """Polish without the pull towards the sampled site, then list every match."""
    np, a = m.np, m.a
    _, ids, lat, lon, number, q, extra = record
    ids = np.array(ids)
    valid = (ids >= 0)[None]
    pick = np.maximum(ids, 0)
    dist, az = m.polar(np.array([lat]), np.array([lon]), pick)
    east, north = dist*np.sin(az), dist*np.cos(az)
    base = np.array([q])
    free = m.fit(base.copy(), east, north, valid, 0, 25)
    if math.hypot(*free[0, :2]) <= a.max_shift_m:
        base = free
    res, jac, z = m.model(base, east, north, valid)
    q = base[0]
    shift = math.hypot(q[0], q[1])
    here = geo.project((lat, lon), math.degrees(math.atan2(q[0], q[1])), shift)
    focal = math.exp(q[3])
    # Convergence of meridians between the sampled site and the fitted one.
    heading = math.degrees(q[2])+(here[1]-lon)*math.sin(math.radians(lat))
    count = int(valid.sum())
    normal = jac[0].T @ jac[0]
    if m.free == 3:
        normal[3, :] = normal[:, 3] = 0
        normal[3, 3] = 1
    unknown = m.free+len(m.tall)
    data = count+int((valid[0] & (m.height > 0)).sum())
    try:
        spread = math.sqrt(np.trace(np.linalg.inv(normal)[:2, :2])) if data >= unknown else math.inf
    except (np.linalg.LinAlgError, ValueError):
        spread = math.inf
    matches = []
    for k in range(m.n):
        row = {"x": float(m.x[k])}
        if valid[0, k]:
            tags = points[m.index[ids[k]]][1]
            spot = tuple(map(float, m.pos[ids[k]]))
            row.update(id=str(tags.get("osm_id") or tags.get("source_id") or tags.get("id") or m.index[ids[k]]),
                       name=str(tags.get("name") or tags.get("ref") or ""), **geo.coords(spot),
                       distance_m=round(geo.distance(here, spot), 1), azimuth_deg=round(geo.bearing(here, spot), 4),
                       predicted_x=round(float(m.x[k]+res[0, k]), 2), residual_px=round(float(res[0, k]), 2))
            if m.height[k]:
                w = a.tolerance_px/a.height_error_px
                row.update(height_px=float(m.height[k]), residual_height_px=round(float(res[0, m.n+k]/w), 2))
        else:
            row["missing"] = True
        matches.append(row)
    fov = math.degrees(math.atan2(m.width-m.cx, focal)+math.atan2(m.cx, focal))
    out = dict(geo.coords(here), heading_deg=round(heading % 360, 4), fov_deg=round(fov, 3), focal_px=round(focal, 2),
               score=round(float(m.score(res, valid, np.array([extra]))[0]), 3),
               rmse_px=round(math.sqrt(float((res[0, :m.n]**2).sum())/count), 3),
               matched=count, unexplained=extra, position_m_per_px=round(spread, 1) if spread < 1e5 else None,
               spare_readings=data-unknown)
    if m.tall:
        out["object_height_m"] = [round(math.exp(v), 1) for v in q[4:]]
    if source is not None:
        s = source[number]
        out.update(source_id=s.source_id, site_name=s.name, shift_m=round(shift, 1))
    out["matches"] = matches
    return out


def warnings(m, ranking, counts):
    a, notes = m.a, ["地图可能漏标、错位或含拍摄后才建的地物。排列相近的地点会同时上榜，需用山脊、道路或影像再分"]
    if not ranking:
        return [f"没有找到符合条件的机位。可加 --missing 1、放宽 --max-rmse-px 或 --max-km、减小 --spacing-m。{notes[0]}"]
    top = ranking[0]
    if top["spare_readings"] <= 1:
        notes.append("读数刚够定出机位，几乎没有富余，误差小不能说明对应正确。可多量几个地物或固定焦距")
    rivals = [r for r in ranking[1:] if r["score"] < 1.5*top["score"]+.5]
    if rivals:
        notes.append(f"还有 {len(rivals)} 处与首位误差接近，横坐标本身分不开它们")
    if m.free == 4 and not 1.01*m.low < top["focal_px"] < .99*m.high:
        notes.append("首位焦距落在搜索范围边缘，可放宽 --fov 或 --focal-px")
    nearest = min(p["distance_m"] for p in top["matches"] if "distance_m" in p)
    if nearest < 4*reach(a):
        notes.append(f"首位最近的地物只有 {nearest:.0f} 米，采样偏疏，可能漏掉其他机位。可把 --spacing-m 减到 {max(5, nearest/6):.0f} 左右")
    if top["unexplained"]:
        notes.append(f"首位视野内还有 {top['unexplained']} 个点位没有对应的横坐标，可能被遮挡、未建成或照片里漏量，也可能是假匹配")
    return notes


def run(a):
    rows, points = observations(a), catalogue(a.catalogue)
    for name, value, low in (("--tolerance-px", a.tolerance_px, .1), ("--height-error-px", a.height_error_px, .1),
                             ("--max-rmse-px", a.max_rmse_px, .1), ("--max-km", a.max_km, .05)):
        if not low <= value <= 1000:
            raise ValueError(f"{name} 须在 {low}–1000 之间")
    if not 0 <= a.min_km < a.max_km or a.missing < 0 or a.top < 1 or not 1 <= a.jobs <= 64:
        raise ValueError("需要 0 ≤ --min-km < --max-km，--missing 非负，--top 至少为 1，--jobs 为 1–64")
    if a.object_m and not (0 < a.object_m[0] < a.object_m[1] and any(r[1] for r in rows)):
        raise ValueError("--object-m 需要递增的正数，并同时给出像高")
    if a.width <= 0 or not math.isfinite(a.cx or 0):
        raise ValueError("--width 须为正，--cx 须为有限数")
    a.open_area = bool(a.bbox and not (a.sites or a.features or a.mask))
    if a.max_shift_m is None:
        a.max_shift_m = max(2000, 4*a.spacing_m) if a.open_area else a.spacing_m
    if not 0 < a.max_shift_m < math.inf:
        raise ValueError("--max-shift-m 须为正数")
    found, source, counts = search(a, rows, points)
    ranking = []
    for record in found:
        item = describe(WORKER, record, points, source)
        spot = item["lat"], item["lon"]
        if a.open_area and not sites.inside(*spot, a.bbox):
            continue
        if any(geo.distance(spot, (r["lat"], r["lon"])) < a.separation_m for r in ranking):
            continue
        ranking.append(item)
        if len(ranking) >= a.top:
            break
    counts["catalogue"] = len(points)
    return {"width": a.width, "ranking": ranking, "counts": counts, "warnings": warnings(WORKER, ranking, counts)}


def export(result, fmt):
    ranking = result["ranking"]
    if fmt == "json":
        return json.dumps(result, ensure_ascii=False, allow_nan=False)
    flat = [{k: v for k, v in r.items() if k not in ("matches", "object_height_m")} for r in ranking]
    if fmt == "csv":
        lines = [",".join(["lat", "lon", "source_id", "name", "heading_deg", "fov_deg", "score", "rmse_px", "unexplained"])]
        for i, r in enumerate(flat, 1):
            lines.append(",".join(map(str, (r["lat"], r["lon"], f"rank/{i}", f"候选{i}", r["heading_deg"], r["fov_deg"],
                                            r["score"], r["rmse_px"], r["unexplained"]))))
        return "\n".join(lines)+"\n"
    features = []
    for i, (r, attrs) in enumerate(zip(ranking, flat), 1):
        here = [r["lon"], r["lat"]]
        attrs = {k: v for k, v in attrs.items() if k not in ("lat", "lon") and v is not None}
        features.append(overpass.feature("Point", here, dict(attrs, rank=i, name=f"候选 {i} · {r['score']:.2f}")))
        for p in r["matches"]:
            if "lat" in p:
                features.append(overpass.feature("LineString", [here, [p["lon"], p["lat"]]],
                                                 {"rank": i, "name": f"候选 {i} → {p['id']}", "x": p["x"],
                                                  "residual_px": p["residual_px"]}))
    if fmt == "kml":
        return overpass.as_kml(features, "地物排列反查机位", "；".join(result["warnings"]))
    return json.dumps({"type": "FeatureCollection", "features": features, "counts": result["counts"],
                       "warnings": result["warnings"]}, ensure_ascii=False, allow_nan=False)


def parser():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("catalogue", type=Path, nargs="+",
                   help="点位表，可给多个。GeoJSON（overpass.py、osm_extract.py 的输出）或带 lat,lon 表头的 CSV，面取中心")
    look = p.add_argument_group("照片读数")
    look.add_argument("--width", type=int, required=True, help="图宽，像素")
    data = look.add_mutually_exclusive_group(required=True)
    data.add_argument("--x", type=float, nargs="+", help="各地物中轴的横坐标，至少三个，左右次序不限")
    data.add_argument("--observations", type=Path, help="CSV，表头 x，可加 height_px、match")
    look.add_argument("--height-px", type=float, nargs="+", help="与 --x 对应的像高，同类地物按等高处理")
    look.add_argument("--object-m", type=float, nargs=2, metavar=("MIN", "MAX"),
                      help="量过像高的地物实际高多少米，如风机轮毂 60 160，用来去掉离谱的解")
    look.add_argument("--match", nargs="+", help="各地物的类别，如 generator:source=wind man_made=chimney，只给一个则共用")
    look.add_argument("--cx", type=float, help="主点横坐标，默认图宽一半，裁切后可在图外")
    look.add_argument("--missing", type=int, default=0, help="容许几个横坐标在点位表里没有对应，默认 0")
    look.add_argument("--complete", action="store_true", help="视野里的同类地物已全部量过，没对上的点位改为逐个重扣")
    lens = look.add_mutually_exclusive_group()
    lens.add_argument("--fov", type=float, nargs="+", help="水平视场角的单值或起止，默认 20 100")
    lens.add_argument("--focal-px", type=float, nargs="+", help="焦距像素的单值或起止")
    look.add_argument("--tolerance-px", type=float, default=4, help="读数和点位合起来的横向误差，默认 4 像素")
    look.add_argument("--height-error-px", type=float, default=3, help="像高的误差，默认 3 像素")
    where = p.add_argument_group("候选机位（同 sites.py）")
    sites.add_args(where)
    where.add_argument("--max-shift-m", type=float, help="拟合后离采样点最远多少米，沿线和列表默认等于 --spacing-m，区域网格不限")
    where.add_argument("--min-km", type=float, default=.1, help="地物离镜头的最近距离，默认 0.1 km")
    where.add_argument("--max-km", type=float, default=12, help="地物离镜头的最远距离，默认 12 km")
    p.add_argument("--max-rmse-px", type=float, default=8, help="保留误差不超过多少像素的解，默认 8")
    p.add_argument("--separation-m", type=float, default=300, help="榜单里相距不足多少米的只留最好一处，默认 300")
    p.add_argument("--jobs", type=int, default=max(1, min(8, (os.cpu_count() or 2)-2)), help="并行进程数，默认 %(default)s")
    p.add_argument("--progress", action="store_true", help="向标准错误报告进度")
    p.add_argument("--top", type=int, default=20, help="展示几处，默认 20")
    p.add_argument("--format", choices=("json", "csv", "geojson", "kml"), default="json",
                   help="CSV 可直接交给 scan.py --sites 比山脊")
    p.add_argument("-o", "--output", help="新文件，默认标准输出")
    return p


def main():
    p = parser()
    a = p.parse_args()
    try:
        if a.output not in (None, "-") and Path(a.output).exists():
            raise ValueError("输出文件已存在，请换用新的 -o 路径")
        overpass.write(export(run(a), a.format), a.output)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, ArithmeticError, csv.Error) as exc:
        p.error(f"搜索失败。{exc}")
    except KeyboardInterrupt:
        p.exit(130, "已中断。可缩小范围或收窄 --fov 后重试。\n")


if __name__ == "__main__":
    main()
