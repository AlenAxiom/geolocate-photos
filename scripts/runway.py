#!/usr/bin/env python3
"""跑道编号、磁航向与真航向近似换算，也可筛本地 OurAirports runways.csv。仅供照片研判。"""
import argparse
import csv
import json
import math
import re


def normal(h):
    if not math.isfinite(h):
        raise ValueError("航向须为有限数")
    return h % 360


def delta(a, b):
    return abs((a-b+180) % 360 - 180)


def parse(ident):
    match = re.fullmatch(r"([0-9]{1,2})\s*([LCR]?)", ident.strip().upper())
    if not match or not 1 <= int(match[1]) <= 36:
        raise ValueError("跑道编号应为 01 至 36，可带 L、C 或 R，如 02R")
    return int(match[1]), match[2]


def number(n, suffix=""):
    return f"{(n-1)%36+1:02d}{suffix}"


def axis(ident, declination=None):
    n, side = parse(ident)
    magnetic = n*10 % 360
    opposite = {"": "", "L": "R", "R": "L", "C": "C"}[side]
    data = {"runway": number(n, side), "reciprocal": number(n+18, opposite),
            "nominal_magnetic_deg": magnetic, "reverse_magnetic_deg": (magnetic+180) % 360,
            "rounding_half_width_deg": 5}
    if declination is not None:
        data["nominal_true_deg"] = (magnetic+declination) % 360
        data["reverse_true_deg"] = (magnetic+180+declination) % 360
    return data


def candidates(h, error):
    # Include both bins at exact boundaries. Airport markings can be exceptions.
    return [n for n in range(1, 37) if delta(n*10, h) <= error+5+1.e-9]


def heading(h, error, declination, true):
    if true and declination is None:
        raise ValueError("真航向换算须提供 --declination 东正西负，不能默认磁差为零")
    h = normal(h)
    mag = normal(h-declination) if true else h
    n = math.floor((mag+5)/10)
    result = axis(number(n), declination)
    choices = candidates(mag, error)
    result.update(input_magnetic_deg=mag, possible_numbers=[number(i) for i in choices],
                  possible_reciprocals=[number(i+18) for i in choices])
    if declination is not None:
        result["input_true_deg"] = (mag+declination) % 360
    return result


def filter_rows(stream, h, error, prefix, magnetic):
    reader = csv.DictReader(stream)
    required = {"airport_ident", "le_ident", "he_ident"}
    if not magnetic:
        required.update({"le_heading_degT", "he_heading_degT"})
    if not required.issubset(reader.fieldnames or ()):
        raise ValueError("缺少 runways.csv 必要列，请核对 OurAirports 数据字典")
    h = normal(h)
    matches, skipped = [], 0
    for row in reader:
        code = row["airport_ident"] or ""
        if not code.upper().startswith(prefix.upper()) or row.get("closed") in ("1", "true", "True"):
            continue
        ends = []
        for side in ("le", "he"):
            ident = row[side+"_ident"] or ""
            try:
                if magnetic:
                    value = parse(ident)[0]*10 % 360
                else:
                    value = float(row[side+"_heading_degT"])
                    if not 0 <= value <= 360:
                        raise ValueError
                    value %= 360
            except (ValueError, TypeError):
                skipped += 1
                continue
            if delta(h, value) <= error+(5 if magnetic else 0)+1.e-9:
                ends.append({"ident": ident, "heading_deg": value,
                             "lat": row.get(side+"_latitude_deg"), "lon": row.get(side+"_longitude_deg")})
        if ends:
            matches.append({"airport": code, "ends": ends, "length_ft": row.get("length_ft")})
    return {"basis": "nominal_magnetic" if magnetic else "true", "skipped_ends": skipped,
            "matching_runways": len(matches), "matches": matches}


def main():
    p = argparse.ArgumentParser(description=__doc__+" 以 0° 表示北，东磁差为正。")
    sub = p.add_subparsers(dest="cmd", required=True)
    for name, title in [("number", "编号转名义磁航向及反向编号"),
                        ("heading", "航向转跑道编号，默认输入磁航向"),
                        ("filter", "在本地跑道表中筛任一端，默认按真航向")]:
        q = sub.add_parser(name, help=title, description=title)
        if name == "filter":
            q.add_argument("file", help="OurAirports 的 runways.csv 文件")
            q.add_argument("--prefix", default="", help="只看机场代码前缀，如 Z 或 ZSSS")
            q.add_argument("--magnetic", action="store_true", help="按跑道编号估算磁航向，并计入 ±5° 舍入")
        else:
            q.add_argument("--declination", type=float, help="当地、当年的磁偏角（度），东正西负")
        if name == "number":
            q.add_argument("ident", help="01 至 36，可接 L、C、R")
        else:
            q.add_argument("azimuth", type=float, help="顺时针度数")
            q.add_argument("--error", type=float, default=0 if name == "heading" else 10, help="估计方向的单侧容差（度）")
        if name == "heading":
            q.add_argument("--true", action="store_true", help="输入真航向，需同时指定 --declination")
    a = p.parse_args()
    try:
        if hasattr(a, "error") and not 0 <= a.error <= 180:
            raise ValueError("容差须在 0–180° 之间")
        if getattr(a, "declination", None) is not None and not -180 <= a.declination <= 180:
            raise ValueError("磁偏角须在 -180 到 180 度之间")
        if a.cmd == "number":
            data = axis(a.ident, a.declination)
        elif a.cmd == "heading":
            data = heading(a.azimuth, a.error, a.declination, a.true)
        else:
            with open(a.file, encoding="utf-8-sig", newline="") as stream:
                data = filter_rows(stream, a.azimuth, a.error, a.prefix, a.magnetic)
    except (ValueError, OSError, csv.Error) as exc:
        p.error(str(exc))
    print(json.dumps(data, ensure_ascii=False, allow_nan=False))


if __name__ == "__main__":
    main()
