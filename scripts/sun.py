#!/usr/bin/env python3
"""太阳方位、高度、日落与暮光，按影长比或方向反查时刻或纬度。"""
import argparse
from datetime import date, datetime, timedelta, timezone
import json
import math as m
import re


def position(lat, lon, time):
    """Geometric Sun centre. NOAA/Meeus equations, UTC and east-positive longitude."""
    if not (-90 < lat < 90 and -180 <= lon <= 180):
        raise ValueError("纬度须在两极之间，经度须在 [-180,180]")
    if time.utcoffset() is None:
        raise ValueError("缺少时区")
    u = time.astimezone(timezone.utc)
    minutes = 60*u.hour + u.minute + (u.second + u.microsecond/1e6)/60
    # 2000-01-01 at 12 UTC is the J2000 epoch to sufficient precision here.
    t = ((u.date()-date(2000, 1, 1)).days + minutes/1440 - 0.5) / 36525
    r = m.radians
    l0 = (280.46646 + t*(36000.76983 + t*0.0003032)) % 360
    ma = r(357.52911 + t*(35999.05029 - 0.0001537*t))
    e = 0.016708634 - t*(0.000042037 + 0.0000001267*t)
    c = (m.sin(ma)*(1.914602 - t*(0.004817 + 0.000014*t))
         + m.sin(2*ma)*(0.019993 - 0.000101*t) + m.sin(3*ma)*0.000289)
    omega = r(125.04-1934.136*t)
    lam = r(l0+c-0.00569-0.00478*m.sin(omega))
    seconds = 21.448 - t*(46.815 + t*(0.00059 - 0.001813*t))
    obliq = r(23 + (26 + seconds/60)/60 + 0.00256*m.cos(omega))
    dec = m.asin(m.sin(obliq)*m.sin(lam))
    y = m.tan(obliq/2)**2
    l2 = r(2*l0)
    eq = 4*m.degrees(y*m.sin(l2) - 2*e*m.sin(ma) + 4*e*y*m.sin(ma)*m.cos(l2)
                     - .5*y*y*m.sin(2*l2) - 1.25*e*e*m.sin(2*ma))
    hour = r((minutes + eq + 4*lon) % 1440 / 4 - 180)
    p = r(lat)
    east = -m.cos(dec)*m.sin(hour)
    north = m.cos(p)*m.sin(dec) - m.sin(p)*m.cos(dec)*m.cos(hour)
    up = m.sin(p)*m.sin(dec) + m.cos(p)*m.cos(dec)*m.cos(hour)
    horizontal = m.hypot(east, north)
    alt = m.degrees(m.atan2(up, horizontal))
    az = m.degrees(m.atan2(east, north)) % 360 if horizontal > 1.e-10 else None
    return {"altitude_deg": alt, "azimuth_deg": az,
            "shadow_azimuth_deg": (az+180) % 360 if up > 0 and az is not None else None,
            "shadow_length_per_height": horizontal/up if up > 0 else None,
            "declination_deg": m.degrees(dec), "equation_of_time_min": eq}


def rounded(pos):
    result = {k: round(v, 5) if v is not None else None for k, v in pos.items()}
    for key in ("azimuth_deg", "shadow_azimuth_deg"):
        if result[key] is not None:
            result[key] %= 360
    return result


def parse_time(s):
    if not re.fullmatch(r"\d{4}-\d\d-\d\d[T ]\d\d:\d\d(?::\d\d(?:\.\d{1,6})?)?(Z|[+-]\d\d:[0-5]\d)", s):
        raise ValueError("请输入含 UTC 偏移的 ISO 时间，如 2026-06-21T11:55+08:00 或 2026-06-21T03:55Z")
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def events(lat, lon, midnight):
    # Detect crossings over the given local date. Refine each to a second.
    result = {"civil_dawn": [], "sunrise": [], "sunset": [], "civil_dusk": []}
    def sample(seconds):
        return position(lat, lon, midnight+timedelta(seconds=seconds))
    previous = sample(0)
    for i in range(1, 1441):
        current = sample(i*60)
        a, b = previous["altitude_deg"], current["altitude_deg"]
        for level, rise, fall in [(-6, "civil_dawn", "civil_dusk"), (-.833, "sunrise", "sunset")]:
            if (a >= level) == (b >= level):
                continue
            start, end = i*60-60, i*60
            while end-start > 1:
                mid = (start+end)//2
                if (sample(mid)["altitude_deg"] >= level) == (a >= level):
                    start = mid
                else:
                    end = mid
            when = midnight+timedelta(seconds=end)
            result[rise if b > a else fall].append({
                "time": when.isoformat(), "azimuth_deg": rounded(sample(end))["azimuth_deg"]})
        previous = current
    return result


def search(args, start):
    """Find contiguous sampled ranges. For shadow constraints, require a Sun above the horizon."""
    if not 0 < args.tol_alt <= 180 or not 0 < args.tol_az <= 180:
        raise ValueError("容差须大于 0 且不超过 180 度")
    target = args.altitude
    if args.ratio is not None:
        if not m.isfinite(args.ratio) or args.ratio < 0:
            raise ValueError("影长/物高须是非负有限数")
        target = m.degrees(m.atan2(1, args.ratio))
    if target is not None and not -90 <= target <= 90:
        raise ValueError("高度角应在 [-90,90] 内")
    az = args.azimuth
    if args.shadow_azimuth is not None:
        az = (args.shadow_azimuth+180) % 360
    if az is not None and not m.isfinite(az):
        raise ValueError("方位角须是有限数")
    if target is None and az is None:
        raise ValueError("至少指定 --ratio、--altitude、--azimuth 或 --shadow-azimuth 之一")
    shadow = args.ratio is not None or args.shadow_azimuth is not None
    if args.cmd == "times":
        if not 1 <= args.step_min <= 60:
            raise ValueError("时间采样间隔须在 1–60 分钟")
        step = f"{args.step_min} min"
        samples = ((args.lat, start+timedelta(minutes=i)) for i in range(0, 1440, args.step_min))
    else:
        if not (-90 < args.south <= args.north < 90 and .001 <= args.step_deg <= 10):
            raise ValueError("纬度下界 ≤ 上界，排除两极，步长 0.001–10 度")
        count = m.floor((args.north-args.south)/args.step_deg+1.e-9)+1
        step = f"{args.step_deg} deg"
        samples = ((args.south+i*args.step_deg, start) for i in range(count))
    ranges, current = [], None
    for lat, time in samples:
        pos = position(lat, args.lon, time)
        da = abs(pos["altitude_deg"]-target)/args.tol_alt if target is not None else 0
        dz = 0
        if az is not None:
            z = pos["azimuth_deg"]
            dz = abs((z-az+180) % 360 - 180)/args.tol_az if z is not None else m.inf
        if da > 1 or dz > 1 or (shadow and pos["altitude_deg"] <= 0):
            current = None
            continue
        key = time.isoformat() if args.cmd == "times" else round(lat, 7)
        if current is None:
            current = {"first": key}
            best = m.inf
            ranges.append(current)
        current["last"] = key
        score = m.hypot(da, dz)
        if score < best:
            current.update(best_sample=key, prediction=rounded(pos))
            best = score
    return {"sample_step": step, "target_altitude_deg": target,
            "target_sun_azimuth_deg": az % 360 if az is not None else None, "ranges": ranges}


def main():
    p = argparse.ArgumentParser(description=__doc__ + " 真北顺时针，东经为正，不自动推测时区。")
    sub = p.add_subparsers(dest="cmd", required=True)
    for name, label in [("at", "某一时刻的几何太阳位置与影子"),
                        ("events", "按当地日历日计算日出日落和民用晨昏蒙影"),
                        ("times", "指定地点与日期，搜索当地时间窗口"),
                        ("latitudes", "指定经度与带时区时刻，搜索纬度范围")]:
        q = sub.add_parser(name, help=label, description=label+"。时间须含 UTC 偏移，方位均按真北顺时针计。")
        if name != "latitudes":
            q.add_argument("lat", type=float, help="纬度，北正南负")
        q.add_argument("lon", type=float, help="经度，东正西负")
        if name in ("events", "times"):
            q.add_argument("date", help="当地日期 YYYY-MM-DD")
            q.add_argument("--utc-offset", required=True, help="当天固定 UTC 偏移，例 +08:00 或 --utc-offset=-07:00")
        else:
            q.add_argument("time", help="例 2026-06-21T11:55+08:00")
        if name in ("times", "latitudes"):
            heights = q.add_mutually_exclusive_group()
            heights.add_argument("--ratio", type=float, help="水平地面影长除以竖直物高")
            heights.add_argument("--altitude", type=float, help="太阳几何高度角，暮光可为负")
            dirs = q.add_mutually_exclusive_group()
            dirs.add_argument("--azimuth", type=float, help="太阳方位角")
            dirs.add_argument("--shadow-azimuth", type=float, help="从杆底向影尖的方位角")
            q.add_argument("--tol-alt", type=float, default=1, help="高度角容差，默认 1°，同样用于影长比换算后")
            q.add_argument("--tol-az", type=float, default=5, help="方位角容差，默认 5°")
        if name == "times":
            q.add_argument("--step-min", type=int, default=1, help="采样分钟数，默认 1")
        if name == "latitudes":
            q.add_argument("--south", type=float, default=-89.9)
            q.add_argument("--north", type=float, default=89.9)
            q.add_argument("--step-deg", type=float, default=.1, help="纬度网格步长，默认 0.1°")
    a = p.parse_args()
    try:
        instant = parse_time(a.time if hasattr(a, "time") else a.date+"T00:00"+a.utc_offset)
        if a.cmd == "at":
            result = {"time": instant.isoformat(), **rounded(position(a.lat, a.lon, instant))}
        elif a.cmd == "events":
            result = events(a.lat, a.lon, instant)
        else:
            result = search(a, instant)
    except (ValueError, OverflowError) as exc:
        p.error(str(exc))
    print(json.dumps(result, ensure_ascii=False, allow_nan=False))


if __name__ == "__main__":
    main()
