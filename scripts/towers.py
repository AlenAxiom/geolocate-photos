#!/usr/bin/env python3
"""按成排塔的横坐标和可选像高搜索 OSM 电力线。输出候选和相机解，不判断地点。"""
import argparse
import heapq
import itertools
import json
import math
import sqlite3
import struct
import sys
from dataclasses import dataclass
from pathlib import Path

import camera
import geo
import horizon
import overpass
import powerlines
import sites
import terrain


def lenses(a):
    if a.focal_px is None:
        values = a.fov or [20, 100, 5]
        grid = horizon.search_grid(values, False)
        scale = lambda x: geo.focal_px(a.width, x)
    else:
        values = a.focal_px
        if (len(values) > 3 or not all(0 < v < math.inf for v in values)
                or len(values) > 1 and values[1] < values[0]):
            raise ValueError("--focal-px 需要正数且范围须递增，如 --focal-px 900 或 --focal-px 800 1200 50")
        start, end = values[0], values[1] if len(values) > 1 else values[0]
        step = values[2] if len(values) == 3 else (end-start)/20 or 1
        grid = horizon.grid(start, end, step)
        scale = float
    if len(values) > 1 and values[1] > grid[-1]+1.e-9:
        grid.append(values[1])
    return [scale(x) for x in grid]


def prepare(a):
    n = len(a.x)
    if n < 3 or a.width <= 0 or not all(0 <= x <= a.width for x in a.x) or len(set(a.x)) < n:
        raise ValueError("--x 需要至少三个互异的图内横坐标，--width 须为正")
    if a.cx is None:
        a.cx = a.width/2
    if not math.isfinite(a.cx):
        raise ValueError("--cx 需要有限的像素坐标")
    if a.height_m and not a.height_px:
        raise ValueError("--height-m 需同时给出 --height-px")
    if a.height_m and len(a.height_m) == 1:
        a.height_m *= n
    order = sorted(range(n), key=a.x.__getitem__)
    for key in ("x", "height_px", "height_m", "base_y"):
        column = getattr(a, key)
        if column is None:
            continue
        if len(column) != n or not all(map(math.isfinite, column)) or (key.startswith("height") and min(column) <= 0):
            raise ValueError(f"--{key.replace('_', '-')} 须与 --x 一一对应，塔高应为正的有限数")
        setattr(a, key, [column[i] for i in order])
    if (a.base_y is None) != (a.horizon_y is None) or not math.isfinite(a.horizon_y or 0):
        raise ValueError("--base-y 与 --horizon-y 同时使用，给出塔基行及水平线行")
    if a.bbox:
        sites.bbox_ok(a.bbox)
    if a.heading:
        start, end = a.heading
        if not abs(end-start) <= 360:
            raise ValueError("--heading 起止方位应为有限数且不超过一圈，如 --heading 350 10")
        a.heading = (start % 360, 360 if abs(end-start) == 360 else (end-start) % 360)
    if a.span_m and not 0 <= a.span_m[0] <= a.span_m[1] < math.inf:
        raise ValueError("--span-m 需要非负的最小、最大档距，单位为米")
    if not 0 <= a.max_turn <= 180 or not 0 <= a.max_rmse_px < math.inf or a.top < 1:
        raise ValueError("--max-turn 取 0–180°，--max-rmse-px 为非负有限数，--top 至少为 1")
    if not -100 <= a.agl < math.inf:
        raise ValueError("--agl 需为不低于 -100 的有限数")
    if a.dem is None and a.cache:
        raise ValueError("高程核对需要显式指定 --dem，如 --dem terrarium --offline")
    a.focals = lenses(a)
    a.u = [x-a.cx for x in a.x]
    a.shape = a.height_m or [1]*n
    a.coeff = demean(a.u)
    if a.height_px:
        a.coeff += remove(a.height_px, a.shape)
    a.norm = geo.dot(a.coeff, a.coeff)
    if not 0 < a.norm < math.inf:
        raise ValueError("像素坐标或塔高超出数值范围，请检查 --x、--cx 和塔高单位")


@dataclass
class Segment:
    way: int
    part: int
    tags: dict
    start: int
    nodes: list
    skip: int = None

    def visible(self):
        return self.nodes if self.skip is None else self.nodes[:self.skip]+self.nodes[self.skip+1:]


def matches(tags, a):
    for key in ("voltage", "circuits"):
        wanted = getattr(a, key)
        if wanted and wanted not in [v.strip() for v in tags.get(key, "").split(";")]:
            return False
    return True


def turn(p, q, r):
    return geo.delta(geo.bearing(q, r), geo.bearing(q, p)+180)


def segments(a, counts):
    n = len(a.x)
    for way, part, tags, nodes in powerlines.read(a.input, a.bbox, counts):
        if len(nodes) < n or not matches(tags, a):
            continue
        inside = [sites.inside(p[0], p[1], a.bbox) for p in nodes]
        if not any(inside):
            continue
        counts["parts"] += 1
        # Split on missing, out-of-area or invalid spans, without joining
        # unrelated ways or treating a clipped gap as an invisible tower.
        run = 0
        for j, p in enumerate(nodes):
            if not inside[j]:
                run = 0
                continue
            if run:
                q = nodes[j-1]
                if p[:2] == q[:2] or (a.span_m and not a.span_m[0] <= geo.distance(q, p) <= a.span_m[1]):
                    run = 0
                elif run >= 2 and a.max_turn < 180 and abs(turn(nodes[j-2], q, p)) > a.max_turn:
                    run = 1
            run += 1
            if run >= n:
                start = j-n+1
                yield Segment(way, part, tags, start, nodes[start:j+1])
            if a.allow_skip and run > n:
                start = j-n
                for skip in range(1, n):
                    yield Segment(way, part, tags, start, nodes[start:j+1], skip)


def demean(v):
    mean = sum(v)/len(v)
    return [x-mean for x in v]


def remove(v, basis):
    k = geo.dot(v, basis)/geo.dot(basis, basis)
    return [x-k*y for x, y in zip(v, basis)]


class Ops:
    """Same equations on scalars and on chunks of independent segments."""

    def __init__(self, np=None):
        self.np = np
        self.m = np or math
        self.atan2 = np.arctan2 if np else math.atan2
        self.maximum = np.maximum if np else max
        self.where = np.where if np else lambda cond, a, b: a if cond else b


def seed(points, a, f, op):
    # Local east/north. Let c,s be cos/sin(yaw), and R,Z the right/forward
    # coordinates of the map origin seen from the camera. Each bearing gives
    # (f*E - u*N)c + (-f*N - u*E)s + f*R - u*Z = 0, u = x-cx.
    # Eliminate R and a common tower-height scale, then project out Z.
    x = demean([f*e-u*n for (e, n), u in zip(points, a.u)])
    y = demean([-f*n-u*e for (e, n), u in zip(points, a.u)])
    if a.height_px:
        x += remove([-h*n for (_, n), h in zip(points, a.height_px)], a.shape)
        y += remove([-h*e for (e, _), h in zip(points, a.height_px)], a.shape)
    zx, zy = geo.dot(x, a.coeff)/a.norm, geo.dot(y, a.coeff)/a.norm
    scale = geo.dot(x, x)+geo.dot(y, y)
    x = [v-zx*t for v, t in zip(x, a.coeff)]
    y = [v-zy*t for v, t in zip(y, a.coeff)]
    # Eigenvector of the smaller eigenvalue, with the origin in front.
    diff, cross = geo.dot(y, y)-geo.dot(x, x), -2*geo.dot(x, y)
    theta = .5*op.atan2(cross, diff)
    z = zx*op.m.cos(theta)+zy*op.m.sin(theta)
    return theta+math.pi*(z < 0), abs(z), op.m.hypot(diff, cross) > scale*1.e-20


def fit(points, a, f, op):
    """Reproject at each trial focal length. R and a free height are linear
    least-squares fits. Two-variable Gauss-Newton updates reduce pixel error
    when more than the minimal three bearings are available."""
    theta, z, valid = seed(points, a, f, op)
    iterations = 1 if not a.height_px and len(points) == 3 else 4
    best = None
    for step in range(iterations):
        c, s = op.m.cos(theta), op.m.sin(theta)
        right = [c*e-s*n for e, n in points]
        forward = [s*e+c*n for e, n in points]
        depths = [z+t for t in forward]
        w = [f/op.maximum(d, 1.e-6) for d in depths]
        ww = geo.dot(w, w)
        r = sum(q*(u-q*x) for q, u, x in zip(w, a.u, right))/ww
        px = [q*(r+x) for q, x in zip(w, right)]
        errors = [x-u for x, u in zip(px, a.u)]
        heights, ph = [], []
        if a.height_px:
            heights = a.height_m or [geo.dot(w, a.height_px)/ww]*len(points)
            ph = [q*h for q, h in zip(w, heights)]
            errors += [x-h for x, h in zip(ph, a.height_px)]
        ok = valid
        for d in depths:
            ok = ok & (d > 1.e-6)
        for l, h in zip(px, px[1:]):
            ok = ok & (l < h)
        score = op.m.sqrt(geo.dot(errors, errors)/len(errors))
        score = op.where(ok & op.m.isfinite(score), score, math.inf)
        current = score, theta, r, z
        if best is None:
            best = current
        else:
            better = score < best[0]
            best = tuple(op.where(better, v, old) for v, old in zip(current, best))
        if step+1 == iterations:
            break

        # Jacobian for Z and yaw, projected off the fitted nuisance columns.
        dz = remove([-p*q/f for p, q in zip(px, w)], w)
        dt = remove([-q*(v+p*u/f) for q, v, p, u in zip(w, forward, px, right)], w)
        if ph:
            hz = [-p*q/f for p, q in zip(ph, w)]
            ht = [v*u for v, u in zip(hz, right)]
            dz += hz if a.height_m else remove(hz, w)
            dt += ht if a.height_m else remove(ht, w)
        zz, tt, zt = geo.dot(dz, dz), geo.dot(dt, dt), geo.dot(dz, dt)
        ez, et = geo.dot(dz, errors), geo.dot(dt, errors)
        det = op.maximum(zz*tt*(1+1.e-10)-zt*zt, 1.e-24)
        z = z+(zt*et-tt*ez)/det
        theta = theta+(zt*ez-zz*et)/det
    return best


def local(seg):
    nodes = seg.visible()
    return [(0., 0.)]+[camera.planar(nodes[0], p) for p in nodes[1:]]


def true_heading(lat, theta, r, z, op):
    # Parallel-transport the local camera axes along the origin -> site arc.
    beta = theta+op.atan2(-r, -z)
    arc = op.m.hypot(r, z)/geo.R
    final = op.atan2(op.m.sin(beta), op.m.cos(beta)*op.m.cos(arc)-op.m.tan(op.m.radians(lat))*op.m.sin(arc))
    return op.m.degrees(theta+final-beta) % 360


def trials(points, lat, a, op):
    for direction in (1, -1):
        for f in a.focals:
            score, theta, r, z = fit(points[::direction], a, f, op)
            valid = (score <= a.max_rmse_px+1.e-9) & (op.m.hypot(r, z) < math.pi*geo.R)
            if a.heading:
                heading = true_heading(lat, theta, r, z, op)
                start, span = a.heading
                valid = valid & ((heading-start+1.e-8) % 360 <= span+2.e-8)
            yield op.where(valid, score, math.inf), direction, f, theta, r, z


def scan_batch(batch, a, op):
    """Return the best RMSE for each segment and the count of all accepted poses."""
    np = op.np
    if np is None:
        best, count = [], 0
        for seg in batch:
            scores = [t[0] for t in trials(local(seg), seg.nodes[0][0], a, op)]
            count += sum(map(math.isfinite, scores))
            best.append(min(scores))
        return best, count

    points = np.asarray([local(seg) for seg in batch]).transpose(1, 2, 0).copy()
    lat = np.asarray([seg.nodes[0][0] for seg in batch])
    best, count = np.full(len(batch), np.inf), 0
    with np.errstate(divide="ignore", invalid="ignore", over="ignore"):
        for score, *_ in trials(list(points), lat, a, op):
            count += int(np.count_nonzero(np.isfinite(score)))
            np.minimum(best, score, out=best)
    return best.tolist(), count


def search(a, op):
    counts = dict(parts=0, missing_nodes=0, segments=0, candidates=0, poses=0, best_ties=0)
    stream, heap, lowest = segments(a, counts), [], math.inf
    batch_size = max(1, 32768//len(a.x)) if op.np else 256
    while True:
        batch = list(itertools.islice(stream, batch_size))
        if not batch:
            break
        scores, count = scan_batch(batch, a, op)
        counts["poses"] += count
        for seg, score in zip(batch, scores):
            counts["segments"] += 1
            if not math.isfinite(score):
                continue
            # Numerical noise must not break the widespread 3-bearing ties.
            key = round(score, 6)
            counts["candidates"] += 1
            if key < lowest:
                lowest, counts["best_ties"] = key, 0
            if key == lowest:
                counts["best_ties"] += 1
            item = -key, -counts["segments"], seg
            if len(heap) < a.top:
                heapq.heappush(heap, item)
            elif item > heap[0]:
                heapq.heapreplace(heap, item)
        if a.progress:
            print(f"已比较 {counts['segments']} 段，有解 {counts['candidates']} 段", file=sys.stderr)
    counts["trials"] = counts["segments"]*len(a.focals)*2
    candidates, last, rank = [], None, 0
    for i, (key, _, seg) in enumerate(sorted(heap, reverse=True), 1):
        if key != last:
            rank, last = i, key
        candidates.append(dict(candidate_id=i, **describe(seg, a, rank)))
    return counts, candidates


def sensitivity(site, nodes, a, f, heading, free):
    try:
        bearings = [geo.bearing(site, p) for p in nodes]
        value = camera.position_sensitivity(site, list(zip(nodes, a.x)), bearings, f, heading, free)
        return round(value, 3) if math.isfinite(value) else None
    except (ValueError, ArithmeticError):
        return None


def station(seg, trial):
    theta, r, z = trial[3:]
    return geo.project(seg.nodes[0][:2], math.degrees(theta+math.atan2(-r, -z)), math.hypot(r, z))


def pose(seg, xy, a, trial):
    score, direction, f, theta, r, z = trial
    site = station(seg, trial)
    heading = true_heading(seg.nodes[0][0], theta, r, z, Ops())
    c, s = math.cos(theta), math.sin(theta)
    nodes = seg.visible()[::direction]
    indices = [seg.start+i for i in range(len(seg.nodes)) if i != seg.skip][::direction]
    pts = xy[::direction]
    depths = [z+s*e+c*n for e, n in pts]
    scales = [f/d for d in depths]
    heights = a.height_m
    if a.height_px and not heights:
        heights = [geo.dot(scales, a.height_px)/geo.dot(scales, scales)]*len(nodes)
    obs = []
    x_errors, h_errors = [], []
    for i, ((e, n), p) in enumerate(zip(pts, nodes)):
        right = r+c*e-s*n
        pred = a.cx+scales[i]*right
        x_errors.append(pred-a.x[i])
        row = dict(node_index=indices[i], x_px=a.x[i], predicted_x_px=round(pred, 6),
                   residual_x_px=round(x_errors[-1], 6),
                   azimuth_deg=round((heading+math.degrees(math.atan2(right, depths[i]))) % 360, 7) % 360,
                   depth_m=round(depths[i], 4), distance_m=round(geo.distance(site, p), 3))
        if a.height_px:
            h = scales[i]*heights[i]
            h_errors.append(h-a.height_px[i])
            row.update(height_px=a.height_px[i], height_m=round(heights[i], 4),
                       predicted_height_px=round(h, 6), residual_height_px=round(h_errors[-1], 6))
        if a.base_y:
            row.update(base_y=a.base_y[i],
                       inferred_base_above_eye_m=round((a.horizon_y-a.base_y[i])/scales[i], 3))
        obs.append(row)
    # --fov refers to a centred frame of the given width. After an asymmetric
    # crop, the angle between the frame edges is different.
    frame_fov = math.atan2(a.width-a.cx, f)+math.atan2(a.cx, f)
    result = dict(geo.coords(site), direction=direction, heading_deg=round(heading, 7) % 360,
                  focal_px=round(f, 6), fov_deg=round(2*math.degrees(math.atan2(a.width/2, f)), 7),
                  frame_fov_deg=round(math.degrees(frame_fov), 7),
                  rmse_px=round(score, 6), x_rmse_px=round(camera.rms(x_errors), 6), observations=obs,
                  fixed_focal_x_m_per_px=sensitivity(site, nodes, a, f, heading, False))
    if len(a.focals) > 1:
        result["free_focal_x_m_per_px"] = sensitivity(site, nodes, a, f, heading, True) if len(nodes) >= 4 else None
    if h_errors:
        result["height_rmse_px"] = round(camera.rms(h_errors), 6)
    return result


def describe(seg, a, rank):
    xy, nodes = local(seg), seg.nodes
    fits = [t for t in trials(xy, nodes[0][0], a, Ops()) if math.isfinite(t[0])]
    fits.sort(key=lambda t: round(t[0], 6))
    if not fits:
        raise ValueError("候选处在数值筛选边界，可调整误差范围或使用 --engine python 复核")
    start = station(seg, fits[0])
    shifts = [geo.distance(start, station(seg, t)) for t in fits]
    focals = [round(t[2], 6) for t in fits]
    keep = set(range(len(fits))) if a.all_poses else {shifts.index(max(shifts))}
    for d in (1, -1):
        group = [i for i, t in enumerate(fits) if t[1] == d]
        if group:
            keep.update((group[0], min(group, key=focals.__getitem__), max(group, key=focals.__getitem__)))
    poses = [pose(seg, xy, a, fits[i]) for i in sorted(keep)]
    positions = [dict(geo.coords(p), index=seg.start+i, node_id=p[2] or None,
                      power=powerlines.KINDS[p[3]], skipped=(i == seg.skip)) for i, p in enumerate(nodes)]
    spans = [round(geo.distance(p, q), 3) for p, q in zip(nodes, nodes[1:])]
    bearings = [round(geo.bearing(p, q), 5) % 360 for p, q in zip(nodes, nodes[1:])]
    turns = [round(turn(p, q, r), 5) for p, q, r in zip(nodes, nodes[1:], nodes[2:])]
    return dict(rank=rank, way_id=seg.way, part=seg.part, tags=seg.tags, nodes=positions,
                spans_m=spans, span_bearings_deg=bearings, turns_deg=turns, best=poses[0], pose_count=len(fits),
                focal_range_px=[min(focals), max(focals)], max_shift_from_best_m=round(max(shifts), 3),
                alternatives=poses[1:])


def nearby(path):
    if path.stat().st_size > 128 << 20:
        raise ValueError("--near 适用于小范围 GeoJSON，请将文件控制在 128 MiB 内")
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if data.get("type") != "FeatureCollection":
        raise ValueError("--near 需要 GeoJSON FeatureCollection，如 overpass.py 导出的点或线")
    features = []
    for i, f in enumerate(data["features"]):
        tags, g = f.get("properties") or {}, f["geometry"]
        xy = g["coordinates"]
        ident = tags.get("osm_id", f.get("id", i))
        if g["type"] == "Point":
            features.append((ident, sites.position(xy), None))
        elif g["type"] in ("LineString", "MultiLineString"):
            for line in [xy] if g["type"] == "LineString" else xy:
                points = list(map(sites.position, line))
                if len(points) < 2:
                    raise ValueError("--near 每段折线至少需要两个点")
                features.extend((ident, p, q) for p, q in zip(points, points[1:]))
        else:
            raise ValueError("--near 支持 Point、LineString 和 MultiLineString，可用水体边线")
    return features


def closest(pt, features):
    best, result = math.inf, None
    for ident, p, q in features:
        dist = geo.distance(pt, p) if q is None else overpass.segment_distance(pt[::-1], p[::-1], q[::-1])
        if dist < best:
            best, result = dist, {"feature_id": ident, "distance_m": round(dist, 2)}
    return result


def context(a, candidates):
    # Optional checks apply only to reported best poses. Never fetch DEM
    # tiles for the full search or silently re-rank a truncated list.
    features = nearby(a.near) if a.near else None
    dem = horizon.open_dem(a) if a.dem else None
    try:
        for item in candidates:
            best = item["best"]
            site = best["lat"], best["lon"]
            if dem:
                eye = dem.sample(*site)+a.agl
                best["eye_m"] = round(eye, 3)
            if features is not None:
                best["nearest"] = closest(site, features)
            nodes = [n for n in item["nodes"] if not n["skipped"]]
            for p, obs in zip(nodes[::best["direction"]], best["observations"]):
                xy = p["lat"], p["lon"]
                if features is not None:
                    p["nearest"] = closest(xy, features)
                if dem:
                    ground = dem.sample(*xy)
                    p["ground_m"] = round(ground, 3)
                    obs["dem_base_above_eye_m"] = round(ground-eye, 3)
                    if a.base_y:
                        pred = a.horizon_y-(ground-eye)*best["focal_px"]/obs["depth_m"]
                        obs.update(predicted_base_y=round(pred, 4), residual_base_y_px=round(pred-obs["base_y"], 4))
        if dem:
            info = getattr(dem, "info", {"source": horizon.CREDIT, "zoom": a.zoom})
            return dict(info, agl_m=a.agl, downloaded=dem.downloads)
    finally:
        if hasattr(dem, "close"):
            dem.close()


def run(a):
    prepare(a)
    np = None
    if a.engine != "python":
        try:
            np = terrain.optional("numpy")
        except ValueError:
            if a.engine == "numpy":
                raise
    counts, candidates = search(a, Ops(np))
    warnings = ["OSM 折点可能不是塔，缺标和分段会漏解。名次只比较所试几何，展示上限由 --top 控制。"]
    if len(a.x) == 3 and not a.height_px:
        warnings.append("三列像素没有独立的拟合检验，许多线路和焦距可同为零残差。并列项按输入顺序展示。")
    if counts["best_ties"] > a.top:
        warnings.append(f"首位有 {counts['best_ties']} 段并列，当前只展示其中 {a.top} 段。")
    if a.height_px and not a.height_m:
        warnings.append("假定同组塔等高，每个机位单独拟合共用塔高。")
    if len(a.focals) > 1:
        warnings.append("同一段可有多个解。范围只含通过筛选的离散焦距，--all-poses 可列出全部样本。")
    if a.base_y or a.near or a.dem:
        warnings.append("塔基行不参与排名。DEM 与邻近信息只核对已展示各段的首解。")
    dem = context(a, candidates) if a.near or a.dem else None
    filters = dict(bbox=a.bbox, voltage=a.voltage, circuits=a.circuits, span_m=a.span_m,
                   max_turn_deg=a.max_turn, allow_skip=a.allow_skip, heading_start_span_deg=a.heading)
    return dict(attribution=overpass.COPYRIGHT, engine="numpy" if np else "python",
                width=a.width, cx=a.cx, x=a.x, height_px=a.height_px, height_m=a.height_m,
                base_y=a.base_y, horizon_y=a.horizon_y, focal_grid_px=a.focals,
                max_rmse_px=a.max_rmse_px, filters=filters,
                counts=counts, candidates=candidates, warnings=warnings, dem=dem)


def export(result, fmt):
    if fmt == "json":
        return json.dumps(result, ensure_ascii=False, allow_nan=False)
    features = []
    for item in result["candidates"]:
        label = f"候选 {item['candidate_id']} · 第 {item['rank']} 名 · way/{item['way_id']}"
        attrs = {k: v for k, v in item.items() if k not in ("best", "alternatives")}
        xy = [[p["lon"], p["lat"]] for p in item["nodes"]]
        features.append(overpass.feature("LineString", xy, dict(attrs, name=label)))
        for i, p in enumerate([item["best"]]+item["alternatives"]):
            title = f"{label} 机位 {i+1} · {p['focal_px']:.1f} px"
            properties = dict(p, candidate_id=item["candidate_id"], rank=item["rank"], name=title,
                              way_id=item["way_id"], part=item["part"])
            features.append(overpass.feature("Point", [p["lon"], p["lat"]], properties))
    meta = {k: v for k, v in result.items() if k != "candidates"}
    if fmt == "kml":
        for feature in features:
            attrs = feature["properties"]
            for k, v in attrs.items():
                if isinstance(v, (list, dict)):
                    attrs[k] = json.dumps(v, ensure_ascii=False, allow_nan=False)
        return overpass.as_kml(features, "输电塔与候选机位", json.dumps(meta, ensure_ascii=False, allow_nan=False))
    return json.dumps(dict(meta, type="FeatureCollection", features=features), ensure_ascii=False, allow_nan=False)


def parser():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("input", type=Path, help="powerlines.py 生成的 SQLite，或 Overpass JSON / GeoJSON")
    p.add_argument("--width", required=True, type=int, help="图宽，像素，与 x、焦距使用相同比例")
    p.add_argument("--cx", type=float, help="主点横坐标，默认图宽一半，裁切后可在图外")
    p.add_argument("--x", type=float, required=True, nargs="+", help="至少三座塔的横坐标，自动从左至右排列")
    p.add_argument("--height-px", type=float, nargs="+", help="逐塔像高，与输入的 x 同序，默认假设实际等高")
    p.add_argument("--height-m", type=float, nargs="+", help="配合像高，固定实际塔高（共用一个或逐塔给出）")
    lens = p.add_mutually_exclusive_group()
    lens.add_argument("--fov", type=float, nargs="+", help="按居中图宽换算的水平视场角，单值或起止及步长，默认 20 100 5 度")
    lens.add_argument("--focal-px", type=float, nargs="+", help="焦距像素，单值或起止及可选步长，默认分 20 份")
    p.add_argument("--heading", type=float, nargs=2, metavar=("START", "END"), help="真北顺时针，可跨北，如 350 10")
    p.add_argument("--bbox", type=float, nargs=4, metavar=("S", "W", "N", "E"), help="限定所有塔位，非机位")
    p.add_argument("--voltage", help="只保留含该电压的线路，单位 V，如 220000")
    p.add_argument("--circuits", help="只保留含该回路数的线路，如 2")
    p.add_argument("--span-m", nargs=2, type=float, metavar=("MIN", "MAX"), help="每档距离上下限，米")
    p.add_argument("--max-turn", type=float, default=180, help="相邻档的最大绝对转角，度，默认不限")
    p.add_argument("--allow-skip", action="store_true", help="另外尝试中间漏看一座塔")
    p.add_argument("--max-rmse-px", type=float, default=4, help="拟合像素均方根误差上限，默认 4")
    p.add_argument("--engine", choices=("auto", "python", "numpy"), default="auto", help="默认有 NumPy 就批量加速")
    p.add_argument("--progress", action="store_true", help="每批在标准错误报告累计数量")
    p.add_argument("--top", type=int, default=10, help="展示几段，默认 10，计数不截断")
    p.add_argument("--all-poses", action="store_true", help="每段展示全部合格解，默认各方向首解、焦距两端及距首解最远者")
    p.add_argument("--format", choices=("json", "geojson", "kml"), default="json")
    p.add_argument("-o", "--output", help="新文件，默认标准输出")
    p.add_argument("--near", type=Path, help="附加各首解机位和塔位到 GeoJSON 点、线的最近距离")
    p.add_argument("--base-y", type=float, nargs="+", help="与 x 同序的塔基行，仅作高差核对")
    p.add_argument("--horizon-y", type=float, help="水平线行，与 --base-y 同用")
    p.add_argument("--agl", type=float, default=1.7, help="核对 DEM 时相机离地米数，默认 1.7")
    horizon.add_dem_args(p, optional=True)
    return p


def main():
    p = parser()
    a = p.parse_args()
    try:
        if a.output not in (None, "-") and Path(a.output).exists():
            raise ValueError("输出文件已存在，请换用新的 -o 路径")
        overpass.write(export(run(a), a.format), a.output)
    except (OSError, ValueError, TypeError, LookupError, AttributeError, ArithmeticError,
            RuntimeError, sqlite3.Error, struct.error) as exc:
        p.error(f"搜索失败。{exc}")


if __name__ == "__main__":
    main()
