#!/usr/bin/env python3
"""在球面上量距、画圈、检查视角或用两组方位求交。"""
import argparse
import json
import math as m

R = 6371008.8  # IUGG mean radius, metres


def point(lat, lon):
    if not (-90 < lat < 90 and -180 <= lon <= 180):
        raise ValueError("纬度须在两极之间，经度须在 [-180,180]，请按纬度、经度输入")
    return lat, lon


def angle(value):
    if not m.isfinite(value):
        raise ValueError("角度须为有限数")
    return value % 360


def distance(a, b):
    p, q = m.radians(a[0]), m.radians(b[0])
    d = m.radians(b[1] - a[1])
    h = m.sin((q-p)/2)**2 + m.cos(p)*m.cos(q)*m.sin(d/2)**2
    return 2 * R * m.asin(m.sqrt(min(1, h)))


def bearing(a, b):
    p, q = m.radians(a[0]), m.radians(b[0])
    d = m.radians(b[1] - a[1])
    y = m.sin(d) * m.cos(q)
    x = m.cos(p)*m.sin(q) - m.sin(p)*m.cos(q)*m.cos(d)
    if m.hypot(x, y) < 1.e-12:
        raise ValueError("同点或对跖点之间没有唯一初始方位")
    return m.degrees(m.atan2(y, x)) % 360


def project(a, heading, metres):
    if not (0 <= metres < m.pi*R):
        raise ValueError("距离应非负且小于半个地球周长")
    p, l = map(m.radians, a)
    h = m.radians(angle(heading))
    d = metres / R
    s = m.sin(p)*m.cos(d) + m.cos(p)*m.sin(d)*m.cos(h)
    q = m.asin(max(-1, min(1, s)))
    dl = m.atan2(m.sin(h)*m.sin(d)*m.cos(p), m.cos(d) - m.sin(p)*m.sin(q))
    return m.degrees(q), (m.degrees(l+dl)+180) % 360 - 180


def dot(a, b):
    return sum(x*y for x, y in zip(a, b))


def cross(a, b):
    x, y, z = a
    i, j, k = b
    return y*k-z*j, z*i-x*k, x*j-y*i


def ray(a, heading):
    # Starting point P and unit tangent T span a great circle. P × T is its pole.
    p, l = map(m.radians, a)
    h = m.radians(angle(heading))
    pos = m.cos(p)*m.cos(l), m.cos(p)*m.sin(l), m.sin(p)
    north = -m.sin(p)*m.cos(l), -m.sin(p)*m.sin(l), m.cos(p)
    east = -m.sin(l), m.cos(l), 0
    tan = tuple(m.cos(h)*n + m.sin(h)*e for n, e in zip(north, east))
    return pos, tan, cross(pos, tan)


def coords(a):
    return {"lat": round(a[0], 8), "lon": round(a[1], 8)}


def intersect(a, ha, b, hb, max_km=500, error_deg=0):
    if not (0 < max_km <= m.pi*R/1000 and 0 <= error_deg < 90):
        raise ValueError("请指定有效的距离上限及 [0,90) 度的方位误差")
    if distance(a, b) < 0.001:
        raise ValueError("两条射线起点重合")
    rays = [ray(a, ha), ray(b, hb)]
    axis = cross(rays[0][2], rays[1][2])
    norm = m.sqrt(dot(axis, axis))
    if norm < 1.e-10:
        raise ValueError("两条大圆重合或近乎平行，无法可靠求交")
    axis = tuple(v/norm for v in axis)
    acute = m.degrees(m.asin(min(1, norm)))
    for sign in [1, -1]:
        xyz = tuple(v*sign for v in axis)
        arcs = [m.atan2(dot(xyz, t), dot(xyz, p)) for p, t, _ in rays]
        if any(d < -1.e-12 or d >= m.pi-1.e-12 for d in arcs):
            continue
        lengths = [max(0, d)*R for d in arcs]
        if max(lengths) > max_km*1000:
            continue
        x, y, z = xyz
        p = m.degrees(m.atan2(z, m.hypot(x, y))), m.degrees(m.atan2(y, x))
        result = dict(coords(p), distances_m=[round(v, 2) for v in lengths],
                      acute_crossing_deg=round(acute, 4),
                      bearings_deg=[round(h, 5) % 360 for h in (ha, hb)])
        if acute < 10 or acute <= 2*error_deg:
            result["warning"] = "交角小或误差带重叠。位置可能大幅漂移，可换一组方向。"
        if error_deg:
            # Approximate local half-widths, not a confidence interval.
            result["lateral_half_width_m"] = [
                round(abs(R*m.sin(d)*m.sin(m.radians(error_deg))), 2) for d in arcs]
        return result
    raise ValueError("指定范围内无共同正向交点，请核查前后次序、真北方位或 --max-km")


def circle(a, metres, steps):
    if not (0 < metres < m.pi*R/2 and 12 <= steps <= 4096):
        raise ValueError("半径须在 0 到四分之一地球周长之间，采样数 12–4096")
    # A ring line works for polar circles too. Break at the date line for GIS.
    lines = [[]]
    for i in range(steps+1):
        lat, lon = project(a, 360*(i % steps)/steps, metres)
        if lines[-1]:
            x, y = lines[-1][-1]
            if abs(lon-x) > 180:
                edge = 180 if x > 0 else -180
                diff = lon-x+2*edge
                yy = y if abs(diff) < 1.e-12 else y+(lat-y)*(edge-x)/diff
                lines[-1].append([edge, yy])
                lines.append([[-edge, yy]])
        lines[-1].append([lon, lat])
    geom = ({"type": "LineString", "coordinates": lines[0]} if len(lines) == 1
            else {"type": "MultiLineString", "coordinates": lines})
    return {"type": "Feature", "geometry": geom,
            "properties": {"radius_m": metres, "center": coords(a)}}


def delta(az, heading):
    return (angle(az) - angle(heading) + 180) % 360 - 180


def focal_px(width, fov):
    if not (0 < width < m.inf and 0 < fov < 180):
        raise ValueError("图宽须为正，水平视场角须在 0 和 180 度之间")
    ratio = 2*m.tan(m.radians(fov/2))
    if ratio <= 0 or not m.isfinite(width/ratio):
        raise ValueError("视场角过小，无法换算焦距")
    return width/ratio


def pixel_offset(x, width, focal):
    return m.degrees(m.atan2(x-width/2, focal))


def image_x(offset, width, focal):
    # Rectilinear camera. Directions behind the image plane have no projection.
    if abs(offset) >= 90:
        return None
    return width/2 + focal*m.tan(m.radians(offset))


def view(a, heading, values, fov, width=None):
    if len(values) % 2:
        raise ValueError("每个目标都需要成对的纬度、经度")
    if width is not None and fov is None:
        raise ValueError("--width 需要同时给出 --fov")
    scale = 1 if width is None else width
    if fov is not None:
        focal = focal_px(scale, fov)
    output = []
    for i in range(0, len(values), 2):
        p = point(*values[i:i+2])
        az = bearing(a, p)
        offset = delta(az, heading)
        item = dict(coords(p), distance_m=round(distance(a, p), 2),
                    bearing_deg=round(az, 5) % 360, right_positive_deg=round(offset, 5))
        if fov is not None:
            visible = abs(offset) <= fov/2 + 1.e-10
            item["in_horizontal_fov"] = visible
            x = image_x(offset, scale, focal) if visible else None
            item["x_fraction"] = round(x/scale, 5) if x is not None else None
            if width is not None:
                item["x_px"] = round(x, 3) if x is not None else None
        output.append(item)
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__ + " 单位为米、度，真北顺时针，坐标按纬度、经度。")
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name, label, args in [
        ("distance", "球面距离与双向初始方位", "LAT1 LON1 LAT2 LON2"),
        ("project", "从起点沿方位前推", "LAT LON AZ METRES"),
        ("circle", "输出 GeoJSON 圆周线，坐标自动切换为经纬顺序", "LAT LON RADIUS_M"),
        ("view", "检验目标左右位置与镜头水平视野", "LAT LON AZ"),
        ("intersect", "两条正向射线求交", "LAT1 LON1 AZ1 LAT2 LON2 AZ2"),
        ("align", "两组远近地标向近处延长，估算相机位置",
         "FAR_LAT1 FAR_LON1 NEAR_LAT1 NEAR_LON1 FAR_LAT2 FAR_LON2 NEAR_LAT2 NEAR_LON2"),
    ]:
        p = sub.add_parser(name, help=label, description=label+"。坐标为纬度、经度，方位为真北顺时针度数。")
        for arg in args.split():
            p.add_argument(arg.lower(), metavar=arg, type=float)
        if name in ("intersect", "align"):
            p.add_argument("--max-km", type=float, default=500, help="各起点到交点的距离上限，默认 500 km")
            p.add_argument("--error-deg", type=float, default=0, help="估计单侧方位误差，输出横向偏差量级")
        if name == "circle":
            p.add_argument("--steps", type=int, default=96, help="圆周采样数，默认 96")
        if name == "view":
            p.add_argument("targets", type=float, nargs="+", metavar="LAT_LON", help="每个目标两个数，纬度在前")
            p.add_argument("--fov", type=float, help="水平视场角，假设水平、无滚转、直线投影镜头")
            p.add_argument("--width", type=int, help="配合 --fov 返回目标像素 x。反推机位见 camera.py")
    v = parser.parse_args()
    try:
        if v.cmd in ("circle", "project", "view"):
            a = point(v.lat, v.lon)
            if v.cmd == "circle":
                result = circle(a, v.radius_m, v.steps)
            elif v.cmd == "project":
                result = coords(project(a, v.az, v.metres))
            else:
                result = view(a, v.az, v.targets, v.fov, v.width)
        elif v.cmd == "align":
            a, b = point(v.near_lat1, v.near_lon1), point(v.near_lat2, v.near_lon2)
            ha = (bearing(a, point(v.far_lat1, v.far_lon1))+180) % 360
            hb = (bearing(b, point(v.far_lat2, v.far_lon2))+180) % 360
            result = intersect(a, ha, b, hb, v.max_km, v.error_deg)
        else:
            a, b = point(v.lat1, v.lon1), point(v.lat2, v.lon2)
            if v.cmd == "distance":
                d = distance(a, b)
                result = {"distance_m": round(d, 3)}
                for key, x, y in [("forward_deg", a, b), ("back_deg", b, a)]:
                    try:
                        result[key] = round(bearing(x, y), 6) % 360
                    except ValueError:
                        result[key] = None
            else:
                result = intersect(a, angle(v.az1), b, angle(v.az2), v.max_km, v.error_deg)
    except ValueError as exc:
        parser.error(str(exc))
    print(json.dumps(result, ensure_ascii=False, allow_nan=False))


if __name__ == "__main__":
    main()
