#!/usr/bin/env python3
"""由候选机位、朝向和视场角，算某个目标该不该出现在画面里、多大、被什么挡住，能不能据此排除。"""
import argparse
import csv
import json
import math
import sys
import time
from pathlib import Path

import camera
import geo
import horizon
import layout
import overpass
from sites import position
from terrain import COP

VISIBLE, HIDDEN, OUTSIDE, UNKNOWN = "应当可见", "可能被挡或太小", "不在画面里", "数据不够"
TILT = 8.  # Most that a photo without a known horizon is taken to point up or down, in degrees.
EDGE = .01  # Lens distortion, tilt and reading errors move things by about this share of the frame.
RING = [(0., 0.)]+[(r, a) for r in (.5, 1.) for a in range(0, 360, 60)]  # Trial offsets, as (share of error, bearing).


class Paced(horizon.Terrain):
    """The same tiles, asked for no faster than four a second."""

    def download(self, name, path):
        time.sleep(.25)
        super().download(name, path)


def open_dem(a):
    if a.dem == "terrarium":
        return Paced(a.zoom, a.cache or horizon.CACHE, a.offline, a.timeout, a.max_tiles)
    return horizon.open_dem(a)


def slope(height, away, eye, refraction):
    """Same curved-Earth relation as horizon.trace, for one point."""
    r = geo.R/(1-refraction)
    return (height-(r+height)*2*math.sin(away/(2*r))**2-eye)/((r+height)*math.sin(away/r))


# Buildings.

class Building:
    def __init__(self, ring, height, name, storeys=False):
        self.ring, self.height, self.name = ring, height, name
        self.extra = height/2 if storeys else 0.  # Counted at 3 m each, yet a storey can take 4.5 m.
        lats = [p[0] for p in ring]
        lons = [ring[0][1]+geo.delta(p[1], ring[0][1]) for p in ring]  # An outline may straddle 180 degrees.
        self.box = min(lats), min(lons), max(lats), max(lons)
        self.at = (self.box[0]+self.box[2])/2, geo.delta((self.box[1]+self.box[3])/2, 0)


def read_buildings(paths):
    """OSM outlines from GeoJSON, or the .npz written by layout.py fetch. Outlines with a gap come second."""
    out, torn = [], []
    for path in paths:
        if path.suffix.lower() == ".npz":
            from terrain import optional
            for k, (lat, lon, length, width, axis, height, _) in enumerate(layout.load(optional("numpy"), [path]).tolist()):
                ring = []
                for u, v in ((1, 1), (1, -1), (-1, -1), (-1, 1)):
                    t = math.radians(axis)
                    east = u*length/2*math.sin(t)+v*width/2*math.cos(t)
                    north = u*length/2*math.cos(t)-v*width/2*math.sin(t)
                    ring.append((lat+north/layout.M, lon+east/layout.M/math.cos(math.radians(lat))))
                out.append(Building(ring, height, f"{path.stem}/{k}"))
            continue
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        if data.get("type") != "FeatureCollection":
            raise ValueError(f"{path.name} 需要 GeoJSON FeatureCollection，Overpass 结果先用 overpass.py 转换")
        for k, f in enumerate(data["features"]):
            tags, g = f.get("properties") or {}, f.get("geometry") or {}
            if "building" not in tags and "building:part" not in tags and any(
                    key in tags for key in ("highway", "railway", "waterway", "landuse", "natural")):
                continue
            rings, loose = layout.outlines(tags, g)
            height, name = layout.tall(tags), str(tags.get("name") or tags.get("osm_id") or f.get("id") or k)
            storeys = not layout.tall(dict(tags, **{"building:levels": ""}))
            out += [Building([position(p) for p in ring[:-1]], height, name, storeys) for ring in rings]
            if loose:
                torn.append(Building([position(p) for line in loose for p in line], height, name))
    return out, torn


class Flat:
    """Metres east and north of the camera. Good to a few centimetres at building ranges."""

    def __init__(self, site):
        self.lat, self.lon = site
        self.ky = layout.M
        self.kx = self.ky*math.cos(math.radians(site[0]))

    def xy(self, p):
        return ((p[1]-self.lon+180) % 360-180)*self.kx, (p[0]-self.lat)*self.ky


def crossings(ring, dx, dy):
    """Distances along the ray from the origin at which it meets a closed ring."""
    out = []
    for (x1, y1), (x2, y2) in zip(ring, ring[1:]+ring[:1]):
        ex, ey = x2-x1, y2-y1
        det = dx*ey-dy*ex
        if abs(det) < 1.e-12:
            continue
        t, u = (x1*ey-y1*ex)/det, (x1*dy-y1*dx)/det
        if 0 <= u < 1:
            out.append(t)
    return sorted(out)


# One target seen from one trial camera.

class Scene:
    def __init__(self, a, dem, buildings, torn=()):
        self.a, self.dem, self.buildings, self.torn = a, dem, buildings, torn
        self.ground, self.near, self.gaps, self.own = {}, [], [], []

    def focus(self, site, spot, margin):
        """Keep the outlines that lie close to one line of sight, and note those around the target."""
        flat = Flat(site)
        x, y = flat.xy(spot)
        d = math.hypot(x, y)

        def close(b, scale=1, least=0):
            u, v = flat.xy(b.at)
            half = math.hypot(b.box[2]-b.box[0], (b.box[3]-b.box[1])*flat.kx/flat.ky)*flat.ky/2
            size = max(half*scale, least)+margin
            return abs(u*y-v*x)/d <= size and -size <= (u*x+v*y)/d <= d+size
        self.near = [b for b in self.buildings if close(b)]
        self.gaps = [b for b in self.torn if close(b, 3, 30)]  # The missing part may reach further.
        around = Flat(spot)
        self.own = [b for b in self.near if sum(t > 0 for t in crossings([around.xy(p) for p in b.ring], 0, 1)) % 2]

    def height_at(self, p):
        if self.dem is None:
            return 0.
        key = round(p[0], 7), round(p[1], 7)
        if key not in self.ground:
            self.ground[key] = self.dem.sample(*p)
        return self.ground[key]

    def eye(self, site):
        if self.a.elevation is not None:
            return self.a.elevation
        return self.height_at(site)+self.a.agl

    def doubt(self, away):
        """Slope error from the elevation data. Places close together share most of it."""
        if self.dem is None:
            return 0.
        return self.a.dem_error*min(1, math.sqrt(away/1000))/max(away, 1)

    def terrain(self, site, eye, bearing, away, base):
        """Steepest ground in each stretch between the camera and the target: (slope, distance)."""
        if self.dem is None:
            r = geo.R/(1-self.a.refraction)
            horizon_m = r*math.acos((r+base)/(r+eye)) if self.a.flat and eye > base else math.inf
            return [(slope(base, horizon_m, eye, self.a.refraction), horizon_m)] if horizon_m < away else []
        near, far = self.a.skip_near, away-self.a.skip_target
        if far <= near:
            return []
        count = max(2, math.ceil((far-near)/self.a.step_m)+1)
        steps = [near+(far-near)*i/(count-1) for i in range(count)]
        parts = [[d for d in steps if low <= d < high] for low, high in ((0, 100), (100, 300), (300, 1000), (1000, math.inf))]
        return [horizon.trace(self.dem, site, [eye], [bearing], part, self.a.refraction)[0][0][:2] for part in parts if part]

    def roof(self, b, height, near, far, base, eye):
        """Steepest line over a flat roof. From above it, the far edge is what hides."""
        floor = self.height_at(b.at) if self.dem is not None else base
        return max(slope(floor+max(0, height), max(d, .5), eye, self.a.refraction) for d in (near, far))

    def wall(self, b, near, far, away, base, eye):
        """Slopes of the lowest, expected and highest roof line. With no height only the last is a guess.
        Errors of the building, of the ground below it and of the target may all point the same way."""
        e, doubt = self.a.building_error, self.doubt(near)+self.doubt(away)
        if not b.height > 0:
            return {"building": b, "distance": near, "slope": None,
                    "top": self.roof(b, self.a.unknown_height, near, far, base, eye)+doubt}
        low, middle, high = (self.roof(b, h, near, far, base, eye) for h in (b.height-e, b.height, b.height+e+b.extra))
        return {"building": b, "distance": near, "slope": (low-doubt, middle), "top": high+doubt}

    def walls(self, site, eye, bearing, away, base, target):
        """Every building crossed before the target, with the slope of its roof line."""
        flat = Flat(site)
        dx, dy = math.sin(math.radians(bearing)), math.cos(math.radians(bearing))
        found = []
        for b in self.near:
            hits = crossings([flat.xy(p) for p in b.ring], dx, dy)
            if sum(t < 0 for t in hits) % 2 == 1:  # The camera stands inside this outline.
                found.append({"building": b, "distance": 0., "inside": True})
                continue
            ahead = [t for t in hits if 0 < t < away]
            if ahead and not self.itself(b, target):
                found.append(dict(self.wall(b, ahead[0], ahead[-1], away, base, eye), inside=False))
        return found

    def itself(self, b, target):
        """The target, or the building it stands on, is not an obstruction. A higher one around it may be."""
        return b in self.own and b.height-self.a.building_error <= target["height"]+target["height_error"]

    def between(self, site, spot, radius, base, eye, target):
        """Buildings in the way from some place within the error, including any between the trial places."""
        flat, out = Flat(spot), []
        x, y = flat.xy(site)
        d = math.hypot(x, y)
        axis, reach = math.atan2(x, y), math.asin(radius/d)
        for b in self.near:
            if self.itself(b, target):
                continue
            ring = [flat.xy(p) for p in b.ring]
            turns = [(math.atan2(u, v)-axis+math.pi) % (2*math.pi)-math.pi for u, v in ring]
            if min(turns) > reach or max(turns) < -reach or min(math.hypot(*p) for p in ring) > d+radius:
                continue
            here = site[1], site[0]
            gap = min(overpass.segment_distance(here, p[::-1], q[::-1]) for p, q in zip(b.ring, b.ring[1:]+b.ring[:1]))
            far = min(d, max(math.hypot(u-x, v-y) for u, v in ring)+radius)
            out.append(self.wall(b, max(.5, gap-radius), far, d, base, eye))
        return out


def lens_range(a):
    if a.fov is None and a.focal35 is None:
        raise ValueError("需要 --fov 或 --focal35")
    fov = least = camera.lens(a.width or 1, a.fov, a.focal35)[0]
    if a.focal35 is not None:
        # The 36 mm side is the longer one. Without --height the photo may be upright.
        ratio = a.width/a.height if a.width and a.height else 2/3
        if ratio < 1:
            least = camera.lens(1, None, a.focal35/ratio)[0]
            fov = least if a.height else fov
    low, high = least-min(a.fov_error, least/2 if least < fov else math.inf), fov+a.fov_error
    if not 0 < low <= high < 175:
        raise ValueError("视场角加减误差后须在 0 到 175 度之间")
    return low, fov, high


def tilts(a, f):
    """Upward tilts of the lens that the horizon line allows, in radians."""
    if a.horizon_y is None:
        level = math.radians(max(TILT, a.heading_error))
        return -level, 0., level
    tall = a.height/a.width
    return [math.atan((a.horizon_y/a.height-.5+e)*tall/f) for e in (-EDGE, 0, EDGE)]


def project(offset, rise, tilt, f):
    """Pinhole position right of and above the middle, as shares of the width. None behind the lens.

    The tilt also moves things sideways, because it changes their depth."""
    t = math.radians(offset)
    depth = math.cos(t)*math.cos(tilt)+rise*math.sin(tilt)
    if depth < 1.e-6:
        return None
    return f*math.sin(t)/depth, f*(rise*math.cos(tilt)-math.cos(t)*math.sin(tilt))/depth


def frame_range(a, offsets, rises):
    """Horizontal position as a share of the width, over every heading, tilt and lens that the errors allow."""
    xs, scales = [], []
    for fov in lens_range(a):
        f = geo.focal_px(1, fov)
        scales.append(f)
        for offset in offsets:
            for turn in (-a.heading_error, 0, a.heading_error):
                for tilt in tilts(a, f):
                    for rise in rises:
                        at = project(offset-turn, rise, tilt, f)
                        xs.append(math.copysign(math.inf, geo.delta(offset, turn)) if at is None else .5+at[0])
    return min(xs), max(xs), min(scales), max(scales)


def share(low, high, wall):
    """Part of the target that rises above an obstruction with the given slope."""
    return max(0., min(1., (high-max(low, wall))/(high-low))) if high > low else float(high > wall)


def framed(a, views, doubt):
    """What is clear of obstructions and surely in the frame, whatever the errors do.

    The smallest share between the upper and lower edges, then between all four, and its height in widths."""
    rows = everywhere = 1.
    size = math.inf
    for fov in lens_range(a):
        f = geo.focal_px(1, fov)
        tall = a.height/a.width if a.height and a.width else 9/16
        reach = math.atan((.5-EDGE)*tall/f)
        for low, full, columns in views:
            for tilt in tilts(a, f):
                for error in (-a.heading_error, 0, a.heading_error):
                    clear, sure, spans = [], [], [0.]
                    for offset, wall in columns:
                        # A row of the image is a cone of slopes, lower towards the sides.
                        side = max(0., math.cos(math.radians(offset+error)))
                        foot, top = (side*math.tan(max(-1.55, min(1.55, tilt+v)))+e for v, e in ((-reach, doubt), (reach, -doubt)))
                        lower, upper = max(low, wall, foot), min(full, top)
                        left = (upper-lower)/(full-low) if full > low and upper > lower else 0.
                        ends = [project(offset+error, v, tilt, f) for v in (lower, upper)] if left else [None]
                        inside = all(p and abs(p[0]) <= .5-EDGE for p in ends)
                        clear.append(left)
                        sure.append(left*inside)
                        if inside:
                            spans.append(ends[1][1]-ends[0][1])
                    rows, everywhere = min(rows, sum(clear)/len(clear)), min(everywhere, sum(sure)/len(sure))
                    size = min(size, max(spans))
    return rows, everywhere, size


def judge(a, scene, target):
    site = geo.point(a.lat, a.lon)
    spot = geo.point(target["lat"], target["lon"])
    away = geo.distance(site, spot)
    if away < 1:
        raise ValueError("目标和机位重合")
    if a.position_error >= .5*away:
        raise ValueError(f"机位误差 {a.position_error:g} 米不到目标距离 {away:.0f} 米的一半才有意义")
    reasons, gaps, notes = [], [], []
    trials = RING if a.position_error else RING[:1]
    bearings, offsets, fractions, sizes, elevations = [], [], [], [], []
    best_blocks, ground_blocks, unknown_walls, inside = {}, [], {}, None
    views, seen, hidden = [], set(), []
    half = target["width"]/2
    scene.focus(site, spot, a.position_error+half)
    for part, turn in trials:
        cam = geo.project(site, turn, part*a.position_error) if part else site
        d, az = geo.distance(cam, spot), geo.bearing(cam, spot)
        eye = scene.eye(cam)
        base = target["elevation"] if target["elevation"] is not None else scene.height_at(spot)
        spread = math.degrees(math.atan2(half, d))
        bearings.append(az)
        offsets += [geo.delta(az, a.heading)+v for v in (-spread, 0, spread)]
        low = slope(base, d, eye, a.refraction)
        full = slope(base+target["height"], d, eye, a.refraction)
        tops = [slope(base+max(0, target["height"]+e), d, eye, a.refraction)
                for e in (-target["height_error"], target["height_error"])]
        elevations += [low, *tops]
        views.append((low, tops[0], []))
        sizes += [tops[0]-low, tops[1]-low]
        columns = [k/3.5 for k in range(-3, 4)] if half and spread > .05 else (0,)
        worst, best = [], []
        for c in columns:
            ray = az+c*spread
            hard = soft = -math.inf
            for hill, where in scene.terrain(cam, eye, ray, d, base):
                doubt = scene.doubt(where)+scene.doubt(d)
                hard, soft = max(hard, hill+doubt), max(soft, hill-doubt)
                if hill+doubt > low:
                    ground_blocks.append((share(low, full, hill), where, ray, cam))
            for w in scene.walls(cam, eye, ray, d, base, target):
                b = w["building"]
                seen.add(id(b))
                if w["inside"]:
                    inside = b.name
                    continue
                top = w["top"]
                if top <= low:
                    continue
                if w["slope"] is None:
                    # Only a problem if a residential tower there could reach the line of sight.
                    unknown_walls[b.name] = w
                    hard = math.inf
                    continue
                known = best_blocks.get(b.name)
                left = share(low, full, w["slope"][1])
                if known is None or left < known[0]:
                    best_blocks[b.name] = left, w
                hard, soft = max(hard, top), max(soft, w["slope"][0])
            worst.append(share(low, tops[0], hard) if tops[0] > low else 0.)
            best.append(share(low, tops[1], soft))
            views[-1][2].append((geo.delta(ray, a.heading), hard))
        fractions.append((sum(worst)/len(worst), sum(best)/len(best)))
        if not part and a.position_error:
            for w in scene.between(site, spot, a.position_error, base, eye, target):
                if w["top"] > low:
                    hidden.append((share(low, tops[0], w["top"]) if w["slope"] and tops[0] > low else 0.,
                                   share(low, full, w["slope"][1]) if w["slope"] else 0., w))
    for _, left, w in hidden:
        if id(w["building"]) in seen:
            continue
        (best_blocks if w["slope"] else unknown_walls)[w["building"].name] = (left, w) if w["slope"] else w
    centre = [geo.delta(b, a.heading) for b in bearings]
    slip = math.degrees(math.asin(a.position_error/away))  # The trial places do not quite reach the extremes.
    centre += [centre[0]-slip, centre[0]+slip]
    doubt = 2*scene.doubt(away)  # Of the ground below the camera and below the target.
    rises = min(elevations)-doubt, max(elevations)+doubt
    x0, x1, f0, f1 = frame_range(a, offsets+centre, rises)
    c0, c1, _, _ = frame_range(a, centre, rises)
    outside = x1 <= -EDGE or x0 >= 1+EDGE or min(abs(v) for v in offsets) >= 90+a.heading_error
    within = c0 >= EDGE and c1 <= 1-EDGE
    least, most = min([f[0] for f in fractions]+[v[0] for v in hidden]), max(f[1] for f in fractions)
    # Size on the sensor. Off-axis objects are stretched, so use the smaller, central scale for the lower bound.
    px = a.width or 0
    tall = [max(0., min(sizes))*f0*px, max(sizes)*f1*px]
    f = geo.focal_px(1, lens_range(a)[1])
    middle = project(centre[0], (views[0][0]+views[0][1])/2, tilts(a, f)[1], f)
    middle = None if middle is None else .5+middle[0]
    out = {"name": target["name"], "lat": spot[0], "lon": spot[1], "distance_m": round(away, 1),
           "bearing_deg": round(bearings[0], 3), "right_of_center_deg": round(geo.delta(bearings[0], a.heading), 3),
           "x_fraction": None if middle is None else round(middle, 4),
           "x_fraction_range": [None if math.isinf(v) else round(v, 4) for v in (c0, c1)],
           "in_frame": "no" if outside else "yes" if within else "maybe"}
    if px:
        out["x_px"] = None if middle is None else round(middle*px, 1)
        out["x_px_range"] = [None if math.isinf(v) else round(v*px, 1) for v in (c0, c1)]
        out["height_px"] = [round(v, 1) for v in tall]
        out["visible_height_px"] = [round(tall[0]*least, 1), round(tall[1]*most, 1)]
        out["width_px"] = round(target["width"]/away*geo.focal_px(px, lens_range(a)[1]), 1) if target["width"] else None
    out["visible_share"] = [round(least, 3), round(most, 3)]
    vertical = rows_of(a, rises, offsets+centre)
    if vertical:
        out.update(vertical)
    # Obstructions.
    if ground_blocks:
        left, where, ray, cam = min(ground_blocks)
        out["terrain_block"] = dict(geo.coords(geo.project(cam, ray, where)), distance_m=round(where, 1),
                                    target_share_left=round(left, 3))
    out["building_blocks"] = [{"name": k, **geo.coords(w["building"].at), "distance_m": round(w["distance"], 1),
                               "height_m": round(w["building"].height, 1), "target_share_left": round(left, 3)}
                              for k, (left, w) in sorted(best_blocks.items(), key=lambda kv: kv[1][0])][:8]
    out["unknown_height_buildings"] = [{"name": k, **geo.coords(w["building"].at), "distance_m": round(w["distance"], 1)}
                                       for k, w in sorted(unknown_walls.items(), key=lambda kv: kv[1]["distance"])][:8]
    mine = [b.name for b in scene.own if scene.itself(b, target)]
    if mine:
        notes.append(f"目标在建筑 {'、'.join(mine[:3])} 的轮廓里，当作目标自己，不算遮挡")
    # What is missing before a statement about absence is worth anything.
    if scene.dem is None and not a.flat:
        gaps.append("没有高程数据，不知道地形挡不挡。加 --dem，或确认一路平坦后加 --flat")
    if scene.dem is None and (a.elevation is None) != (target["elevation"] is None):
        gaps.append("没有高程数据时，镜头海拔 --elevation 和目标海拔要么都给，要么都不给。只差离地高度就用 --agl")
    if a.clear:
        notes.append("视线上没有楼和树是使用者确认的（--clear）")
    elif not scene.buildings:
        gaps.append("没有建筑数据，不等于没有建筑。加 --buildings，或在卫星图、街景上确认视线无遮挡后加 --clear")
    elif not covered(scene.buildings, site, spot):
        gaps.append("建筑数据没有盖住整条视线，空的一段可能只是没下载或没画")
    if scene.gaps:
        gaps.append(f"视线附近有 {len(scene.gaps)} 栋建筑的外环断开、接不上，没有算进遮挡，如 {scene.gaps[0].name}")
    if not px:
        gaps.append("没给 --width，算不出目标有几个像素")
    if inside:
        gaps.append(f"机位落在建筑 {inside} 里面。从楼里或楼顶拍的，确认窗口朝向和高度")
    if out["in_frame"] == "maybe":
        gaps.append("误差范围内目标可能落在画面外，先把朝向或视场角定得更准"
                    + ("。给 --height 可分清横拍竖拍" if a.focal35 is not None and not a.height else ""))
    if vertical and vertical["in_rows"] is False and not outside:
        reasons.append("按水平线位置，目标在画面上缘或下缘之外")
        outside = True
    level = max(TILT, a.heading_error)
    enough = max(a.min_share, a.min_px/tall[0] if px and tall[0] else 0)
    clear, sure, span = framed(a, views, doubt)
    if not outside and clear < enough <= least:
        gaps.append(f"没给 --horizon-y，镜头只要上仰或下俯 {level:g}°，目标就可能落在画面上方或下方以外。给 --height 和 --horizon-y"
                    if vertical is None else "目标靠近画面上缘或下缘，露出的部分可能不在画面里")
    elif out["in_frame"] == "yes" and sure < enough <= least:
        gaps.append("目标靠近画面左右边缘，没被挡住的部分可能不在画面里")
    elif not outside and vertical is None:
        notes.append(f"没给 --horizon-y，上下边按镜头俯仰不超过 {level:g}° 检查")
    small = bool(px) and tall[0]*max(least, 1.e-9) < a.min_px
    if not outside and not gaps and not small and px and span*px < a.min_px <= tall[0]*least:
        gaps.append("误差范围内，露出又落在画面里的部分可能太小")
    farthest = away+a.position_error
    thin = bool(px) and (target["width"] or .5)*f0*px/farthest < 2
    if thin and not target["width"]:
        notes.append("没给目标宽度。半米粗的东西在这个距离不到 2 像素，目标若是细杆，用 --target-width 写明")
        thin = False
    hazy = a.visibility_km is not None and farthest > a.visibility_km*1000
    if outside:
        verdict = OUTSIDE
        if not reasons:
            reasons.append("算上误差，目标也落在画面左右边缘以外")
    elif most < .05 or px and tall[1]*most < a.min_px or hazy:
        # Hidden or tiny even under the most favourable errors, whatever else is missing.
        verdict = HIDDEN
    elif gaps:
        verdict = UNKNOWN
    elif least < a.min_share or small or thin:
        verdict = HIDDEN
    else:
        verdict = VISIBLE
        reasons.append("在画面里，没有查到遮挡，大小也够")
    if verdict in (HIDDEN, UNKNOWN):
        if hazy:
            reasons.append(f"目标在 {away/1000:.1f} km 外，超过给定的能见距离")
        if "terrain_block" in out and least < 1:
            reasons.append(f"{out['terrain_block']['distance_m']:.0f} 米处的地形可能挡住")
        if out["building_blocks"]:
            reasons.append(f"{out['building_blocks'][0]['distance_m']:.0f} 米处的建筑 {out['building_blocks'][0]['name']} 可能挡住")
        if out["unknown_height_buildings"]:
            reasons.append("视线穿过高度未知的建筑")
        near = [b for k in ("building_blocks", "unknown_height_buildings") for b in out[k]
                if b["distance_m"] > away-a.skip_target]
        around = [b.name for b in scene.own if not scene.itself(b, target)]
        if around:
            reasons.append(f"目标在更高的建筑 {around[0]} 的轮廓里。目标就是这栋楼时，把高度写成楼高")
        elif near:
            reasons.append(f"目标跟前就有建筑 {near[0]['name']}。它就是目标时，把目标坐标移到它的轮廓里")
        if small:
            reasons.append(f"露出部分可能不到 {a.min_px:g} 像素")
        if thin:
            reasons.append("目标可能不到 2 像素宽")
    if verdict == VISIBLE:
        notes.append("树、围墙、车辆、雾和数据里漏画的楼都不在计算内，下结论前再看一眼卫星图")
    out.update(verdict=verdict, can_exclude=verdict == VISIBLE, reasons=reasons, missing=gaps, notes=notes)
    return out


def rows_of(a, rises, offsets):
    """Rows of the target's foot and top, when the horizontal line is known."""
    if a.horizon_y is None:
        return None
    ys = []
    for fov in lens_range(a):
        f = geo.focal_px(1, fov)
        for tilt in tilts(a, f):
            for rise in rises:
                for offset in offsets:
                    for turn in (-a.heading_error, 0, a.heading_error):
                        at = project(offset-turn, rise, tilt, f)
                        if at is None:
                            return {"y_px": None, "in_rows": None}
                        ys.append(a.height/2-at[1]*a.width)
    top, foot = min(ys), max(ys)
    return {"y_px": [round(top, 1), round(foot, 1)], "in_rows": foot > -EDGE*a.height and top < (1+EDGE)*a.height}


def covered(buildings, a, b):
    """Do the outlines surround the line of sight? Judged by empty stretches along it."""
    d = geo.distance(a, b)
    heading = geo.bearing(a, b)
    reach = max(250., .1*d)
    count = max(2, math.ceil(d/reach)+1)
    for i in range(count):
        p = geo.project(a, heading, d*i/(count-1)) if i else a
        dy = reach/layout.M
        dx = dy/math.cos(math.radians(p[0]))
        if not any(abs(q.at[0]-p[0]) <= dy and abs(q.at[1]-p[1]) <= dx for q in buildings):
            return False
    return True


def targets(a):
    keys = ("lat", "lon", "height", "width", "elevation", "height_error", "name")
    rows = []
    if a.targets:
        with a.targets.open(encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f)
            names = set(reader.fieldnames or [])
            if not {"lat", "lon", "height"} <= names or names-set(keys):
                raise ValueError(f"{a.targets.name} 的表头需要 lat,lon,height，可选 {'、'.join(keys[3:])}")
            rows = [{k: r.get(k) or None for k in keys} for r in reader]
    if a.target:
        rows += [dict(zip(keys, (*t, a.target_width, a.target_elevation, a.target_height_error, None))) for t in a.target]
    if not rows:
        raise ValueError("用 --target 纬度 经度 高度，或 --targets 表格给出目标")
    out = []
    for k, r in enumerate(rows, 1):
        item = {key: None if r[key] is None else float(r[key]) for key in keys[:-1]}
        item["name"] = r["name"] or f"目标{k}"
        item["width"] = item["width"] or 0.
        item["height_error"] = item["height_error"] or 0.
        if not (item["height"] is not None and item["height"] > 0 and item["width"] >= 0 and item["height_error"] >= 0):
            raise ValueError(f"{item['name']} 的高度须为正，宽度和误差不能为负")
        out.append(item)
    return out


def needed(a, goals):
    """Elevation tiles that the sight lines would touch, without fetching anything."""
    site, names = (a.lat, a.lon), set()
    for t in goals:
        d, az = geo.distance(site, (t["lat"], t["lon"])), geo.bearing(site, (t["lat"], t["lon"]))
        for i in range(max(2, math.ceil(d/a.step_m)+1)):
            lat, lon = geo.project(site, az, min(d, i*a.step_m)) if i else site
            if a.dem == "terrarium":
                n = 1 << a.zoom
                y = (1-math.asinh(math.tan(math.radians(lat)))/math.pi)/2*n
                names.add(f"{a.zoom}/{int((lon+180)/360*n) % n}/{int(y)}.png")
            elif a.dem in COP:
                from terrain import cop_tile
                names.add(cop_tile(a.dem, math.floor(90-lat), math.floor(lon+180))[0])
    root = (a.cache or horizon.CACHE) if a.dem == "terrarium" else (a.cache or horizon.CACHE.parent)/str(a.dem)
    return {"dry_run": True, "dem": a.dem, "tiles": sorted(names), "to_download": sum(not (root/n).is_file() for n in names),
            "note": "Terrarium 每块约 0.1 MB，cop90 每块约 2–5 MB，cop30 每块约 20–40 MB。考虑机位误差时可能多出相邻的几块"}


def run(a):
    goals = targets(a)
    numbers = {"--heading-error": a.heading_error, "--fov-error": a.fov_error, "--position-error": a.position_error,
               "--dem-error": a.dem_error, "--building-error": a.building_error, "--skip-near": a.skip_near}
    for name, v in numbers.items():
        if not 0 <= v < math.inf:
            raise ValueError(f"{name} 不能为负")
    if a.horizon_y is not None and (a.height is None or not a.width):
        raise ValueError("--horizon-y 需要同时给 --width 和 --height")
    if any(v is not None and not 0 < v < math.inf for v in (a.width, a.height, a.visibility_km)):
        raise ValueError("--width、--height、--visibility-km 须为正数")
    if not all(math.isfinite(v) for v in (a.heading, a.agl, a.elevation or 0, a.horizon_y or 0)):
        raise ValueError("--heading、--agl、--elevation、--horizon-y 须为有限数")
    if (90-abs(a.lat))*math.radians(1)*geo.R < 100*a.position_error:
        raise ValueError("机位离极点太近，误差圈里各处的真北相差太大，不能这样判断")
    if not (a.step_m > 0 and 0 <= a.refraction < 1 and 0 < a.min_share <= 1 and a.min_px > 0):
        raise ValueError("--step-m、--min-px 须为正，--refraction 在 [0,1)，--min-share 在 (0,1]")
    lens_range(a)
    if a.dry_run:
        return needed(a, goals)
    for path in (a.out, a.geojson, a.kml):
        if path and path.exists():
            raise ValueError(f"输出文件已存在 {path}")
    buildings, torn = read_buildings(a.buildings) if a.buildings else ([], [])
    dem = open_dem(a) if a.dem else None
    try:
        scene = Scene(a, dem, buildings, torn)
        rows = [judge(a, scene, t) for t in goals]
        result = {"camera": dict(geo.coords((a.lat, a.lon)), heading_deg=a.heading % 360, fov_deg=round(lens_range(a)[1], 3),
                                 eye_m=None if dem is None and a.elevation is None else round(scene.eye((a.lat, a.lon)), 1)),
                  "targets": rows, "buildings": len(buildings), "broken_outlines": len(torn),
                  "dem": None if dem is None else getattr(dem, "info", {"source": horizon.CREDIT, "zoom": a.zoom}),
                  "note": "误差按上下限处理，只有在所有组合里都该看见才写“应当可见”。"}
    finally:
        if hasattr(dem, "close"):
            dem.close()
    if a.out:
        layout.save(a.out, lambda f: f.write(json.dumps(result, ensure_ascii=False, indent=1).encode()))
    shapes = features(result)
    if a.geojson:
        data = {"type": "FeatureCollection", "features": shapes}
        layout.save(a.geojson, lambda f: f.write(json.dumps(data, ensure_ascii=False).encode()))
    if a.kml:
        layout.save(a.kml, lambda f: f.write(overpass.as_kml(shapes, "入镜检查", "视线与遮挡").encode()))
    return result


def features(result):
    cam = result["camera"]
    here = [cam["lon"], cam["lat"]]
    out = [overpass.feature("Point", here, {"name": "机位"})]
    for r in result["targets"]:
        out.append(overpass.feature("LineString", [here, [r["lon"], r["lat"]]], {"name": f"{r['name']} {r['verdict']}"}))
        out.append(overpass.feature("Point", [r["lon"], r["lat"]], {"name": r["name"], "verdict": r["verdict"]}))
        blocks = r["building_blocks"]+([dict(r["terrain_block"], name="地形")] if "terrain_block" in r else [])
        out += [overpass.feature("Point", [b["lon"], b["lat"]], {"name": f"遮挡 {b['name']}"}) for b in blocks]
    return out


def parser():
    p = horizon.Parser(description=__doc__+" 坐标 WGS84，先纬度后经度。不需要照片，也不上传任何东西。")
    p.add_argument("lat", type=float, help="机位纬度")
    p.add_argument("lon", type=float, help="机位经度")
    p.add_argument("--heading", type=float, required=True, help="镜头真方位，度")
    p.add_argument("--heading-error", type=float, default=2, help="朝向误差，正负各多少度，默认 2")
    lens = p.add_mutually_exclusive_group(required=True)
    lens.add_argument("--fov", type=float, help="水平视场角，度")
    lens.add_argument("--focal35", type=float, help="35 mm 等效焦距，长边按 36 mm 换算。不给 --height 时横拍竖拍都算进误差")
    p.add_argument("--fov-error", type=float, default=2, help="视场角误差，正负各多少度，默认 2")
    p.add_argument("--position-error", type=float, default=0, help="机位误差半径，米，默认 0")
    p.add_argument("--width", type=int, help="照片宽度，像素。不给就算不出目标有几个像素")
    p.add_argument("--height", type=int, help="照片高度，像素，用来检查上下边缘，也用来分清横拍竖拍")
    p.add_argument("--horizon-y", type=float, help="画面中间水平线的纵坐标。不给就按镜头俯仰不超过 8 度检查上下边缘")
    p.add_argument("--target", type=float, nargs=3, action="append", metavar=("LAT", "LON", "HEIGHT"),
                   help="目标的纬度、经度和高出地面几米，可重复")
    p.add_argument("--targets", type=Path, help="CSV，表头 lat,lon,height，可选 width,elevation,height_error,name")
    p.add_argument("--target-width", type=float, default=0, help="--target 的宽度，米，默认按一根细杆算")
    p.add_argument("--target-elevation", type=float, help="--target 底部的海拔，米，默认查高程")
    p.add_argument("--target-height-error", type=float, default=0, help="--target 高度的误差，米")
    p.add_argument("--buildings", type=Path, nargs="+", help="建筑轮廓，layout.py fetch 的 .npz 或 GeoJSON，可多个")
    p.add_argument("--building-error", type=float, default=3, help="建筑高度误差，米，默认 3")
    p.add_argument("--unknown-height", type=float, default=100, help="没有高度的楼，按可能高到几米来提醒，默认 100，约为高层住宅")
    p.add_argument("--clear", action="store_true", help="已看过卫星图或街景，确认视线上没有楼和树")
    p.add_argument("--flat", action="store_true", help="已确认机位到目标一路平坦，不用高程数据")
    eye = p.add_mutually_exclusive_group()
    eye.add_argument("--agl", type=float, default=1.7, help="镜头离地高度，米，默认 1.7")
    eye.add_argument("--elevation", type=float, help="直接给镜头海拔，米")
    p.add_argument("--dem-error", type=float, default=3, help="高程误差，米，默认 3")
    p.add_argument("--step-m", type=float, default=30, help="沿视线每隔几米查一次高程，默认 30")
    p.add_argument("--skip-near", type=float, default=30, help="机位前几米以内的地形不算遮挡，默认 30")
    p.add_argument("--skip-target", type=float, default=20, help="目标跟前几米以内的地形不算遮挡，默认 20。建筑照算，目标自己所在的那栋除外")
    p.add_argument("--refraction", type=float, default=1/7, help="大气折射系数，默认 1/7")
    p.add_argument("--min-px", type=float, default=6, help="露出不到几像素就算太小，默认 6")
    p.add_argument("--min-share", type=float, default=.3, help="至少露出多大比例才算该看见，默认 0.3")
    p.add_argument("--visibility-km", type=float, help="照片里大约能看清多远，千米。更远的目标算看不清")
    horizon.add_dem_args(p, optional=True)
    p.add_argument("--dry-run", action="store_true", help="只列出要用的高程瓦片，不联网")
    p.add_argument("-o", "--out", type=Path, help="另存 JSON")
    p.add_argument("--geojson", type=Path, help="另存视线和遮挡点")
    p.add_argument("--kml", type=Path, help="同上，供 Google Earth 使用")
    return p


def main():
    p = parser()
    a = p.parse_args()
    try:
        print(json.dumps(run(a), ensure_ascii=False, allow_nan=False, indent=1))
    except (ValueError, OSError, KeyError, TypeError, ArithmeticError) as exc:
        p.error(str(exc))


if __name__ == "__main__":
    sys.exit(main())
