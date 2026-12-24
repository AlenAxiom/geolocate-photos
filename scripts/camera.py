#!/usr/bin/env python3
"""由照片横坐标换算真方位、标定视角、由墙线求视场角、后方交会或估计相对高度。"""
import argparse
import json
import math as m
from itertools import combinations

import geo


def lens(width, fov=None, focal35=None):
    if focal35 is not None:
        if not 0 < focal35 < m.inf:
            raise ValueError("35 mm 等效焦距须为正的有限数")
        fov = 2*m.degrees(m.atan2(18, focal35))
    return fov, geo.focal_px(width, fov)


def pixel(width, heading, fov, focal, xs, azimuths):
    rows = []
    for value in xs if xs is not None else azimuths:
        if xs is not None:
            # Vanishing points and cropped-out objects may lie beyond the frame.
            if not m.isfinite(value):
                raise ValueError("像素 x 须为有限数")
            az = geo.angle(heading + geo.pixel_offset(value, width, focal))
        else:
            az = geo.angle(value)
        offset = geo.delta(az, heading)
        x = geo.image_x(offset, width, focal)
        rows.append({"azimuth_deg": round(az, 7) % 360, "x_px": None if x is None else round(x, 4),
                     "in_horizontal_fov": abs(offset) <= fov/2 + 1.e-10})
    return {"fov_deg": round(fov, 7), "focal_px": round(focal, 4), "projections": rows}


def height(width, focal, x, y, horizon_y, distance):
    if not (0 <= x <= width and 0 < distance < m.inf and m.isfinite(y) and m.isfinite(horizon_y)):
        raise ValueError("请输入图内 x、有限的行坐标和正的水平距离")
    # Horizontal ground range is longer than depth for an off-axis point.
    depth = distance*focal/m.hypot(focal, x-width/2)
    return {"depth_m": round(depth, 3), "camera_above_target_m": round(depth*(y-horizon_y)/focal, 3)}


def rms(values):
    return m.sqrt(sum(v*v for v in values) / len(values))


def residuals(station, landmarks, width, focal):
    az = [geo.bearing(station, p) for p, _ in landmarks]
    centers = [a - geo.pixel_offset(x, width, focal) for a, (_, x) in zip(az, landmarks)]
    # The same angular error costs more pixels at long focal lengths and near
    # the image edges. Work in first-order pixel errors while refining.
    scales = [focal+(x-width/2)**2/focal for _, x in landmarks]
    weights = [s*s for s in scales]
    offsets = [geo.delta(c, centers[0]) for c in centers]
    heading = (centers[0] + geo.dot(offsets, weights)/sum(weights)) % 360
    errors = [geo.delta(c, heading) for c in centers]
    return [m.radians(e)*s for e, s in zip(errors, scales)], heading, az, errors


def planar(origin, p):
    d = geo.distance(origin, p)
    a = m.radians(geo.bearing(origin, p)) if d else 0
    return d*m.sin(a), d*m.cos(a)


def circle_center(a, b, focal, width):
    # Chord AB subtends the observed signed angle at the unknown station.
    (ax, ay), x = a
    (bx, by), y = b
    theta = m.atan2(y-width/2, focal) - m.atan2(x-width/2, focal)
    cot = 1/m.tan(theta)
    return (ax+bx+(by-ay)*cot)/2, (ay+by-(bx-ax)*cot)/2


def station_seeds(points, width, focal):
    # Two such circles share A. Reflect A about the line of centres to get
    # the other intersection. Use several triples for noisy or crowded marks.
    points = sorted(points, key=lambda t: t[1])
    if len(points) > 8:
        points = [points[round(i*(len(points)-1)/7)] for i in range(8)]
    for a, b, c in combinations(points, 3):
        if min(b[1]-a[1], c[1]-b[1]) < 1.e-6:
            continue
        x, y = circle_center(a, b, focal, width)
        u, v = circle_center(a, c, focal, width)
        dx, dy = u-x, v-y
        if m.hypot(dx, dy) < 1.e-8:
            continue
        (ax, ay), _ = a
        t = ((ax-x)*dx+(ay-y)*dy)/(dx*dx+dy*dy)
        yield 2*(x+t*dx)-ax, 2*(y+t*dy)-ay


def solve(matrix, rhs):
    """Partial pivoting for the small normal equations."""
    rows = [row[:] + [v] for row, v in zip(matrix, rhs)]
    for i in range(len(rows)):
        k = max(range(i, len(rows)), key=lambda j: abs(rows[j][i]))
        rows[i], rows[k] = rows[k], rows[i]
        if abs(rows[i][i]) < 1.e-13:
            raise ValueError("地标几何退化，无法唯一确定机位或视角")
        rows[i] = [v/rows[i][i] for v in rows[i]]
        for j, row in enumerate(rows):
            if j != i:
                rows[j] = [a-row[i]*b for a, b in zip(row, rows[i])]
    return [row[-1] for row in rows]


def position_sensitivity(site, landmarks, bearings, focal, heading, unknown_fov):
    """Local position RMS if each x has independent, unit-variance pixel noise."""
    rows = []
    for (p, _), az in zip(landmarks, bearings):
        # Derivatives of projected x w.r.t. east, north, yaw and log(f).
        # The local north frame's rotation is common to all rays and absorbed
        # by yaw. Use the analytic Jacobian to catch the resection danger circle.
        b = m.radians(az)
        g = 1/(geo.R*m.tan(geo.distance(site, p)/geo.R))
        u = focal*m.tan(m.radians(geo.delta(az, heading)))
        scale = focal+u*u/focal
        row = [-m.cos(b)*g*scale, m.sin(b)*g*scale, -scale]
        if unknown_fov:
            row.append(u)
        rows.append(row)
    cols = list(zip(*rows))
    norms = [m.sqrt(geo.dot(col, col)) for col in cols]
    if not min(norms):
        raise ValueError("地标几何退化")
    normal = [[geo.dot(x, y)/(a*b) for y, b in zip(cols, norms)] for x, a in zip(cols, norms)]
    # First two diagonal entries of the inverse normal matrix, in metres².
    variance = sum(solve(normal, [int(i == j) for j in range(len(cols))])[i]/norms[i]**2
                   for i in (0, 1))
    return m.sqrt(variance)


def refine(model, initial, bounds):
    """Damped least squares on linearized pixel errors. Heading is eliminated analytically."""
    params = list(initial)
    damping = 1.e-4
    for _ in range(60):
        errors = model(params)[0]
        cols = []
        for i, value in enumerate(params):
            trial = params.copy()
            step = 1.e-6 * max(1, abs(value))
            if i == len(params)-1 and bounds and value+step > bounds[1]:
                step = -step
            trial[i] += step
            cols.append([(a-b)/step for a, b in zip(model(trial)[0], errors)])
        normal = [[geo.dot(a, b) for b in cols] for a in cols]
        # A geometrically unidentifiable solution can have a perfect RMS.
        scales = [m.sqrt(row[i]) for i, row in enumerate(normal)]
        if min(scales) < 1.e-7:
            raise ValueError("地标几何退化，请换取分散的地标")
        normal = [[v/(s*t) for v, t in zip(row, scales)] for row, s in zip(normal, scales)]
        rhs = [-geo.dot(col, errors)/s for col, s in zip(cols, scales)]
        solve(normal, rhs)  # Check rank before adding damping.
        for i, row in enumerate(normal):
            row[i] += damping
        update = [d/s for d, s in zip(solve(normal, rhs), scales)]
        trial = [a+b for a, b in zip(params, update)]
        if bounds:
            trial[-1] = max(bounds[0], min(bounds[1], trial[-1]))
        if max(abs(a-b) for a, b in zip(trial, params)) < 1.e-10:
            break
        if rms(model(trial)[0]) < rms(errors):
            params, damping = trial, max(1.e-10, damping/4)
        else:
            damping *= 10
    return model(params)


def fit(width, marks, station=None, fov=None, fov_range=(1, 179)):
    locate = station is None
    unknown_fov = fov is None
    required = (3 if locate else 1) + int(unknown_fov)
    if width <= 0 or len(marks) < max(2, required):
        raise ValueError("标定至少需 2 处地标。后方交会需已知视场角和至少 3 处地标，"
                         "未知视场角时至少需 4 处。图宽须为正")
    landmarks = [(geo.point(lat, lon), x) for lat, lon, x in marks]
    if (not all(0 <= x <= width for _, x in landmarks)
            or len({p for p, _ in landmarks}) != len(landmarks)
            or len({x for _, x in landmarks}) < (3 if locate else 2)):
        raise ValueError("请使用不同地标及图内分散的像素 x。留意镜像和坐标顺序")
    origin = landmarks[0][0]
    points = [(planar(origin, p), x) for p, x in landmarks]
    scale = max(m.hypot(*p) for p, _ in points)
    if scale < .01:
        raise ValueError("地标间距过小")
    if unknown_fov:
        lo, hi = fov_range
        if not (0 < lo < hi < 180):
            raise ValueError("视场角搜索区间须在 0 和 180 度之间并递增")
        bounds = m.radians(lo), m.radians(hi)
        guesses = [lo+(hi-lo)*i/18 for i in range(19)]
    else:
        bounds, guesses = None, [fov]

    def model(params):
        site = station
        if locate:
            x, y = params[:2]
            site = geo.project(origin, m.degrees(m.atan2(x, y)), m.hypot(x, y)*scale)
        angle = m.degrees(params[-1]) if unknown_fov else fov
        focal = geo.focal_px(width, angle)
        return (*residuals(site, landmarks, width, focal), site, angle, focal)

    candidates = []
    for guess in guesses:
        focal = geo.focal_px(width, guess)
        seeds = station_seeds(points, width, focal) if locate else [()]
        scored = []
        for seed in seeds:
            params = [v/scale for v in seed]
            if unknown_fov:
                params.append(m.radians(guess))
            try:
                scored.append((rms(model(params)[0]), params))
            except ValueError:
                continue  # coincident station or pathological circle
        for _, params in sorted(scored)[:3]:
            try:
                result = refine(model, params, bounds) if params else model(params)
            except ValueError:
                continue
            _, heading, bearings, _, _, _, focal = result
            if any(abs(geo.delta(a, heading)) >= 90 for a in bearings):
                continue
            residual_px = [geo.image_x(geo.delta(a, heading), width, focal)-x
                           for a, (_, x) in zip(bearings, landmarks)]
            candidates.append((rms(residual_px), result, residual_px))
    if not candidates:
        raise ValueError("无可靠的正向解，请核对左右顺序、视场角、地标是否重合或近共圆")
    solutions = []
    for score, result, residual_px in sorted(candidates, key=lambda c: c[0]):
        _, heading, bearings, errors, site, angle, focal = result
        if solutions and score > solutions[0]["rmse_px"] + .25:
            break
        if any(geo.distance(site, (s["lat"], s["lon"])) < .05
               and abs(s["fov_deg"]-angle) < 1.e-4 for s in solutions):
            continue
        sensitivity = {}
        if locate:
            try:
                shift = position_sensitivity(site, landmarks, bearings, focal, heading, unknown_fov)
            except ValueError:
                continue
            sensitivity["position_m_per_px"] = round(shift, 3)
        rows = [dict(geo.coords(p), x_px=x, predicted_x_px=round(x+d, 4),
                     residual_px=round(d, 4), residual_deg=round(e, 7))
                for (p, x), d, e in zip(landmarks, residual_px, errors)]
        solutions.append(dict(geo.coords(site), heading_deg=round(heading, 7) % 360,
                              fov_deg=round(angle, 7), focal_px=round(focal, 4),
                              rmse_deg=round(rms(errors), 7), rmse_px=round(score, 4),
                              landmarks=rows, **sensitivity))
        if len(solutions) >= 5:
            break
    if not solutions:
        raise ValueError("后方交会几何退化，机位与地标可能近共圆，请换一组不同距离和方向的地标")
    best = solutions[0]
    warnings = []
    if len(solutions) > 1:
        warnings.append("有多个近似解，可用更多地标或镜头信息区分")
    if len(landmarks) == required:
        warnings.append("只给了最低数量的观测，零残差也不能独立验证解")
    if unknown_fov and min(abs(best["fov_deg"]-edge) for edge in fov_range) < .0001:
        warnings.append("拟合落在视场角搜索边界，检查搜索范围、左右顺序和镜头模型")
    if best["rmse_px"] > width*.02:
        warnings.append("像素误差较大，核查镜像、裁切、坐标和选点")
    if locate and best["position_m_per_px"] > .05*scale:
        warnings.append("机位对选点误差很敏感，可增加不同距离和方向的地标")
    return dict(best, alternatives=solutions[1:], warnings=warnings)


def meet(lines):
    """Point closest to every line, weighting each by how well its direction is known from there."""
    weights, point = [1.]*len(lines), None
    for _ in range(12):
        sxx = sxy = syy = bx = by = 0
        for (x1, y1, x2, y2), w in zip(lines, weights):
            size = m.hypot(x2-x1, y2-y1)
            nx, ny = (y1-y2)/size, (x2-x1)/size
            c = nx*x1+ny*y1
            sxx, sxy, syy = sxx+w*nx*nx, sxy+w*nx*ny, syy+w*ny*ny
            bx, by = bx+w*nx*c, by+w*ny*c
        det = sxx*syy-sxy*sxy
        if det <= 1.e-9*(sxx+syy)**2:
            raise ValueError("同一组的线在画面里几乎平行，求不出消失点，换收拢更明显的线")
        point = (syy*bx-sxy*by)/det, (sxx*by-sxy*bx)/det
        weights = [(m.hypot(x2-x1, y2-y1)/max(m.hypot(point[0]-(x1+x2)/2, point[1]-(y1+y2)/2), 1))**2
                   for x1, y1, x2, y2 in lines]
        top = max(weights)
        weights = [w/top for w in weights]
    return point


def vanish(width, height, groups):
    """Two horizontal, mutually perpendicular directions fix the focal length of an uncropped picture."""
    if not (width > 0 and height > 0):
        raise ValueError("图宽和图高须为正")
    for lines in groups:
        if len(lines) < 2:
            raise ValueError("--a 和 --b 各要至少两条线，如同一面墙的檐口和腰线")
        if any(not all(map(m.isfinite, v)) or m.hypot(v[2]-v[0], v[3]-v[1]) < 2 for v in lines):
            raise ValueError("每条线给两个分开的端点 X1 Y1 X2 Y2")
    cx, cy = width/2, height/2

    def solve(groups):
        (ax, ay), (bx, by) = map(meet, groups)
        square = -((ax-cx)*(bx-cx)+(ay-cy)*(by-cy))
        if square <= 0:
            raise ValueError("两组线不像互相垂直的水平墙线，或图片裁切得很偏，无法求视场角")
        return m.sqrt(square), (ax, ay), (bx, by)

    def view(focal):
        return 2*m.degrees(m.atan2(width/2, focal))
    focal, a, b = solve(groups)
    change = []
    for g, lines in enumerate(groups):
        for k, line in enumerate(lines):
            for end in (1, 3):
                moved = [list(map(list, v)) for v in groups]
                moved[g][k][end] += 1
                try:
                    change.append(view(solve(moved)[0])-view(focal))
                except ValueError:
                    change.append(180.)
    spread = m.sqrt(sum(d*d for d in change))
    slope = (b[1]-a[1])/(b[0]-a[0]) if b[0] != a[0] else m.inf
    out = {"fov_deg": round(view(focal), 2), "focal_px": round(focal, 1), "fov_error_deg_per_px": round(spread, 2),
           "vanishing_points": [[round(v, 1) for v in p] for p in (a, b)],
           "horizon_y_at_center": round(a[1]+slope*(cx-a[0]), 1), "horizon_tilt_deg": round(m.degrees(m.atan(slope)), 2),
           "offset_deg": [round(geo.pixel_offset(p[0], width, focal), 2) for p in (a, b)], "warnings": []}
    if spread > 8:
        out["warnings"].append("差 1 像素视场角就变很多，加几条更长、收拢更明显的线")
    if abs(m.degrees(m.atan(slope))) > 5:
        out["warnings"].append("水平线倾斜超过 5 度，检查是否选错线，或照片本身歪了")
    return out


def main():
    parser = argparse.ArgumentParser(description=__doc__+" 使用居中、近水平的直线投影。坐标按纬度、经度。")
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name, desc in [
        ("pixel", "像素 x 与真北顺时针方位互换"),
        ("calibrate", "已知机位和至少两个地标，反推镜头朝向和水平视场角"),
        ("resect", "由至少三个地标反推机位和朝向，视场角未知时至少四个"),
        ("vanish", "由两组互相垂直的水平墙线，求未裁切照片的视场角和水平线"),
        ("height", "由水平线、目标行坐标和水平距离估计相机高出目标多少米"),
    ]:
        p = sub.add_parser(name, help=desc, description=desc+"。方位、视场角单位为度。")
        p.add_argument("--width", required=True, type=int, help="原图宽度，像素")
        if name == "vanish":
            p.add_argument("--height", required=True, type=int, help="原图高度，像素")
            for side in "ab":
                p.add_argument(f"--{side}", nargs=4, type=float, action="append", required=True,
                               metavar=("X1", "Y1", "X2", "Y2"), help="这一方向上一条线的两个端点，至少给两条，可重复")
            continue
        group = p.add_mutually_exclusive_group(required=name in ("pixel", "height"))
        group.add_argument("--fov", type=float, help="已知水平视场角，度")
        group.add_argument("--focal35", type=float, help="35 mm 等效焦距，按横幅宽 36 mm 换算")
        if name == "pixel":
            p.add_argument("--heading", type=float, required=True, help="镜头中心真方位")
            data = p.add_mutually_exclusive_group(required=True)
            data.add_argument("--x", type=float, nargs="+", help="从左边缘起的像素 x，可在画面外，如消失点")
            data.add_argument("--azimuth", type=float, nargs="+", help="目标真方位")
        elif name == "height":
            p.add_argument("--x", type=float, help="目标横坐标，默认画面中心")
            p.add_argument("--y", type=float, required=True, help="目标纵坐标，向下为正")
            p.add_argument("--horizon-y", type=float, required=True, help="同一列的水平线纵坐标，不是山脊")
            p.add_argument("--distance", type=float, required=True, help="至目标的水平地表距离，米")
        else:
            if name == "calibrate":
                p.add_argument("lat", type=float, help="相机纬度")
                p.add_argument("lon", type=float, help="相机经度")
            p.add_argument("--landmark", nargs=3, type=float, action="append", required=True,
                           metavar=("LAT", "LON", "X"), help="每个地标的纬度、经度、像素 x，可重复")
            group.add_argument("--fov-range", nargs=2, type=float, metavar=("MIN", "MAX"),
                               help="未知视场角的搜索范围，默认 1 到 179 度")
    a = parser.parse_args()
    try:
        fov = None
        if a.cmd == "vanish":
            print(json.dumps(vanish(a.width, a.height, (a.a, a.b)), ensure_ascii=False, allow_nan=False))
            return
        if a.fov is not None or a.focal35 is not None:
            fov, focal = lens(a.width, a.fov, a.focal35)
        if a.cmd == "pixel":
            result = pixel(a.width, a.heading, fov, focal, a.x, a.azimuth)
        elif a.cmd == "height":
            x = a.width/2 if a.x is None else a.x
            result = height(a.width, focal, x, a.y, a.horizon_y, a.distance)
        else:
            site = geo.point(a.lat, a.lon) if a.cmd == "calibrate" else None
            result = fit(a.width, a.landmark, site, fov, a.fov_range or (1, 179))
        print(json.dumps(result, ensure_ascii=False, allow_nan=False))
    except (ValueError, ArithmeticError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
