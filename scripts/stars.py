#!/usr/bin/env python3
"""用星点、竖线或地平线离线估计拍摄位置，也能认星、列星和核对候选。"""
import argparse
from datetime import date
import json
from pathlib import Path

import geo
import sun
from starfield import sky
from starfield.fit import Frame, check, solve
from starfield.match import detect, identify


def visible(site, time, mag=2.5, min_alt=0., pressure=1010., temperature=10., planets=False):
    if not -1.5 <= mag <= 4.5 or not 0 <= min_alt <= 90:
        raise ValueError("星等上限须在 −1.5 至 4.5，高度下限须在 0 至 90°")
    epoch = sky.Epoch(time)
    up = epoch.zenith(site)
    sky.refraction(0., pressure, temperature)
    bodies = [epoch.star(s) for s in sky.catalog() if s.mag <= mag]
    if planets:
        bodies.extend(epoch.planet(n) for n in sky.PLANETS)
    rows = [sky.altaz(body, up, pressure, temperature) for body in bodies]
    solar = sun.position(*site, time)["altitude_deg"]
    warnings = ["只按高度和星表筛选，未考虑遮挡、云、月光与光污染。"]
    if solar > -12:
        warnings.append("太阳较高，天空可能太亮，很多星肉眼看不到。")
    return dict(geo.coords(site), time=time.isoformat(), sun_altitude_deg=round(solar, 5),
                stars=[r for r in rows if r["altitude_deg"] >= min_alt], warnings=warnings)


def kml(result, path):
    import layout
    import overpass
    if result["status"] not in ("ok", "ambiguous") or any(s["lon"] is None for s in result["solutions"]):
        raise ValueError("尚未得到有经纬度的可用候选，无法导出 KML")
    items = [overpass.feature("Point", [s["lon"], s["lat"]],
                              {"name": f"星空候选 {i}", "rmse_px": s["rmse_px"], "mirrored": s["mirrored"],
                               "radius90_km": s["uncertainty"]["radius90_km"]})
             for i, s in enumerate(result["solutions"], 1)]
    layout.save(path, lambda f: f.write(overpass.as_kml(items, "星空定位", "离线估计，误差不含镜头系统偏差").encode()))


def parser():
    p = argparse.ArgumentParser(description=__doc__+" 坐标按纬度、经度，真北顺时针，图像左上为原点。")
    p.add_argument("--format", choices=["json"], default="json", help="输出 JSON（默认）")
    sub = p.add_subparsers(dest="cmd", required=True)
    for name, desc in [("solve", "已知星名和像素，反推拍摄位置"),
                       ("check", "固定候选地点，比较预期与实测像素"),
                       ("visible", "列出当时在地平线上方的亮星，便于对照"),
                       ("identify", "用亮点间距在星表中找可能的组合，需 NumPy"),
                       ("detect", "在本机图片中找亮点，需 NumPy 和 Pillow")]:
        q = sub.add_parser(name, help=desc, description=desc+"。所有计算都在本机进行。")
        q.add_argument("--format", choices=["json"], help="输出 JSON（默认）")
        if name == "detect":
            q.add_argument("image", type=Path, help="本地图片，按 EXIF 方向读取")
            q.add_argument("--box", nargs=4, type=int, metavar=("L", "T", "R", "B"), help="只在选区内找亮点")
            q.add_argument("--top", type=int, default=20, help="最多返回多少个亮点，默认 20")
            q.add_argument("--contrast", type=int, default=14, help="亮点与背景的灰度差，默认 14")
            q.add_argument("--radius", type=int, default=4, help="估计背景的半径，默认 4 像素")
            continue
        if name in ("check", "visible"):
            q.add_argument("lat", type=float, help="纬度，北正南负")
            q.add_argument("lon", type=float, help="经度，东正西负")
        if name == "visible":
            q.add_argument("time", help="带时区的时刻，如 2026-01-13T23:00+08:00")
            q.add_argument("--min-alt", type=float, default=0., help="最低视高度，度")
            q.add_argument("--mag", type=float, default=2.5, help="最暗星等，默认 2.5，最多 4.5")
            q.add_argument("--planets", action="store_true", help="另列月亮与行星，不按亮度筛选")
        else:
            timing = q.add_mutually_exclusive_group(required=name == "check")
            timing.add_argument("--time", help="须带时区，如 2026-01-13T23:00+08:00，不给时刻不定经度")
            if name != "check":
                timing.add_argument("--date", help="只知道日期时给 YYYY-MM-DD，近似计算岁差与自行")
            q.add_argument("--width", required=True, type=int, help="图宽，像素")
            q.add_argument("--height", required=True, type=int, help="图高，像素")
            q.add_argument("--cx", type=float, help="主点横坐标，默认图宽一半")
            q.add_argument("--cy", type=float, help="主点纵坐标，默认图高一半")
            lens = q.add_mutually_exclusive_group()
            lens.add_argument("--focal", type=float, help="固定焦距，像素")
            lens.add_argument("--fov", type=float, help="固定水平视场角，度，按居中等宽画幅换算")
            lens.add_argument("--fov-range", type=float, nargs=2, metavar=("MIN", "MAX"),
                              help="未知焦距的搜索范围，默认 1–150°，认星时默认 10–115°")
            q.add_argument("--mirror", choices=("auto", "yes", "no"), default="auto", help="是否左右翻转，默认两种都试")
        if name == "identify":
            q.add_argument("--point", nargs=2, type=float, action="append", metavar=("X", "Y"), required=True,
                           help="无名亮点的像素坐标，可重复，建议至少 5 个")
            q.add_argument("--mag", type=float, default=4.5, help="星等上限，默认 4.5")
            q.add_argument("--tolerance", type=float, default=3., help="每点最多相差多少像素，默认 3")
            q.add_argument("--missing", type=int, default=0, help="最多可有几个假亮点，默认 0")
            q.add_argument("--top", type=int, default=5, help="最多列出几组匹配，默认 5")
            continue
        q.add_argument("--pressure", type=float, default=1010., help="气压 hPa，默认 1010，0 关闭折射")
        q.add_argument("--temperature", type=float, default=10., help="气温 °C，默认 10")
        if name in ("solve", "check"):
            q.add_argument("--star", nargs=3, action="append", required=True, metavar=("NAME", "X", "Y"),
                           help="星名或编号和像素坐标，如 --star 天狼星 200 300 或 --star HIP32349 200 300，可重复")
            q.add_argument("--vertical", nargs=4, type=float, action="append", default=[],
                           metavar=("X1", "Y1", "X2", "Y2"), help="竖线两端，顺序不限，可重复")
            q.add_argument("--horizon", nargs=2, type=float, action="append", default=[], metavar=("X", "Y"),
                           help="真实地平线上的一个点，可重复")
        if name == "solve":
            q.add_argument("--star-sigma", type=float, default=1., help="星点单轴标准差，默认 1 像素")
            q.add_argument("--line-sigma", type=float, default=1., help="竖线端点、地平线点单轴标准差，默认 1 像素")
            q.add_argument("--time-error", type=float, default=0., help="拍摄时刻可能早或晚的秒数，默认 0")
            q.add_argument("--kml", type=Path, help="另存为新的 KML 候选点文件")
    return p


def run(a):
    if a.cmd == "detect":
        return detect(a.image, a.box, a.top, a.contrast, a.radius)
    try:
        time = sun.parse_time(a.time) if a.time is not None else None
    except ValueError as exc:
        raise ValueError("请输入有效拍摄时间并写明 UTC 偏移，如 2026-01-13T23:00+08:00") from exc
    try:
        day = date.fromisoformat(a.date) if getattr(a, "date", None) is not None else None
    except ValueError as exc:
        raise ValueError("日期须为有效的 YYYY-MM-DD，如 2026-01-13") from exc
    if a.cmd == "visible":
        return visible(geo.point(a.lat, a.lon), time, a.mag, a.min_alt, a.pressure, a.temperature, a.planets)
    if a.cmd == "identify" and a.focal is None and a.fov is None and not a.fov_range:
        a.fov_range = 10., 115.
    frame = Frame(a.width, a.height, a.focal, a.fov, a.fov_range, a.cx, a.cy)
    if a.cmd == "identify":
        return identify(frame, a.point, time, day, a.mirror, a.tolerance, a.missing, a.mag, a.top)
    try:
        marks = [(name, float(x), float(y)) for name, x, y in a.star]
    except ValueError as exc:
        raise ValueError("--star 后须给星名和两个像素数值") from exc
    if a.cmd == "check":
        return check(geo.point(a.lat, a.lon), time, frame, marks, a.vertical, a.horizon,
                     a.mirror, a.pressure, a.temperature)
    result = solve(frame, marks, a.vertical, a.horizon, time, day, a.mirror, a.star_sigma, a.line_sigma,
                   a.time_error, a.pressure, a.temperature)
    if a.kml:
        kml(result, a.kml)
    return result


def main():
    p = parser()
    a = p.parse_args()
    try:
        print(json.dumps(run(a), ensure_ascii=False, allow_nan=False))
    except OSError as exc:
        p.error(f"无法读写本地文件，请检查路径和权限。{exc}")
    except (ValueError, ArithmeticError) as exc:
        p.error(str(exc))


if __name__ == "__main__":
    main()
