#!/usr/bin/env python3
"""把远山、有坐标的地物和道路曲线放在一起，联合解算机位、朝向、俯仰、滚转和视场角。"""
import argparse
import json
import math
from pathlib import Path

import geo
import horizon
import terrain

# Unknowns: east and north offsets in metres, eye elevation, heading, log focal, pitch, roll.
STEPS = (1., 1., .2, .01, 1.e-4, .01, .01)
SCALE = (20., 20., 2., 1., .03, 1., 1.)
GROUP_CAP = 20  # Neighbouring samples of one curve are correlated.
KINDS = {"points": "点", "lines": "线", "ridges": "山脊"}


def number(value, name, low=-math.inf, high=math.inf):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high \
            or not math.isfinite(value):
        raise ValueError(f"{name} 须为 {low:g} 到 {high:g} 之间的数" if math.isfinite(low+high)
                         else f"{name} 须为有效的数")
    return float(value)


def known(item, allowed, name):
    """A misspelt key would otherwise silently drop an observation or prior."""
    if not isinstance(item, dict):
        raise ValueError(f"{name} 应是 JSON 对象")
    extra = sorted(set(item)-set(allowed))
    if extra:
        raise ValueError(f"{name} 有无法识别的字段 {'、'.join(extra)}，可用 {'、'.join(allowed)}")


def pixel_list(item, folder, name):
    pixels = item.get("pixels")
    if isinstance(pixels, str):
        with (folder/pixels).open(encoding="utf-8-sig", newline="") as f:
            pixels = horizon.parse_points(f)
    if not isinstance(pixels, list) or len(pixels) < 2 or any(len(p) != 2 for p in pixels):
        raise ValueError(f"{name} 的 pixels 需要至少两个 [x, y]，或一个 x,y 两列的 CSV 文件名")
    return [[number(v, f"{name} 的像素坐标") for v in p] for p in pixels]


class Problem:
    def __init__(self, data, folder, dem, args):
        self.np = np = terrain.optional("numpy")
        self.dem, self.refraction = dem, args.refraction
        self.effective = geo.R/(1-args.refraction)
        known(data, ("width", "height", "cx", "cy", "camera", "points", "lines", "ridges"), "观测文件")
        self.width = number(data.get("width"), "width", 1, 1e6)
        self.height = number(data.get("height"), "height", 1, 1e6)
        self.cx = number(data.get("cx", self.width/2), "cx")
        self.cy = number(data.get("cy", self.height/2), "cy")
        self.map_m = number(args.map_error_m, "--map-error-m", .01, 1000)
        self.dem_m = number(args.dem_error_m, "--dem-error-m", .01, 1000)
        self.pixel = number(args.pixel_error, "--pixel-error", .01, 1000)
        self.read_camera(data.get("camera"))
        self.groups, self.skipped = [], {}
        for kind in KINDS:
            items = data.get(kind, [])
            if not isinstance(items, list):
                raise ValueError(f"{kind} 应是列表")
            if kind == "points":
                self.add_points(items)
            for i, item in enumerate(items if kind != "points" else []):
                self.add_curve(kind, item, item.get("name", f"{KINDS[kind]}{i+1}")
                               if isinstance(item, dict) else kind, folder)
        names = [g["name"] for g in self.groups]
        if len(set(names)) != len(names):
            raise ValueError("各组观测的 name 不能重复")
        used = [g for g in self.groups if g["use"]]
        count = sum(2*len(g["pixels"]) if g["kind"] == "points" else len(g["pixels"]) for g in used)
        if count < 5:
            raise ValueError("参与拟合的观测太少，至少需要五个独立读数。可补远山轮廓、屋角、塔基或道路边线")

    def read_camera(self, c):
        known(c or {}, ("starts", "search_m", "agl_m", "agl_error_m", "elevation_m", "heading", "fov",
                        "path", "path_error_m"), "camera")
        starts = (c or {}).get("starts")
        if not isinstance(starts, list) or not starts:
            raise ValueError("camera.starts 需要至少一个 [纬度, 经度]")
        self.starts = [geo.point(*(number(v, "camera.starts") for v in p)) for p in starts]
        self.search = number(c.get("search_m", 200), "camera.search_m", 1, 20000)
        self.elevation = c.get("elevation_m")
        if self.elevation is not None:
            self.elevation = number(self.elevation, "camera.elevation_m", -500, 20000)
        self.agl = number(c.get("agl_m", 1.6), "camera.agl_m", -100, 20000)
        self.agl_error = number(c.get("agl_error_m", 1 if self.elevation is not None else 3),
                                "camera.agl_error_m", .01, 10000)
        self.heading = c.get("heading")
        if self.heading is not None:
            self.heading = number(self.heading, "camera.heading", -360, 360) % 360
        self.fov = c.get("fov")
        if self.fov is not None:
            self.fov = number(self.fov, "camera.fov", 1, 170)
        self.path = [geo.point(*(number(v, "camera.path") for v in p[:2])) for p in c.get("path") or []]
        self.path_error = number(c.get("path_error_m", 5), "camera.path_error_m", .1, 1000)

    def sigma(self, item, key, default):
        return number(item.get(key, default), key, .01, 1000)

    def add_points(self, items):
        rows = {True: [], False: []}
        for i, item in enumerate(items):
            name = f"第 {i+1} 个点"
            known(item, ("name", "lat", "lon", "elevation_m", "height_m", "x", "y", "map_error_m",
                         "z_error_m", "pixel_error", "use"), name)
            site = geo.point(number(item.get("lat"), name+" lat"), number(item.get("lon"), name+" lon"))
            z = item.get("elevation_m")
            measured = z is not None
            z = number(z, name+" elevation_m") if measured else self.dem.sample(*site)
            z += number(item.get("height_m", 0), name+" height_m")
            rows[item.get("use", True) is not False].append(
                (item.get("name", name), *site, z, number(item.get("x"), name+" x"), number(item.get("y"), name+" y"),
                 self.sigma(item, "map_error_m", self.map_m),
                 self.sigma(item, "z_error_m", self.map_m if measured else self.dem_m),
                 self.sigma(item, "pixel_error", self.pixel)))
        for use, values in rows.items():
            if values:
                a = self.np.array([v[1:] for v in values], dtype=float)
                self.groups.append({"name": "点" if use else "留出的点", "kind": "points", "use": use,
                                    "labels": [v[0] for v in values], "world": a[:, :3], "pixels": a[:, 3:5],
                                    "map": a[:, 5], "z": a[:, 6], "px": a[:, 7]})

    def add_curve(self, kind, item, name, folder):
        np = self.np
        common = ("name", "pixels", "pixel_error", "z_error_m", "use")
        known(item, common+(("path", "height_m", "map_error_m") if kind == "lines" else ("min_km", "max_km")), name)
        group = {"name": name, "kind": kind, "use": item.get("use", True) is not False,
                 "pixels": np.array(pixel_list(item, folder, name)),
                 "px": self.sigma(item, "pixel_error", self.pixel)}
        if kind == "ridges":
            low = number(item.get("min_km", .2), name+" min_km", .01, 500)*1000
            high = number(item.get("max_km", 40), name+" max_km", .01, 500)*1000
            if low >= high:
                raise ValueError(f"{name} 的 min_km 应小于 max_km")
            # Angular detail stays even when the spacing grows with range.
            distances = [low]
            while distances[-1] < high:
                distances.append(min(high, distances[-1]+max(10, .006*distances[-1])))
            group.update(distances=np.array(distances), z=self.sigma(item, "z_error_m", self.dem_m))
        else:
            path = item.get("path")
            if not isinstance(path, list) or len(path) < 2 or any(len(p) not in (2, 3) for p in path):
                raise ValueError(f"{name} 的 path 需要至少两个 [纬度, 经度] 或 [纬度, 经度, 海拔]")
            world, measured = self.densify(path, name)
            world[:, 2] += number(item.get("height_m", 0), name+" height_m")
            group.update(world=world, map=self.sigma(item, "map_error_m", self.map_m),
                         z=self.sigma(item, "z_error_m", self.map_m if measured else self.dem_m))
        self.groups.append(group)

    def densify(self, path, name):
        """Long chords would cut across the terrain and distort near the camera."""
        np = self.np
        if len({len(p) for p in path}) != 1:
            raise ValueError(f"{name} 的 path 要么都给海拔，要么都不给")
        p = np.array([[number(v, name+" path") for v in q] for q in path], dtype=float)
        for q in p:
            geo.point(*q[:2])
        out = [p[:1]]
        for a, b in zip(p, p[1:]):
            n = max(1, min(500, math.ceil(geo.distance(a[:2], b[:2])/3)))
            out.append(a+(b-a)*np.arange(1, n+1)[:, None]/n)
        world = np.concatenate(out)
        if len(world) > 20000:
            raise ValueError(f"{name} 太长，只保留机位附近看得见的一段")
        if world.shape[1] == 3:
            return world, True
        z = [self.dem.sample(*q) for q in world]
        return np.column_stack([world, z]), False

    # Geometry ---------------------------------------------------------------

    def site(self, origin, q):
        d = math.hypot(q[0], q[1])
        return geo.project(origin, math.degrees(math.atan2(q[0], q[1])), d) if d else origin

    def vectors(self, site, eye, world):
        """East, north, up components with the same curvature model as horizon.trace."""
        np = self.np
        p, q = math.radians(site[0]), np.radians(world[:, 0])
        dl = np.radians(world[:, 1]-site[1])
        h = np.sin((q-p)/2)**2+math.cos(p)*np.cos(q)*np.sin(dl/2)**2
        d = 2*geo.R*np.arcsin(np.sqrt(np.minimum(1, h)))
        az = np.arctan2(np.sin(dl)*np.cos(q), math.cos(p)*np.sin(q)-math.sin(p)*np.cos(q)*np.cos(dl))
        z, r = world[:, 2], self.effective
        flat = (r+z)*np.sin(d/r)
        return np.column_stack([flat*np.sin(az), flat*np.cos(az), z-(r+z)*2*np.sin(d/(2*r))**2-eye])

    def axes(self, q):
        """Rows: image right, image down, viewing direction. Positive roll turns the camera clockwise."""
        np = self.np
        a, t, r = map(math.radians, (q[3], q[5], q[6]))
        sight = np.array([math.sin(a)*math.cos(t), math.cos(a)*math.cos(t), math.sin(t)])
        right = np.array([math.cos(a), -math.sin(a), 0])
        down = np.array([math.sin(a)*math.sin(t), math.cos(a)*math.sin(t), -math.cos(t)])
        return np.array([right*math.cos(r)+down*math.sin(r), down*math.cos(r)-right*math.sin(r), sight])

    def pixels(self, q, vectors):
        """Pixel positions. Points behind the camera are NaN."""
        np = self.np
        ray = vectors@self.axes(q).T
        depth = np.where(ray[:, 2] > .5, ray[:, 2], np.nan)
        f = math.exp(q[4])
        return np.column_stack([self.cx+f*ray[:, 0]/depth, self.cy+f*ray[:, 1]/depth])

    def spread(self, q, vectors, horizontal, vertical):
        """2x2 pixel covariance caused by map and height errors at each world point."""
        np = self.np
        axes = self.axes(q)
        ray = vectors@axes.T
        depth, f = np.maximum(ray[:, 2], .5), math.exp(q[4])
        gx = f*(axes[0]/depth[:, None]-axes[2]*(ray[:, 0]/depth**2)[:, None])
        gy = f*(axes[1]/depth[:, None]-axes[2]*(ray[:, 1]/depth**2)[:, None])
        var = np.column_stack([np.broadcast_to(np.asarray(v, dtype=float)**2, depth.shape)
                               for v in (horizontal, horizontal, vertical)])
        return (gx*gx*var).sum(1), (gx*gy*var).sum(1), (gy*gy*var).sum(1)

    def ridge(self, q, site, group):
        np = self.np
        f, p = math.exp(q[4]), group["pixels"]
        rays = np.column_stack([(p[:, 0]-self.cx)/f, (p[:, 1]-self.cy)/f, np.ones(len(p))])@self.axes(q)
        az = np.arctan2(rays[:, 0], rays[:, 1])
        peaks, = terrain.Rays(np.degrees(az), group["distances"], self.refraction).trace(self.dem, site, [q[2]])
        slope, distance, _ = np.array(peaks).T
        uv = self.pixels(q, np.column_stack([np.sin(az), np.cos(az), slope]))
        return uv, distance

    def nearest(self, uv, targets):
        """Closest location on a projected polyline, signed across it. Returns offsets and segment data."""
        np = self.np
        a, v = uv[:-1], np.diff(uv, axis=0)
        ok = np.isfinite(a).all(1) & np.isfinite(v).all(1) & (np.hypot(v[:, 0], v[:, 1]) > 1.e-9)
        if not ok.any():
            return None
        index = np.flatnonzero(ok)
        a, v = a[ok], v[ok]
        rel = targets[:, None]-a[None]
        t = np.clip((rel*v).sum(2)/(v*v).sum(1), 0, 1)
        gap = a[None]+t[..., None]*v[None]-targets[:, None]
        k = np.hypot(gap[..., 0], gap[..., 1]).argmin(1)
        rows = np.arange(len(k))
        side = np.sign(v[k, 0]*gap[rows, k, 1]-v[k, 1]*gap[rows, k, 0])
        return gap[rows, k], np.where(side == 0, 1, side), index[k]

    def observe(self, q, origin, group):
        """Residuals in pixels, one-sigma expectations and mean distances."""
        np = self.np
        site = self.site(origin, q)
        if group["kind"] == "ridges":
            uv, distance = self.ridge(q, site, group)
            error = uv[:, 1]-group["pixels"][:, 1]
            sigma = np.hypot(group["px"], math.exp(q[4])*group["z"]/distance)
            return error, sigma, uv, distance
        vectors = self.vectors(site, q[2], group["world"])
        uv = self.pixels(q, vectors)
        distance = np.hypot(vectors[:, 0], vectors[:, 1])
        xx, xy, yy = self.spread(q, vectors, group["map"], group["z"])
        if group["kind"] == "points":
            error = (uv-group["pixels"]).ravel()
            sigma = np.sqrt(np.column_stack([xx, yy])+group["px"][:, None]**2).ravel()
            return error, sigma, uv, distance
        found = self.nearest(uv, group["pixels"])
        if found is None:
            n = len(group["pixels"])
            return np.full(n, np.nan), np.ones(n), np.full((n, 2), np.nan), np.full(n, np.nan)
        gap, side, k = found
        size = np.hypot(gap[:, 0], gap[:, 1])
        v = uv[k+1]-uv[k]
        nx, ny = np.where(size > 1.e-6, gap.T/np.maximum(size, 1.e-6),
                          np.array([-v[:, 1], v[:, 0]])/np.hypot(v[:, 0], v[:, 1]))
        sigma = np.sqrt(nx*nx*xx[k]+2*nx*ny*xy[k]+ny*ny*yy[k]+group["px"]**2)
        return size*side, sigma, group["pixels"]+gap, distance[k]

    def priors(self, q, origin):
        """Weak information that keeps an under-determined view physically reasonable."""
        site = self.site(origin, q)
        if self.elevation is None:
            height = q[2]-self.dem.sample(*site)-self.agl
        else:
            height = q[2]-self.elevation
        rows = [height/self.agl_error, q[6]/3, q[5]/20]
        if self.path:
            rows.append(self.path_distance(site)/self.path_error)
        return rows

    def path_distance(self, site):
        best = math.inf
        k = math.cos(math.radians(site[0]))
        flat = [((lon-site[1])*k, lat-site[0]) for lat, lon in self.path]
        for (x, y), (u, v) in zip(flat, flat[1:] or flat):
            dx, dy = u-x, v-y
            length = dx*dx+dy*dy
            t = max(0, min(1, -(x*dx+y*dy)/length)) if length else 0
            best = min(best, math.hypot(x+t*dx, y+t*dy))
        return math.radians(best)*geo.R

    # Least squares ----------------------------------------------------------

    def residuals(self, q, origin, groups, sigmas=None):
        np = self.np
        rows, used = [], []
        for i, group in enumerate(groups):
            error, sigma, _, _ = self.observe(q, origin, group)
            sigma = sigma if sigmas is None else sigmas[i]
            weight = min(1, math.sqrt(GROUP_CAP/len(group["pixels"])))
            # A point swung behind the camera must cost more than any visible misfit.
            z = np.where(np.isfinite(error), error/sigma, 1.e3)*weight
            rows.append(z)
            used.append(sigma)
        rows.append(np.array(self.priors(q, origin)))
        return np.concatenate(rows), used

    @staticmethod
    def robust(np, z):
        """Soft L1: quadratic near zero, linear in the tail."""
        root = np.sqrt(1+(z/2)**2)
        return 8*(root-1), 1/np.sqrt(root)

    def objective(self, z, sigmas, groups):
        """Penalise broad sigmas, otherwise moving closer to an object would always look better."""
        np = self.np
        size = sum(float(np.log(s/g["px"]).sum() if g["kind"] != "points"
                         else np.log(s.reshape(-1, 2)/g["px"][:, None]).sum())
                   * min(1, GROUP_CAP/len(g["pixels"])) for s, g in zip(sigmas, groups))
        return float(self.robust(np, z)[0].sum())+2*size

    def jacobian(self, q, origin, groups, sigmas, z):
        np = self.np
        cols = []
        for i, step in enumerate(STEPS):
            trial = list(q)
            trial[i] += step
            cols.append((self.residuals(trial, origin, groups, sigmas)[0]-z)*(SCALE[i]/step))
        return np.column_stack(cols)

    def solve(self, q, origin, groups, rounds=25):
        np = self.np
        q, damping = list(q), 1.e-2
        z, sigmas = self.residuals(q, origin, groups)
        for _ in range(rounds):
            cost, weight = self.robust(np, z)
            cost = cost.sum()
            jac = self.jacobian(q, origin, groups, sigmas, z)*weight[:, None]
            normal, rhs = jac.T@jac, -jac.T@(z*weight)
            moved = False
            for _ in range(8):
                step = np.linalg.solve(normal+damping*np.diag(np.diag(normal)+1.e-6), rhs)
                step = np.clip(step, -5, 5)
                trial = [a+float(b)*s for a, b, s in zip(q, step, SCALE)]
                trial[4] = min(max(trial[4], self.focal(170)), self.focal(1))
                trial[5] = min(max(trial[5], -80), 80)
                try:
                    after = self.robust(np, self.residuals(trial, origin, groups, sigmas)[0])[0].sum()
                except (ValueError, OSError) as exc:
                    self.skip(exc)
                    after = math.inf
                if after < cost:
                    moved, damping = True, max(1.e-6, damping/5)
                    break
                damping *= 6
            if not moved:
                break
            done = float(np.abs(step).max()) < 2.e-4
            q = trial
            z, sigmas = self.residuals(q, origin, groups)
            if done:
                break
        q[3] %= 360
        return q, self.objective(z, sigmas, groups), z, sigmas

    def skip(self, exc):
        """A trial outside the available terrain must not end the search, but must be reported."""
        self.skipped[str(exc)] = self.skipped.get(str(exc), 0)+1

    def attempt(self, q, origin, groups, rounds=25):
        try:
            return self.solve(q, origin, groups, rounds)
        except (ValueError, OSError) as exc:
            self.skip(exc)
            return None

    def focal(self, fov):
        return math.log(geo.focal_px(self.width, fov))

    # Starting guesses -------------------------------------------------------

    def seeds(self, start):
        """Positions around a start, or along the given path inside the search radius."""
        if self.path:
            sites = []
            for a, b in zip(self.path, self.path[1:] or self.path):
                n = max(1, math.ceil(geo.distance(a, b)/max(20, self.search/8)))
                sites += [(a[0]+(b[0]-a[0])*i/n, a[1]+(b[1]-a[1])*i/n) for i in range(n+1)]
            near = sorted((geo.distance(start, p), p) for p in sites)
            near = [p for d, p in near if d <= self.search]
            if near:
                return near[::max(1, len(near)//16)]
        rings = [start]
        for r, n in ((self.search/3, 6), (self.search*.8, 10)):
            rings += [geo.project(start, 360*i/n, r) for i in range(n)]
        return rings

    def guesses(self, site, groups):
        """Heading from mapped objects when it is not supplied."""
        np = self.np
        fovs = [self.fov] if self.fov else [30, 55, 80]
        for fov in fovs:
            f = geo.focal_px(self.width, fov)
            if self.heading is not None:
                yield self.heading, fov
                continue
            vx = vy = 0
            for group in groups:
                if group["kind"] == "ridges":
                    continue
                world = group["world"] if group["kind"] == "points" else group["world"].mean(0)[None]
                xs = group["pixels"][:, 0] if group["kind"] == "points" else [group["pixels"][:, 0].mean()]
                for w, x in zip(world, xs):
                    if geo.distance(site, (w[0], w[1])) > 1:
                        az = geo.bearing(site, (w[0], w[1]))-math.degrees(math.atan2(x-self.cx, f))
                        vx, vy = vx+math.sin(math.radians(az)), vy+math.cos(math.radians(az))
            if vx or vy:
                yield math.degrees(math.atan2(vx, vy)) % 360, fov
            else:
                raise ValueError("只有山脊时请在 camera 里给 heading 和 fov，可先用 horizon.py match 或 scan.py 求得")

    def search_start(self, start, groups):
        """Cheap ranking of all seeds, then a full fit from the most promising ones."""
        near = [g for g in groups if g["kind"] != "ridges"]
        readings = sum(g["pixels"].size if g["kind"] == "points" else len(g["pixels"]) for g in near)
        # Nearby objects alone vary smoothly with position, unlike jagged ridges.
        rankings = [[], []] if len(near) < len(groups) and readings >= 5 else [[]]
        for site in self.seeds(start):
            d = geo.distance(start, site)
            b = math.radians(geo.bearing(start, site)) if d > .01 else 0
            try:
                ground = self.elevation if self.elevation is not None else self.dem.sample(*site)+self.agl
            except (ValueError, OSError) as exc:
                self.skip(exc)
                continue
            for heading, fov in self.guesses(site, groups):
                q = [d*math.sin(b), d*math.cos(b), ground, heading, self.focal(fov), 0., 0.]
                for ranking, subset in zip(rankings, (groups, near)):
                    ranking.append(self.attempt(q, start, subset, rounds=3 if subset is groups else 6))
        kept = []
        for ranking, limit in zip(rankings, (5, 8)):
            for q, *_ in sorted(filter(None, ranking), key=lambda t: t[1]):
                if len(kept) < limit and all(math.hypot(q[0]-p[0], q[1]-p[1]) > 5 for p in kept):
                    kept.append(q)
        found = sorted(filter(None, (self.attempt(q, start, groups) for q in kept)), key=lambda t: t[1])
        return sorted([self.hop(t, start, groups) for t in found[:3]]+found[3:], key=lambda t: t[1])

    def hop(self, best, origin, groups):
        """Leave a wrong ridge alignment by stepping along what nearby objects constrain least."""
        np = self.np
        if not any(g["kind"] == "ridges" for g in groups):
            return best
        near = [g for g in groups if g["kind"] != "ridges"] or groups
        for _ in range(4):
            q = best[0]
            z, sigmas = self.residuals(q, origin, near)
            jac = self.jacobian(q, origin, near, sigmas, z)
            values, axes = np.linalg.eigh(jac.T@jac+1.e-3*np.eye(len(q)))
            tries = []
            for k in range(3):
                for scale in (-2, -1, -.5, .5, 1, 2):
                    # Keep weak directions inside a plausible neighbourhood of the current view.
                    step = np.clip(axes[:, k]*scale/math.sqrt(values[k]), -4, 4)
                    p = [a+float(b)*s for a, b, s in zip(q, step, SCALE)]
                    tries.append(self.attempt(p, origin, groups, rounds=4))
            tries = sorted(filter(None, tries), key=lambda r: r[1])[:3]
            trial = min(filter(None, (self.attempt(t[0], origin, groups) for t in tries)), key=lambda r: r[1],
                        default=best)
            if trial[1] > best[1]-.5:
                return trial if trial[1] < best[1] else best
            best = trial
        return best

    # Reporting --------------------------------------------------------------

    def uncertainty(self, q, origin, groups, z, sigmas):
        np = self.np
        _, weight = self.robust(np, z)
        jac = self.jacobian(q, origin, groups, sigmas, z)*weight[:, None]
        normal = jac.T@jac
        if np.linalg.cond(normal) > 1.e12:
            raise ValueError("观测约束不足，机位和镜头参数无法分开。请补充不同距离或不同方向的观测")
        data = z[:-len(self.priors(q, origin))]
        inflate = max(1, float((data*data).sum())/max(1, len(data)-len(q)))
        cov = np.linalg.inv(normal)*inflate*np.outer(SCALE, SCALE)
        values, axes = np.linalg.eigh(cov[:2, :2])
        major = axes[:, 1]
        sd = np.sqrt(np.diag(cov))
        f = math.exp(q[4])
        return {"position_major_m": round(math.sqrt(values[1]), 1), "position_minor_m": round(math.sqrt(values[0]), 1),
                "major_axis_deg": round(math.degrees(math.atan2(major[0], major[1])) % 180, 1),
                "elevation_m": round(float(sd[2]), 2), "heading_deg": round(float(sd[3]), 3),
                "fov_deg": round(math.degrees(self.width*f/(f*f+self.width**2/4))*float(sd[4]), 3)}

    def describe(self, q, origin):
        site = self.site(origin, q)
        ground = self.dem.sample(*site)
        fov = 2*math.degrees(math.atan(self.width/2/math.exp(q[4])))
        row = dict(geo.coords(site), elevation_m=round(q[2], 2), agl_m=round(q[2]-ground, 2),
                   heading_deg=round(q[3] % 360, 3), fov_deg=round(fov, 3), focal_px=round(math.exp(q[4]), 2),
                   pitch_deg=round(q[5], 3), roll_deg=round(q[6], 3))
        if self.path:
            row["path_distance_m"] = round(self.path_distance(site), 1)
        return row

    def fit_quality(self, q, origin):
        np = self.np
        rows = []
        for group in self.groups:
            error, sigma, uv, distance = self.observe(q, origin, group)
            ok = np.isfinite(error)
            row = {"name": group["name"], "kind": group["kind"], "used": group["use"], "count": len(group["pixels"])}
            if not ok.all():
                rows.append(dict(row, note="有观测落在镜头后方，无法比较"))
                continue
            size = np.hypot(*error.reshape(-1, 2).T) if group["kind"] == "points" else np.abs(error)
            row.update(rmse_px=round(float(np.sqrt((size*size).mean())), 2), max_px=round(float(size.max()), 2),
                       expected_px=round(float(np.sqrt((sigma*sigma).mean()*(2 if group["kind"] == "points" else 1))), 2),
                       distance_m=[round(float(distance.min()), 1), round(float(distance.max()), 1)])
            if group["kind"] == "ridges":
                reach = group["distances"]
                row["edge"] = round(float(((distance <= reach[0]) | (distance >= reach[-1])).mean()), 2)
            labels = group.get("labels") or [None]*len(size)
            row["residuals"] = [dict({"name": n} if n else {}, x=round(float(p[0]), 1), y=round(float(p[1]), 1),
                                     predicted_x=round(float(u[0]), 1), predicted_y=round(float(u[1]), 1),
                                     error_px=round(float(e), 2))
                                for n, p, u, e in zip(labels, group["pixels"], uv, size)]
            rows.append(row)
        return rows


def run(problem, args):
    groups = [g for g in problem.groups if g["use"]]
    ranking = []
    for i, start in enumerate(problem.starts):
        for rank, (q, cost, z, sigmas) in enumerate(problem.search_start(start, groups)):
            ranking.append((cost, i, rank, q, z, sigmas))
    if not ranking:
        raise ValueError(f"所有起点都无法求解。{next(iter(problem.skipped), '')}")
    ranking.sort(key=lambda r: r[0])
    cost, i, _, q, z, sigmas = ranking[0]
    origin = problem.starts[i]
    best = problem.site(origin, q)
    result = {"camera": problem.describe(q, origin),
              "uncertainty": problem.uncertainty(q, origin, groups, z, sigmas),
              "groups": problem.fit_quality(q, origin)}
    # Refit without each group in turn. Stable positions matter more than formal errors.
    stability = []
    if len(groups) > 1 and not args.fast:
        for g in groups:
            rest = [h for h in groups if h is not g]
            try:
                p, _, y, s = problem.solve(q, origin, rest)
                site = problem.site(origin, p)
                spread = problem.uncertainty(p, origin, rest, y, s)["position_major_m"]
                stability.append({"without": g["name"], "shift_m": round(geo.distance(best, site), 1),
                                  "position_major_m": spread, **geo.coords(site), "heading_deg": round(p[3], 3)})
            except (ValueError, ArithmeticError, problem.np.linalg.LinAlgError) as exc:
                stability.append({"without": g["name"], "note": f"去掉后无法求解。{exc}"})
    result["stability"] = stability
    others, seen = [], [best]
    for c, j, _, p, *_ in ranking[1:]:
        site = problem.site(problem.starts[j], p)
        if all(geo.distance(site, s) > max(10, result["uncertainty"]["position_major_m"]) for s in seen):
            seen.append(site)
            others.append(dict(problem.describe(p, problem.starts[j]), start=j+1, score_gap=round(c-cost, 2)))
    result["alternatives"] = others[:5]
    result["starts"] = [{"start": k+1, **geo.coords(s),
                         "score_gap": round(min(r[0] for r in ranking if r[1] == k)-cost, 2)
                         if any(r[1] == k for r in ranking) else None}
                        for k, s in enumerate(problem.starts)]
    result["warnings"] = warnings(problem, result, geo.distance(origin, best))
    return result


def warnings(problem, result, moved):
    rows, u = [], result["uncertainty"]
    if moved > problem.search*1.5:
        rows.append("解已跑出搜索半径，可能是错配的地物或起点太远，核对各组残差")
    if any(o["score_gap"] < 6 for o in result["alternatives"]):
        rows.append("另有得分接近的机位，见 alternatives，需要新的观测来区分")
    for g in result["groups"]:
        if "rmse_px" in g and g["rmse_px"] > 2.5*g["expected_px"]:
            rows.append(f"“{g['name']}”误差 {g['rmse_px']} 像素，明显大于预期的 {g['expected_px']} 像素，可能认错了地物、距离范围或坐标")
        if g["kind"] == "ridges" and g.get("edge", 0) > .1:
            rows.append(f"“{g['name']}”有 {g['edge']:.0%} 的点落在距离范围边缘，范围外可能还有更高的山，可放宽 min_km 或 max_km 再比")
    weak = [s["without"] for s in result["stability"] if s.get("position_major_m", 0) > 100]
    moved = [s["without"] for s in result["stability"] if "shift_m" in s and s["without"] not in weak
             and s["shift_m"] > 3*max(3, s["position_major_m"])]
    if moved:
        rows.append(f"去掉“{'、'.join(moved)}”后机位移动超出估计误差，见 stability。各组观测可能互相矛盾，实际误差应按移动幅度估计")
    if weak:
        rows.append(f"单独去掉“{'”或“'.join(weak)}”，其余观测就定不住位置。这样的组认错一个，结果就会全错")
    if all(g["use"] for g in problem.groups):
        rows.append("所有观测都参与了拟合。可把一组观测设为 \"use\": false，用它检验结果")
    if u["position_major_m"] > 100:
        rows.append("沿长轴方向的位置约束很弱，可补近处有坐标的地物")
    if problem.skipped:
        rows.append(f"有 {sum(problem.skipped.values())} 次试探因读不到高程而跳过，如 {next(iter(problem.skipped))}")
    return rows


def main():
    p = argparse.ArgumentParser(description=__doc__+" 需 NumPy。观测写在 JSON 文件里，格式见 references/camera.md。照片留在本机。")
    p.add_argument("observations", type=Path, help="观测文件，坐标为 WGS84，像素从左上角起算")
    p.add_argument("--map-error-m", type=float, default=2, help="地图量点的水平误差，米，默认 2")
    p.add_argument("--dem-error-m", type=float, default=5, help="高程误差，米，默认 5。1 米地形可设 0.5")
    p.add_argument("--pixel-error", type=float, default=2, help="在照片上取点的误差，像素，默认 2")
    p.add_argument("--refraction", type=float, default=1/7, help="大气折射系数，默认 1/7")
    p.add_argument("--fast", action="store_true", help="跳过逐组去除的稳定性检查")
    horizon.add_dem_args(p)
    a = p.parse_args()
    try:
        if not 0 <= a.refraction < 1:
            raise ValueError("--refraction 须在 [0,1) 内")
        data = json.loads(a.observations.read_text(encoding="utf-8"))
        dem = horizon.open_dem(a)
        try:
            result = run(Problem(data, a.observations.parent, dem, a), a)
            result["dem"] = dict(getattr(dem, "info", {"source": horizon.CREDIT, "zoom": a.zoom}),
                                 downloaded=dem.downloads)
        finally:
            if hasattr(dem, "close"):
                dem.close()
        print(json.dumps(result, ensure_ascii=False, allow_nan=False))
    except (ValueError, OSError, ArithmeticError, TypeError, KeyError) as exc:
        p.error(str(exc))


if __name__ == "__main__":
    main()
