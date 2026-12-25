#!/usr/bin/env python3
"""在区域、线或水边批量比对一层或多层山脊。保留各机位与高度的最佳相机参数，可断点续算。"""
import csv
import hashlib
import itertools
import json
import math
import multiprocessing
import sqlite3
import sys
import time
from collections import deque
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict
from pathlib import Path

import geo
import horizon
import overpass
import sites
import terrain


class Template:
    """Vectorised equivalent of horizon.match_profile. FOV-major grid, same tie order."""

    def __init__(self, np, points, width, headings, fovs, angles, max_tilt):
        self.np = np
        self.headings, self.fovs = headings, fovs
        self.limit = math.tan(math.radians(max_tilt))
        x, self.y = np.asarray(points, dtype=float).T
        u = x-width/2
        self.mean = float(u.mean())
        self.centered = u-self.mean
        self.spread = float(self.centered @ self.centered)
        self.focal = np.array([geo.focal_px(width, f) for f in fovs])
        self.scale = np.hypot(self.focal[:, None], u)
        offset = np.degrees(np.arctan2(u, self.focal[:, None]))
        az = np.array(headings)[None, :, None]+offset[:, None, :]
        pos = (np.maximum(0, az-angles[0]) % 360)/(angles[1]-angles[0])
        self.index = np.minimum(pos.astype(np.int32), len(angles)-2)
        self.fraction = pos-self.index

    def grid(self, slopes):
        """Squared residuals, line heights and tilts over focal length and heading."""
        np = self.np
        lo = slopes[self.index]
        rows = self.y+self.scale[:, None, :]*(lo+self.fraction*(slopes[self.index+1]-lo))
        tilt = np.einsum("ijk,k->ij", rows, self.centered)/self.spread
        np.clip(tilt, -self.limit, self.limit, out=tilt)
        mean = rows.mean(axis=2)
        rows -= mean[:, :, None]
        rows -= tilt[:, :, None]*self.centered
        return np.einsum("ijk,ijk->ij", rows, rows), mean, tilt

    def fit(self, profile, allowed=None):
        np = self.np
        squared, mean, tilt = self.grid(np.fromiter((p[0] for p in profile), dtype=float, count=len(profile)))
        if allowed is not None:
            squared[:, [h not in allowed for h in self.headings]] = np.inf
        i, j = divmod(int(squared.argmin()), len(self.headings))
        slope = float(tilt[i, j])
        return {"rmse_px": math.sqrt(float(squared[i, j])/len(self.y)),
                "heading_deg": self.headings[j], "fov_deg": self.fovs[i],
                "focal_px": float(self.focal[i]), "horizon_y": float(mean[i, j])-slope*self.mean,
                "horizon_slope": slope, "tilt_deg": math.degrees(math.atan(slope))}


def read_layer(text):
    """FILE uses an unknown distance. FILE:MIN:MAX fixes the range in kilometres."""
    name, *window = text.rsplit(":", 2)
    try:
        low, high = map(float, window)
    except ValueError:
        name, low, high = text, None, None
    path = Path(name)
    with path.open(encoding="utf-8-sig", newline="") as stream:
        points = sorted(horizon.parse_points(stream))
    return {"name": path.stem, "points": points, "min_km": low, "max_km": high}


def read_layers(args):
    layers = [read_layer(text) for text in args.layer or []]
    names = [v["name"] for v in layers]
    if len(set(names)) < len(names):
        raise ValueError("--layer 的文件名不能重复，结果用它区分各层")
    for v in layers:
        xs = [x for x, _ in v["points"]]
        if len(xs) < 3 or len(set(xs)) < len(xs) or not all(
                0 <= x <= args.width and 0 <= y < math.inf for x, y in v["points"]):
            raise ValueError(f"--layer {v['name']} 需要至少 3 个横坐标不同、落在图内的点")
        if v["min_km"] is not None and not args.min_km <= v["min_km"] < v["max_km"] <= args.max_km:
            raise ValueError(f"--layer {v['name']} 的距离须递增，且在 --min-km 与 --max-km 之内")
    if layers and not (.01 <= args.pixel_error <= 1000 and 0 <= args.dem_error_m <= 1000):
        raise ValueError("--pixel-error 须为 0.01–1000 像素，--dem-error-m 须为 0–1000 米")
    if args.height is not None and (not layers or args.height <= 0):
        raise ValueError("--height 须为正，且和 --layer 同用")
    return layers


class Layers:
    """Fits the skyline and the ridges in front of it with one camera.

    Without a distance, a ridge is the outline of everything nearer than some
    cut-off. Every layer picks its own cut-off. Nearby terrain errors shift
    more pixels, so residuals are weighed by range, with the matching
    log-variance term to keep near matches from looking better than they are."""

    # Headings each ridge proposes, coarse cameras refined, and cameras kept at each finer step.
    # A few degrees blur a narrow hill, so the right camera is often not among the best few at first.
    HEADINGS, STARTS, KEEP = 40, 30, 6
    # Cost of a point where a guessed cut-off slices a slope that keeps rising, as no edge shows there.
    # Mist can end a slope that way, so ranges given by the user are taken as they are.
    SLICED = 4

    def __init__(self, np, points, layers, args, headings, fovs, angles, distances):
        self.np, self.args, self.layers = np, args, layers
        self.sky, *self.shapes = (Template(np, p, args.width, headings, fovs, angles, args.max_tilt)
                                  for p in [points]+[v["points"] for v in layers])
        self.headings, self.fovs = np.array(headings), np.array(fovs)
        self.angles, self.d = angles, np.asarray(distances)
        count = max(2, math.ceil(math.log(self.d[-1]/self.d[0])/.12))
        cuts = np.geomspace(self.d[0], self.d[-1]*1.000001, count+1)[1:]
        edges = {0}
        for v in layers:
            ends = cuts if v["min_km"] is None else [v["min_km"]*1000, v["max_km"]*1000*1.000001]
            edges.update(int(i) for i in np.searchsorted(self.d, ends))
        self.starts = sorted(e for e in edges if e < len(self.d))
        limits = np.array([*self.starts, len(self.d)])
        self.items = []
        self.main = dict(name=None, points=points, min_km=None)
        for v in [self.main]+layers:
            x, y = np.array(v["points"], dtype=float).T
            if v["name"] is None:
                spans = [(0, len(self.starts))]
            elif v["min_km"] is None:
                spans = [(0, k) for k in range(1, len(self.starts)+1)]
            else:
                a, b = (int(np.searchsorted(limits, np.searchsorted(self.d, km))) for km in
                        (v["min_km"]*1000, v["max_km"]*1000*1.000001))
                if a == b:
                    raise ValueError(f"--layer {v['name']} 的距离段内没有采样点，可减小 --step-m")
                spans = [(a, b)]
            self.items.append((x-args.width/2, y, spans, min(len(x), 20)/len(x)))

    def combine(self, bands, spans):
        """Outline of each span of bands: slopes, distances, heights and sliced slopes, one column per span."""
        np = self.np
        slope, where, z = bands
        rows = np.arange(len(slope))
        out = []
        for a, b in spans:
            k = a+slope[:, a:b].argmax(axis=1)
            sliced = np.zeros(len(slope), dtype=bool)
            if len(spans) > 1 and b < len(self.starts):
                sliced = (where[rows, k] == self.starts[b]-1) & (slope[:, b] > slope[rows, k])
            out.append((slope[rows, k], self.d[where[rows, k]], z[rows, k], sliced))
        return [np.stack(v, axis=1) for v in zip(*out)]

    def trial(self, outlines, heading, fov):
        """Cost of each camera, after every ridge has picked its best cut-off."""
        np, args = self.np, self.args
        focal = (args.width/2)/np.tan(np.radians(fov/2))
        step = self.angles[1]-self.angles[0]
        level = slope = None
        pitch = np.zeros(len(focal))
        if args.height:
            # The skyline alone gives the horizon row, hence the camera pitch.
            for _ in range(2):
                u, v = self.level_view(*self.items[0][:2], focal, pitch)
                rows, *_ = self.lookup(outlines[0], heading, focal, u, v, step)
                level, _ = self.line(u, rows[:, :, 0], np.ones(u.shape))
                pitch = pitch+np.arctan((level-args.height/2)/focal)
            level = None
        chosen = []
        for (x, y, spans, weight), outline in zip(self.items, outlines):
            u, v = self.level_view(x, y, focal, pitch)
            rows, far, sliced = self.lookup(outline, heading, focal, u, v, step)
            sigma2 = args.pixel_error**2+(focal[:, None, None]*args.dem_error_m/far)**2
            pick = np.zeros(len(focal), dtype=int)
            if level is None:
                level, slope = self.line(u, rows[:, :, 0], np.ones(u.shape))
            elif len(spans) > 1:
                res = rows-level[:, None, None]-slope[:, None, None]*u[:, :, None]
                cost = np.minimum(res*res/sigma2+self.SLICED*sliced, 16)+np.log(sigma2/args.pixel_error**2)
                pick = cost.mean(axis=1).argmin(axis=1)
            take = np.arange(len(focal))[:, None], np.arange(len(x)), pick[:, None]
            chosen.append((u, np.full(len(x), weight), rows[take], sigma2[take], far[take], sliced[take]))
        group = np.concatenate([c[1] for c in chosen])
        u, rows, sigma2, far, sliced = (np.concatenate([c[n] for c in chosen], axis=1) for n in (0, 2, 3, 4, 5))
        for _ in range(3):
            res = rows-level[:, None]-slope[:, None]*u
            level, slope = self.line(u, rows, group/sigma2*(res*res < 16*sigma2)+1.e-9)
        res = rows-level[:, None]-slope[:, None]*u
        cost = np.minimum(res*res/sigma2+self.SLICED*sliced, 16)+np.log(sigma2/args.pixel_error**2)
        return (cost*group).sum(axis=1)/group.sum(), focal, level, slope, res, far, pitch

    def level_view(self, x, y, focal, pitch):
        """Where the readings would fall in a camera at the same spot without pitch."""
        np = self.np
        if not self.args.height:
            return np.broadcast_to(x, (len(focal), len(x))), np.broadcast_to(y, (len(focal), len(x)))
        f, c, s = focal[:, None], np.cos(pitch)[:, None], np.sin(pitch)[:, None]
        v = y-self.args.height/2
        ahead = f*c+v*s
        return x*f/ahead, self.args.height/2+f*(v*c-f*s)/ahead

    def lookup(self, outline, heading, focal, u, y, step):
        """Rows of the horizon implied by each reading and outline, its distance and whether it is sliced."""
        np = self.np
        tangent, distance, _, sliced = outline
        az = heading[:, None]+np.degrees(np.arctan2(u, focal[:, None]))
        pos = (np.maximum(0, az-self.angles[0]) % 360)/step
        k = np.minimum(pos.astype(np.int32), len(self.angles)-2)
        part = (pos-k)[:, :, None]
        rows = y[:, :, None]+np.hypot(focal[:, None], u)[:, :, None]*(tangent[k]+part*(tangent[k+1]-tangent[k]))
        nearest = np.where(part[:, :, 0] < .5, k, k+1)
        return rows, distance[nearest], sliced[nearest]

    def line(self, u, rows, w):
        np = self.np
        total = w.sum(axis=1)
        centre = (w*u).sum(axis=1)/total
        lever = u-centre[:, None]
        slope = (w*lever*rows).sum(axis=1)/np.maximum((w*lever*lever).sum(axis=1), 1.e-12)
        slope = np.clip(slope, -self.sky.limit, self.sky.limit)
        return (w*rows).sum(axis=1)/total-slope*centre, slope

    def shortlist(self, outlines, allowed):
        """Best headings of each ridge on its own. A level skyline fits everywhere and cannot choose alone."""
        np = self.np
        keep = []
        for template, (slopes, *_) in zip([self.sky, *self.shapes], outlines):
            error = np.min([template.grid(column)[0].min(axis=0) for column in slopes.T], axis=0)
            lead = np.argsort(error, kind="stable")
            if allowed is not None:
                lead = lead[np.isin(self.headings[lead], allowed)]
            keep += lead[:self.HEADINGS].tolist()
        return list(dict.fromkeys(keep))

    def fit(self, bands, allowed=None):
        np = self.np
        outlines = [self.combine(bands, spans) for _, _, spans, _ in self.items]
        # All focal lengths stay open for the shortlisted headings.
        lead = self.shortlist(outlines, allowed)
        heading, fov = (v.ravel() for v in np.meshgrid(self.headings[lead], self.fovs))
        cost = self.trial(outlines, heading, fov)[0]
        # The terrain profile is already there, so a finer search of the best few is cheap.
        top = np.argsort(cost, kind="stable")[:self.STARTS]
        heading, fov = heading[top], fov[top]
        turn, zoom = (float(v[1]-v[0]) if len(v) > 1 else 0. for v in (self.headings, self.fovs))
        circle = len(self.headings) > 1 and self.headings[-1]+turn-self.headings[0] >= 360-1.e-6
        last = self.headings[-1]+(turn if circle else 0)
        shift, widen = (v.ravel() for v in np.meshgrid(np.arange(-2, 3), np.arange(-2, 3)))
        while True:
            turn, zoom = turn/3, zoom/3
            heading = np.clip((heading[:, None]+shift*turn).ravel(), self.headings[0], last)
            fov = np.clip((fov[:, None]+widen*zoom).ravel(), self.fovs[0], self.fovs[-1])
            cost, focal, level, slope, res, far, pitch = self.trial(outlines, heading, fov)
            if max(turn, zoom) < .15:
                break
            top = np.argsort(cost, kind="stable")[:self.KEEP]
            heading, fov = heading[top], fov[top]
        b = int(cost.argmin())
        n = len(self.items[0][0])
        fit = {"score": self.args.pixel_error*math.sqrt(max(0., float(cost[b]))),
               "rmse_px": math.sqrt(float((res[b, :n]**2).mean())), "heading_deg": float(heading[b]),
               "fov_deg": float(fov[b]), "focal_px": float(focal[b]), "horizon_y": float(level[b]),
               "horizon_slope": float(slope[b]), "tilt_deg": math.degrees(math.atan(slope[b]))}
        if self.args.height:
            # Report the row on the photo. Residuals refer to the levelled view.
            fit["horizon_y"] += fit["focal_px"]*math.tan(float(pitch[b]))
            fit["pitch_deg"] = math.degrees(float(pitch[b]))
        detail, n = [], 0
        for v, (x, *_) in zip([self.main]+self.layers, self.items):
            r, d = res[b, n:n+len(x)], far[b, n:n+len(x)]
            n += len(x)
            detail.append({"name": v["name"], "rmse_px": round(math.sqrt(float((r*r).mean())), 4),
                           "distance_m": [round(float(d.min())), round(float(d.max()))],
                           "median_m": round(float(np.median(d))),
                           "points": [{"x": p[0], "y": p[1], "predicted_y": round(p[1]-float(e), 3),
                                       "residual_px": round(-float(e), 3), "distance_m": round(float(q))}
                                      for p, e, q in zip(v["points"], r, d)]})
        return fit, [v[:, 0].tolist() for v in outlines[0][:3]], detail


def dumps(data):
    return json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def fingerprint(path):
    if path is None:
        return None
    info = path.stat()
    large = info.st_size > 128 << 20
    with path.open("rb") as data:
        digest = hashlib.sha256()
        # Huge local rasters need not be scanned just to resume a small window.
        if large:
            digest.update(data.read(1 << 20))
            data.seek(-(1 << 20), 2)
        for chunk in iter(lambda: data.read(1 << 20), b""):
            digest.update(chunk)
    return [info.st_size, info.st_mtime_ns if large else None, digest.hexdigest()]


def signature(args, points, engine):
    # Output, network availability and tile budgets may change on resume.
    keys = ("width", "heading", "fov", "max_tilt", "agl", "elevation", "min_km", "max_km",
            "step", "step_m", "refraction", "dem", "zoom", "bbox", "spacing_m", "offset_m",
            "water", "land", "near_water_m")
    config = {k: getattr(args, k) for k in keys}
    config.update(version=1, points=points, engine=engine)
    if args.near_heading is not None:
        config["near_heading"] = args.near_heading
    if args.step_ratio:
        config["step_ratio"] = args.step_ratio
    if args.layer:
        # Scores of older checkpoints do not mix with these.
        config.update(layers=read_layers(args), pixel_error=args.pixel_error, dem_error_m=args.dem_error_m,
                      height=args.height, scoring=2)
    config.update({k: getattr(args, k) for k in ("view", "bend", "ground", "both_ways") if getattr(args, k)})
    for name in ("sites", "features", "mask"):
        config[name] = fingerprint(getattr(args, name))
    if args.dem not in ("terrarium", *terrain.COP):
        config["local_dem"] = fingerprint(Path(args.dem))
    return hashlib.sha256(dumps(config).encode()).hexdigest()


def error(fit):
    """Ranking value. Several layers share a weighted score, one layer keeps its RMSE."""
    return fit.get("score", fit["rmse_px"])


class Results:
    """One transaction contains complete sites, their heights and the global best profile."""

    def __init__(self, path, key):
        if path and path.is_symlink():
            raise ValueError("--checkpoint 请使用普通文件")
        exists = path and path.exists()
        # An empty SQLite filename makes a temporary disk-backed database.
        self.db = sqlite3.connect(str(path) if path else "", timeout=0)
        try:
            self.db.execute("PRAGMA trusted_schema=OFF")
            if path:
                # Keep the write lock across batch commits. Concurrent scans
                # must not both append rows starting at the same site number.
                self.db.execute("PRAGMA locking_mode=EXCLUSIVE")
                try:
                    self.db.execute("BEGIN EXCLUSIVE")
                except sqlite3.OperationalError as exc:
                    raise ValueError(f"无法独占 --checkpoint，请检查文件权限或是否已有任务在使用。{exc}") from exc
            if exists:
                if not self.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='scan_state'").fetchone():
                    raise ValueError("--checkpoint 已存在，且不是本工具的断点，请换一个新文件")
                saved = self.db.execute("SELECT config, completed, best FROM scan_state").fetchone()
                if not saved or saved[0] != key:
                    raise ValueError("断点与输入数据、引擎或计算参数不匹配，请恢复原参数或换一个 --checkpoint")
                self.completed = saved[1]
                self.best = json.loads(saved[2]) if saved[2] else None
            else:
                self.db.executescript("""
                    CREATE TABLE scan_state (config TEXT, completed INTEGER, best TEXT);
                    CREATE TABLE results (rmse REAL, record TEXT);
                    CREATE INDEX by_error ON results(rmse);
                """)
                self.db.execute("INSERT INTO scan_state VALUES (?,0,NULL)", (key,))
                self.db.commit()
                self.completed, self.best = 0, None
        except BaseException:
            self.db.close()
            raise

    def append(self, site, rows):
        best = self.best
        for _, fit, profile in rows:
            if best is None or error(fit) < error(best[0]):
                best = fit, profile
        self.db.executemany("INSERT INTO results VALUES (?,?)",
                            ((error(fit), dumps(row)) for row, fit, _ in rows))
        if best is not self.best:
            self.db.execute("UPDATE scan_state SET best=?", (dumps(best),))
            self.best = best
        self.completed = site

    def commit(self):
        self.db.execute("UPDATE scan_state SET completed=?", (self.completed,))
        self.db.commit()

    def ranked(self, top, per_feature, separation):
        used, selected = set(), []
        emitted = 0
        for data, in self.db.execute("SELECT record FROM results ORDER BY rmse, rowid"):
            row = json.loads(data)
            if per_feature and row["source_id"] in used:
                continue
            site = row["lat"], row["lon"]
            if separation and any(geo.distance(site, s) < separation for s in selected):
                continue
            if per_feature:
                used.add(row["source_id"])
            if separation:
                selected.append(site)
            yield row
            emitted += 1
            if top and emitted >= top:
                break


def compute(args, dem, points, headings, fovs, angles, distances, np):
    if np is not None:
        rays = terrain.Rays(angles, distances, args.refraction)
        if args.layer:
            layers = Layers(np, points, read_layers(args), args, headings, fovs, angles, distances)
        else:
            template = Template(np, points, args.width, headings, fovs, angles, args.max_tilt)

    def permitted(item):
        """Headings close to the one listed with this site, always at least one."""
        if args.near_heading is None or item.look_deg is None:
            return None
        gaps = [abs(geo.delta(h, item.look_deg)) for h in headings]
        limit = max(args.near_heading, min(gaps))
        if limit > args.near_heading+(headings[1]-headings[0] if len(headings) > 1 else 0):
            raise ValueError(f"候选的朝向 {item.look_deg:g}° 不在 --heading 范围内")
        return [h for h, gap in zip(headings, gaps) if gap <= limit]

    def score(item, seq):
        allowed = permitted(item)
        pos = item.lat, item.lon
        turn = 0
        if args.view:
            # Everything below is relative to the direction of travel until the row is written.
            turn = item.axis_deg if item.axis_deg is not None else item.look_deg
            if turn is None:
                raise ValueError("--view 需要道路方向，用于 --features 的线，或带 axis_deg 列的 --sites")
        ground = None if args.elevation else dem.sample(*pos)
        eyes = args.heights if ground is None else [ground+h for h in args.heights]
        if args.layer:
            profiles = rays.bands(dem, pos, eyes, layers.starts, turn)
        elif np is None:
            profiles = horizon.trace(dem, pos, eyes, [a+turn for a in angles], distances, args.refraction)
        else:
            profiles = rays.trace(dem, pos, eyes, turn)
        for eye, profile in zip(eyes, profiles):
            detail = []
            if args.layer:
                fit, outline, detail = layers.fit(profile, allowed)
                profile = list(zip(*outline))
            elif np is None:
                slope = horizon.interpolator(angles, profile)
                fit = horizon.match_profile(points, args.width, allowed or headings, fovs, slope, args.max_tilt)
            else:
                fit = template.fit(profile, allowed)
            row = {k: v for k, v in asdict(item).items() if k != "look_deg" or v is not None}
            row.update(site_no=seq, elevation_m=round(eye, 3),
                       agl_m=None if ground is None else round(eye-ground, 3))
            if args.view:
                row["view_deg"] = round((fit["heading_deg"]+180) % 360-180, 3)
                fit["heading_deg"] += turn
            row.update({key: round(v, 8) for key, v in fit.items()})
            row["heading_deg"] %= 360
            if turn:
                fit["turn"] = turn
            for v in detail[1:]:
                row[f"{v['name']}_rmse_px"] = v["rmse_px"]
                row[f"{v['name']}_m"] = v["median_m"]
            if detail:
                fit["layers"] = detail
            yield row, fit, profile
    return score


def output(args, results, points, fovs, angles, summary):
    rows = results.ranked(args.top, args.per_feature, args.separation_m)
    if args.format == "csv" and not args.svg:
        for n, row in enumerate(rows):
            if n == 0:
                writer = csv.DictWriter(sys.stdout, list(row), lineterminator="\n")
                writer.writeheader()
            writer.writerow(row)
        return
    ranking = list(rows)
    fit, profile = results.best
    main, *layers = fit.pop("layers", None) or [None]
    turn = fit.pop("turn", 0)
    angles = [a+turn for a in angles]
    slope = horizon.interpolator(angles, profile)
    report = horizon.fit_report(args, fit, slope, ranking, points, fovs, angles, profile)
    if layers:
        summary["layers"] = layers
        for point, seen in zip(report["best_points"], main["points"]):
            point.update({k: seen[k] for k in ("predicted_y", "residual_px", "distance_m")})
        for v in layers:
            v["relief_px"] = round(horizon.relief([(p["x"], p["y"]) for p in v["points"]], args.width, args.max_tilt), 4)
        flat = [v["name"] for v in layers if horizon.level_like(v["rmse_px"], v["relief_px"], args.width)]
        if flat:
            report["warnings"].append(f"首位的 {'、'.join(flat)} 起伏太小或误差太大，单看形状和一条平线差不多，对分辨地点帮助不大")
        loose = [v["name"] for v in layers if v["rmse_px"] > 3*max(fit["rmse_px"], args.pixel_error)]
        if loose:
            report["warnings"].append(f"首位的 {'、'.join(loose)} 对得明显比主山脊差。近处山形受树高和机位影响大，"
                                      "也可能是层次认错，可把首位机位交给 pose.py 细化后再看")
    if args.format == "json":
        print(dumps(dict(report, **summary)))
    elif args.format == "csv":
        writer = csv.DictWriter(sys.stdout, list(ranking[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(ranking)
    else:
        features = []
        for rank, row in enumerate(ranking, 1):
            props = {k: v for k, v in row.items() if k not in ("lat", "lon") and v is not None}
            props.update(rank=rank, name=f'{rank} · {row["name"] or row["source_id"]} · {error(row):.2f} px')
            features.append(overpass.feature("Point", [row["lon"], row["lat"]], props))
        if args.format == "geojson":
            print(dumps({"type": "FeatureCollection", "features": features, **summary}))
        else:
            print(overpass.as_kml(features, "山脊候选", "DEM "+summary["dem"]["source"]))


WORKER = None


def start_worker(args, inputs, lock):
    global WORKER
    terrain.LOCK = lock
    dem = horizon.open_dem(args)
    WORKER = compute(args, dem, *inputs, terrain.optional("numpy")), dem


def work(job):
    """Same rows as the serial path, or the message to report for this site."""
    score, dem = WORKER
    before = dem.downloads
    try:
        batch, problem = list(score(*job)), None
    except (ValueError, OSError) as exc:
        batch, problem = None, str(exc)
    return job, batch, problem, set(dem.seen), dem.downloads-before


def scored(args, dem, inputs, np, jobs):
    """Results in input order, computed here or in worker processes."""
    if args.jobs == 1:
        score = compute(args, dem, *inputs, np)
        for item, seq in jobs:
            try:
                yield item, seq, list(score(item, seq)), None
            except (ValueError, OSError) as exc:
                yield item, seq, None, str(exc)
        return
    context = multiprocessing.get_context("spawn")
    with ProcessPoolExecutor(args.jobs, context, start_worker, (args, inputs, context.Lock())) as pool:
        pending = deque()

        def collect():
            (item, seq), batch, problem, seen, count = pending.popleft().result()
            dem.seen |= seen
            dem.downloads += count
            return item, seq, batch, problem
        try:
            for job in jobs:
                pending.append(pool.submit(work, job))
                if len(pending) >= 16*args.jobs:
                    yield collect()
            while pending:
                yield collect()
        finally:
            for future in pending:
                future.cancel()


def run(args):
    if (args.heading is None) == (args.view is None):
        raise ValueError("--heading（真方位）和 --view（相对道路方向）选一个")
    if args.view:
        if not (args.features or args.sites) or args.near_heading is not None:
            raise ValueError("--view 用于 --features 的线或带 axis_deg 列的 --sites，不和 --near-heading 同用")
        args.heading = args.view
    distances = horizon.setup(args)
    points, headings, fovs, angles = horizon.fit_inputs(args)
    layers = read_layers(args)
    if args.near_heading is not None and not (args.sites and 0 <= args.near_heading <= 180):
        raise ValueError("--near-heading 取 0–180 度，与带 heading_deg 列的 --sites 同用")
    if not 1 <= args.jobs <= 64:
        raise ValueError("--jobs 须为 1–64")
    if not 0 <= args.top <= 100000 or (args.top == 0 and (args.format != "csv" or args.svg or args.separation_m)):
        raise ValueError("--top 须在 1–100000，完整流式表可用 --top 0 --format csv，不加 --svg 或 --separation-m")
    if not 0 <= args.separation_m < math.inf or args.progress < 0:
        raise ValueError("--separation-m 和 --progress 应为非负数")
    if args.per_feature and not (args.features or args.sites):
        raise ValueError("--per-feature 用于带不同 source_id 的 --features 或 --sites")
    if (len(points)*len(headings)*len(fovs) > 2_000_000 or
            len(angles)*len(args.heights) > 1_000_000):
        raise ValueError("单个机位的拟合表过大，可稀疏取点、调大 --heading / --fov 步长或减少高度")
    def workload(count):
        return {"sites": count, "heights_per_site": len(args.heights),
                "photo_points": len(points)+sum(len(v["points"]) for v in layers),
                "rays_per_site": len(angles), "distances_per_ray": len(distances),
                "terrain_samples": len(angles)*len(distances)*count,
                "camera_trials": len(args.heights)*count*len(headings)*len(fovs)}

    if args.dry_run:
        ground, args.ground = args.ground, None
        args.both_ways = args.both_ways or bool(ground and args.features)
        count = sum(1 for _ in sites.candidates(args))
        print(dumps(dict(workload(count), **({"ground_filter": "未计入，实际机位会更少"} if ground else {}))))
        return
    np = None
    if args.engine == "python" and (layers or args.jobs > 1):
        raise ValueError("--layer 和 --jobs 需要 NumPy，不能与 --engine python 同用")
    if args.engine != "python":
        try:
            np = terrain.optional("numpy")
        except ValueError:
            if args.engine == "numpy" or layers or args.jobs > 1:
                raise
    if np is None and args.dem != "terrarium":
        raise ValueError("GeoTIFF 和 Copernicus 需要 NumPy 与 Rasterio，可用 --engine numpy 或 --dem terrarium")
    engine = "numpy" if np is not None else "python"
    source = iter(sites.candidates(args))
    first = next(source)
    dem = horizon.open_dem(args)
    results = None
    try:
        key = signature(args, points, engine) if args.checkpoint else ""
        results = Results(args.checkpoint, key)
        start = last = time.monotonic()
        reused = results.completed
        south, west, north, east = 90, 180, -90, -180
        seq = 0

        def remaining():
            nonlocal south, west, north, east, seq
            for seq, site in enumerate(itertools.chain([first], source), 1):
                south, west = min(south, site.lat), min(west, site.lon)
                north, east = max(north, site.lat), max(east, site.lon)
                if seq > reused:
                    yield site, seq

        stream = scored(args, dem, (points, headings, fovs, angles, distances), np, remaining())
        while True:
            try:
                item = next(stream, None)
            except KeyboardInterrupt:
                results.commit()
                raise
            if item is None:
                break
            site, done, batch, problem = item
            if problem:
                results.commit()
                stream.close()
                raise ValueError(f"机位 {done}（{site.source_id}）计算失败。{problem}")
            results.append(done, batch)
            now = time.monotonic()
            if done % 64 == 0 or now-last >= 2:
                results.commit()
                last = now
            if args.progress and done % args.progress == 0:
                print(f"已算 {done} 处，复用 {reused} 处，本次 {now-start:.1f} 秒", file=sys.stderr)
        if seq < reused:
            raise ValueError("候选数量少于断点记录，无法复用")
        results.commit()
        summary = {**workload(seq), "reused_sites": reused, "fits": seq*len(args.heights),
                   "sample_bbox": [south, west, north, east], "engine": engine,
                   "elapsed_s": round(time.monotonic()-start, 4), "dem": horizon.dem_info(args, dem)}
        output(args, results, points, fovs, angles, summary)
        if args.overlay:
            row = next(itertools.islice(results.ranked(args.overlay_rank, args.per_feature, args.separation_m), args.overlay_rank-1, None), None)
            try:
                if row is None:
                    raise ValueError("--overlay-rank 超出名次")
                horizon.draw_overlay(args, dem, row, points)
            except (ValueError, OSError) as exc:
                raise ValueError(f"排名已照常输出，叠图没有画成。{exc}") from exc
    finally:
        if results:
            results.db.close()
        if hasattr(dem, "close"):
            dem.close()


def main():
    p = horizon.Parser(description=__doc__+" WGS84，先纬度后经度。仅请求所选高程，不上传照片。")
    p.set_defaults(cmd="scan")
    sites.add_args(p.add_argument_group("候选来源（也可用 sites.py 预览）"))
    ridge = p.add_argument_group("山脊和相机")
    horizon.add_fit_args(ridge)
    next(a for a in ridge._group_actions if a.dest == "heading").required = False
    ridge.add_argument("--view", nargs="+", type=float, metavar="DEG",
                       help="代替 --heading，镜头相对行进方向的角度，右正左负，如 -20 10 2。来回两个方向都算，适合照片里看得见路的情况")
    ridge.add_argument("--near-heading", type=float, metavar="DEG",
                       help="只试与 --sites 表中 heading_deg 相差不超过多少度的朝向，用于核对 landmarks.py 的名单")
    many = p.add_argument_group("多层山脊（需 NumPy）")
    many.add_argument("--layer", action="append", metavar="FILE[:MIN:MAX]",
                      help="主山脊以外的另一层山脊，x,y 两列 CSV，可重复。能估距离时加最近、最远公里数，如 near.csv:0.8:2.3")
    many.add_argument("--height", type=int, help="照片原高，像素。给出后由天际线估计俯仰并修正，镜头明显低头或抬头时有用，照片未裁切才准")
    many.add_argument("--pixel-error", type=float, default=2, help="多层比对时轮廓读数的误差，默认 2 像素")
    many.add_argument("--dem-error-m", type=float, default=8, help="多层比对时地形和树高的误差，默认 8 米，近处影响更大")
    horizon.add_trace_args(p.add_argument_group("地形"), scan=True)
    p.add_argument("--engine", choices=("auto", "numpy", "python"), default="auto",
                   help="默认有 NumPy 就用，否则纯 Python。大批量可用 NumPy 加速")
    p.add_argument("--jobs", type=int, default=1, help="并行进程数，默认 1，需 NumPy")
    p.add_argument("--dry-run", action="store_true", help="只统计采样量，不取高程、不读写断点")
    p.add_argument("--checkpoint", type=Path, help="新建或续算 SQLite 断点，保留所有机位与高度的最优拟合")
    p.add_argument("--progress", type=int, default=0, metavar="N", help="每 N 个机位向标准错误报告进度")
    p.add_argument("--top", type=int, default=20, help="返回前 N 项，默认 20。0 用于完整 CSV")
    p.add_argument("--per-feature", action="store_true", help="每个 source_id 只展示一项，用于对比不同线段或群组")
    p.add_argument("--separation-m", type=float, default=0, help="展示与更靠前的入选点相距至少多少米的候选")
    p.add_argument("--format", choices=("json", "csv", "geojson", "kml"), default="json",
                   help="默认 JSON 含首项逐点残差，其他格式导出排名")
    try:
        run(p.parse_args())
    except (ValueError, OSError, KeyError, TypeError, AttributeError, ArithmeticError, csv.Error, sqlite3.Error) as exc:
        p.error(str(exc))
    except KeyboardInterrupt:
        p.exit(130, "已中断。指定过 --checkpoint 时，原命令可复用已提交的批次。\n")


if __name__ == "__main__":
    main()
