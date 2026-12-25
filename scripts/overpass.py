#!/usr/bin/env python3
"""执行 Overpass QL 或离线转换 Overpass JSON，导出 GeoJSON / KML。"""
import argparse
import html
import http.client
import json
import math
from pathlib import Path
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1] / "references" / "queries"
TEMPLATES = {f.stem: f for f in sorted(ROOT.glob("*.overpassql"))}
DEFAULT_URL = "https://overpass-api.de/api/interpreter"
ASIA_URL = "https://ovp.dresel.systems/api-as/interpreter"
COPYRIGHT = "© OpenStreetMap contributors, ODbL https://www.openstreetmap.org/copyright"
KML = "http://www.opengis.net/kml/2.2"


def expanded(query, bbox):
    if bbox is not None:
        s, w, n, e = bbox
        if not (-90 <= s < n <= 90 and -180 <= w < e <= 180):
            raise ValueError("范围顺序为南 西 北 东，跨 180° 时分两次查")
        if "{{bbox}}" not in query:
            raise ValueError("查询未包含 {{bbox}}，不会自动附加范围")
        query = query.replace("{{bbox}}", ",".join(f"{x:.8f}" for x in bbox))
    if "{{bbox}}" in query:
        raise ValueError("查询需要 --bbox 南 西 北 东")
    if "{{" in query or "}}" in query:
        raise ValueError("仅展开 {{bbox}}。请先在 Overpass Turbo 展开 geocodeArea 等宏")
    if not re.search(r"\[\s*out\s*:\s*json\s*\]", query, re.I):
        raise ValueError("请在查询开头指定 [out:json]，几何请用 out geom 或 out center")
    return query.strip()


def brief(s):
    return " ".join(html.unescape(re.sub("<[^>]+>", " ", s)).split())[:500]


def fallback(endpoint):
    if endpoint.startswith(ASIA_URL):
        return "备用实例也不可用时，可下载分省离线包，做法见 references/overpass.md 的“服务器都连不上”。"
    return f"亚洲范围可加 --endpoint {ASIA_URL} 改用备用实例。"


def fetch(query, endpoint, method, timeout, limit, hint="也可用 --dry-run 导出查询或 --input 离线转换"):
    url = urllib.parse.urlsplit(endpoint)
    if url.scheme not in ("http", "https") or not url.netloc or url.fragment:
        raise ValueError("--endpoint 应是完整的 HTTP(S) interpreter 地址")
    params = urllib.parse.urlencode({"data": query}).encode("ascii")
    if method == "auto":
        method = "get" if len(params) < 1700 else "post"
    if method == "get":
        endpoint += ("&" if url.query else "?") + params.decode("ascii")
        params = None
    req = urllib.request.Request(endpoint, data=params, headers={
        "User-Agent": "GeolocatePhotosSkill/1.0 (manual OSM feature lookup)",
        "Accept": "application/json",
    })
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            return response.read(limit+1)
    except urllib.error.HTTPError as e:
        reason = brief(e.read(2048).decode("utf-8", "replace"))
        advice = {400: "检查 QL 语法", 429: "实例限流，请稍后再试",
                  504: "实例忙或超时，请缩小范围后再试"}.get(e.code, "检查服务状态或稍后再试")
        switch = "" if e.code == 400 else fallback(endpoint)
        raise ValueError(f"Overpass HTTP {e.code}，{advice}。{switch}{reason}") from e
    except (urllib.error.URLError, OSError, http.client.HTTPException) as e:
        raise ValueError(f"无法连接 Overpass ({url.hostname})，{e}。{fallback(endpoint)}{hint}") from e


def decode(raw, limit):
    if len(raw) > limit:
        raise ValueError("响应超过大小上限，请缩小范围或调整 --max-mb")
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, UnicodeError) as e:
        raise ValueError("未收到完整的 Overpass JSON，检查端点、查询及网络。"
                         + brief(raw[:4096].decode("utf-8", "replace"))) from e
    if not isinstance(data, dict):
        raise ValueError("输入应是含 elements 的 Overpass JSON 对象")
    if data.get("remark"):
        raise ValueError("Overpass 报告异常，结果可能不完整。"+brief(str(data["remark"])))
    if not isinstance(data.get("elements"), list):
        raise ValueError("Overpass JSON 缺少 elements 列表，请勿传入已转换的 GeoJSON")
    return data


def coord(x):
    if not isinstance(x, dict):
        return None
    a, b = x.get("lon"), x.get("lat")
    if (isinstance(a, (int, float)) and isinstance(b, (int, float))
            and -180 <= a <= 180 and -90 <= b <= 90):
        return [a, b]
    return None


def parts(points):
    # Nulls can occur with cropped out geom. Never draw a line across a gap.
    line = []
    for point in points:
        xy = coord(point)
        if xy is None:
            if len(line) >= 2:
                yield line
            line = []
        else:
            line.append(xy)
    if len(line) >= 2:
        yield line


def feature(geom, coords, attributes):
    return {"type": "Feature", "geometry": {"type": geom, "coordinates": coords},
            "properties": attributes}


def convert(elements):
    seen, result, skipped = set(), [], 0
    for e in elements:
        if not isinstance(e, dict) or e.get("type") not in ("node", "way", "relation") or "id" not in e:
            skipped += 1
            continue
        ident = f'{e["type"]}/{e["id"]}'
        if ident in seen:
            continue
        seen.add(ident)
        tags = dict(e.get("tags") or {})
        tags["osm_id"] = ident
        if e["type"] == "node" and coord(e) is not None:
            result.append(feature("Point", coord(e), tags))
            continue
        lines = list(parts(e.get("geometry") or []))
        if e["type"] == "relation":
            for member in e.get("members") or []:
                lines.extend(parts(member.get("geometry") or []))
        if lines:
            # Shorelines and multipart relations stay lines, with no invented rings or holes.
            result.append(feature("LineString", lines[0], tags) if len(lines) == 1
                          else feature("MultiLineString", lines, tags))
        elif coord(e.get("center")) is not None:
            tags["geometry_hint"] = "bbox_center"
            result.append(feature("Point", coord(e["center"]), tags))
        else:
            skipped += 1
    if skipped:
        print(f"跳过 {skipped} 个无可用几何的对象，请考虑 out geom 或 out center。", file=sys.stderr)
        if not result:
            raise ValueError("所有对象都缺少可用几何，不能导出为空结果")
    return result


def as_kml(features, title="OpenStreetMap", description=COPYRIGHT):
    root = ET.Element("kml", xmlns=KML)
    doc = ET.SubElement(root, "Document")
    ET.SubElement(doc, "name").text = title
    ET.SubElement(doc, "description").text = description
    for f in features:
        tags = f["properties"]
        pm = ET.SubElement(doc, "Placemark")
        ET.SubElement(pm, "name").text = str(tags.get("name") or tags.get("ref") or tags.get("osm_id"))
        attrs = ET.SubElement(pm, "ExtendedData")
        for key, value in tags.items():
            item = ET.SubElement(attrs, "Data", name=key)
            ET.SubElement(item, "value").text = str(value)
        kind = f["geometry"]["type"]
        xy = f["geometry"]["coordinates"]
        container = ET.SubElement(pm, "MultiGeometry") if kind == "MultiLineString" else pm
        segments = xy if kind == "MultiLineString" else [[xy]] if kind == "Point" else [xy]
        for line in segments:
            geom = ET.SubElement(container, "Point" if kind == "Point" else "LineString")
            ET.SubElement(geom, "coordinates").text = " ".join(f"{x},{y},0" for x, y in line)
    return ET.tostring(root, encoding="unicode", xml_declaration=True)


def det(u, v):
    return u[0]*v[1] - u[1]*v[0]


def minus(a, b):
    return a[0]-b[0], a[1]-b[1]


def crossing(a, b, c, d):
    """Intersection of two short non-collinear segments in lon, lat."""
    if (max(a[0], b[0]) < min(c[0], d[0]) or max(c[0], d[0]) < min(a[0], b[0])
            or max(a[1], b[1]) < min(c[1], d[1]) or max(c[1], d[1]) < min(a[1], b[1])):
        return None
    v, w = minus(b, a), minus(d, c)
    denominator = det(v, w)
    if abs(denominator) < 1.e-20:
        return None
    t, u = det(minus(c, a), w)/denominator, det(minus(c, a), v)/denominator
    if -1.e-10 <= t <= 1+1.e-10 and -1.e-10 <= u <= 1+1.e-10:
        return [a[0]+t*v[0], a[1]+t*v[1]]
    return None


def segment_distance(point, a, b):
    # Sufficient for checking sub-kilometre distances on a local map.
    lat_m = math.pi*6371008.8/180
    lon_m = lat_m*math.cos(math.radians(point[1]))
    x, y = (a[0]-point[0])*lon_m, (a[1]-point[1])*lat_m
    dx, dy = (b[0]-a[0])*lon_m, (b[1]-a[1])*lat_m
    size = dx*dx+dy*dy
    t = min(1, max(0, -(x*dx+y*dy)/size)) if size else 0
    return math.hypot(x+t*dx, y+t*dy)


def rail_crossings(features, bbox):
    rail, roads, bridges = [], [], []
    for f in features:
        t, g = f["properties"], f["geometry"]
        bridge = t.get("bridge", "no") != "no"
        if g["type"] == "Point":
            raise ValueError("交点复核需要线几何，请用 out geom 而非 out center")
        lines = [g["coordinates"]] if g["type"] == "LineString" else g["coordinates"]
        for line in lines:
            spans = [(t["osm_id"], a, b) for a, b in zip(line, line[1:])]
            if t.get("railway") == "rail" and t.get("highspeed") == "yes" and bridge:
                rail.extend(spans)
            if t.get("highway") == "motorway":
                roads.extend(spans)
                if bridge:
                    bridges.extend(spans)
    found = {}
    if not bridges or not rail:
        return []
    if len(rail)*len(roads) > 10_000_000:
        raise ValueError("交点组合过多，请将 --bbox 缩小后分区查询")
    for rid, a, b in rail:
        for mid, c, d in roads:
            xy = crossing(a, b, c, d)
            if xy is None:
                continue
            if bbox and not (bbox[1] <= xy[0] <= bbox[3] and bbox[0] <= xy[1] <= bbox[2]):
                continue
            key = (rid, mid, round(xy[0], 8), round(xy[1], 8))
            if key in found:
                continue
            dist, nearest = min((segment_distance(xy, p, q), bid) for bid, p, q in bridges)
            if dist <= 200:
                found[key] = feature("Point", xy, {"osm_id": rid, "motorway_id": mid,
                    "nearest_bridge_id": nearest, "bridge_distance_m": round(dist, 2),
                    "same_motorway_way": mid == nearest})
    return list(found.values())


def write(text, path):
    if path in (None, "-"):
        print(text)
        return
    with open(path, "x", encoding="utf-8") as dest:
        dest.write(text + "\n")


def main():
    p = argparse.ArgumentParser(description=__doc__+" 使用小范围，输出文件不可已存在。")
    source = p.add_mutually_exclusive_group()
    source.add_argument("--template", choices=list(TEMPLATES), help="内置模板名，需要 --bbox，离线复核时除外")
    source.add_argument("--query", help="带 [out:json] 的 QL 文本")
    source.add_argument("--file", help="UTF-8 查询文件，- 表示标准输入")
    p.add_argument("--list", action="store_true", help="列出所有可直接复制到 Turbo 的模板")
    p.add_argument("--input", help="离线读取原始 Overpass JSON，- 表示标准输入")
    p.add_argument("--bbox", nargs=4, metavar=("S", "W", "N", "E"), type=float, help="南、西、北、东，WGS84 十进制度")
    p.add_argument("--dry-run", action="store_true", help="仅打印实际 QL，不联网")
    p.add_argument("--endpoint", default=DEFAULT_URL, help="Overpass interpreter 地址")
    p.add_argument("--method", choices=("auto", "get", "post"), default="auto", help="默认短查询 GET，长查询 POST")
    p.add_argument("--timeout", type=int, default=55, help="单次网络操作超时秒数，默认 55")
    p.add_argument("--max-mb", type=int, default=8, help="原始响应上限 MiB，默认 8")
    p.add_argument("--format", choices=("geojson", "kml", "osm"), default="geojson",
                   help="默认 GeoJSON，osm 保留原始 Overpass JSON，不做本地筛选")
    p.add_argument("-o", "--output", help="另存到新文件，默认标准输出")
    a = p.parse_args()
    if a.list:
        print("\n".join(TEMPLATES))
        return
    if not 1 <= a.max_mb <= 128 or not 1 <= a.timeout <= 600:
        p.error("--max-mb 应为 1–128，--timeout 应为 1–600")
    limit = a.max_mb * 1024**2
    try:
        if a.output not in (None, "-") and Path(a.output).exists():
            raise ValueError(f"输出文件已存在，请选择新路径 {a.output}")
        if a.input:
            if (a.dry_run or a.query or a.file or (a.bbox and not a.template)
                    or a.template not in (None, "rail-motorway")):
                p.error("--input 只可配合转换选项，或 --template rail-motorway 做本地交点复核")
            if a.bbox:
                expanded(TEMPLATES[a.template].read_text(encoding="utf-8"), a.bbox)
            if a.input == "-":
                raw = sys.stdin.buffer.read(limit+1)
            else:
                with open(a.input, "rb") as stream:
                    raw = stream.read(limit+1)
        else:
            if a.file:
                query = sys.stdin.read() if a.file == "-" else Path(a.file).read_text(encoding="utf-8")
            elif a.template:
                query = TEMPLATES[a.template].read_text(encoding="utf-8")
            elif a.query:
                query = a.query
            else:
                p.error("请选择 --template、--query、--file、--input 或 --list")
            query = expanded(query, a.bbox)
            if a.dry_run:
                write(query, a.output)
                return
            raw = fetch(query, a.endpoint, a.method, a.timeout, limit)
        data = decode(raw, limit)
        print(f"原始对象 {len(data['elements'])} 个。", file=sys.stderr)
        if a.format == "osm":
            write(json.dumps(data, ensure_ascii=False, allow_nan=False), a.output)
            return
        features = convert(data["elements"])
        if a.template == "rail-motorway":
            features = rail_crossings(features, a.bbox)
        print(f"导出 {len(features)} 个要素。空结果不能排除漏标。", file=sys.stderr)
        if a.format == "kml":
            text = as_kml(features)
        else:
            text = json.dumps({"type": "FeatureCollection", "attribution": COPYRIGHT,
                               "features": features}, ensure_ascii=False, allow_nan=False)
        write(text, a.output)
    except (ValueError, OSError, TypeError, AttributeError, RecursionError) as exc:
        p.error(str(exc))


if __name__ == "__main__":
    main()
