#!/usr/bin/env python3
"""从离线 .osm.pbf 按标签和范围提取点与线，存为 GeoJSON，供 sites.py、scan.py 或地图软件使用。"""
import argparse
import json
from pathlib import Path

import sites
import terrain


def parse_tags(items):
    """key matches any value. key=a,b restricts it. Repeating a key merges its values."""
    wanted = {}
    for item in items:
        key, eq, values = item.partition("=")
        values = {v.strip() for v in values.split(",")} if eq else None
        key = key.strip()
        if not key or values is not None and "" in values:
            raise ValueError("--tag 写成 键 或 键=值1,值2，如 --tag highway=primary,secondary")
        old = wanted.get(key, set())
        wanted[key] = None if values is None or old is None else old | values
    return wanted


def matches(tags, wanted):
    return any(key in tags and (values is None or tags[key] in values) for key, values in wanted.items())


def feature(kind, number, tags, shape, coordinates):
    return {"type": "Feature", "id": f"{kind}/{number}", "properties": dict(tags, osm_type=kind, osm_id=number),
            "geometry": {"type": shape, "coordinates": coordinates}}


def extract(path, wanted, bbox, limit):
    osmium = terrain.optional("osmium")
    if not path.is_file():
        raise ValueError(f"找不到文件 {path}")
    if not hasattr(osmium, "FileProcessor"):
        raise ValueError("需要 osmium 4 或更新版本，用 terrain.py check 查看当前版本")
    # Nodes must be read as well, or way coordinates cannot be resolved.
    reader = (osmium.FileProcessor(str(path), osmium.osm.NODE | osmium.osm.WAY)
              .with_locations().with_filter(osmium.filter.KeyFilter(*wanted)))
    features, skipped = [], 0
    for item in reader:
        tags = {t.k: t.v for t in item.tags}
        if not matches(tags, wanted):
            continue
        if item.is_node():
            shape, kind = "Point", "node"
            line = [(item.location.lon, item.location.lat)] if item.location.valid() else []
        else:
            shape, kind = "LineString", "way"
            line = [(n.location.lon, n.location.lat) for n in item.nodes if n.location.valid()]
            # Joining across an unresolved node would invent a segment.
            if len(line) != len(item.nodes) or len(line) < 2:
                skipped += 1
                continue
        if not any(sites.inside(lat, lon, bbox) for lon, lat in line):
            continue
        features.append(feature(kind, item.id, tags, shape, line[0] if shape == "Point" else line))
        if len(features) > limit:
            raise ValueError(f"结果超过 {limit} 个，可缩小 --bbox、限定标签值或调高 --limit")
    return features, skipped


def main():
    p = argparse.ArgumentParser(description=__doc__+" 离线运行，需 osmium 4。坐标为 WGS84。关系不展开，面以外圈线表示。")
    p.add_argument("source", type=Path, help="已下载的 .osm.pbf，如 Geofabrik 分省包")
    p.add_argument("--tag", action="append", required=True, metavar="KEY[=V1,V2]",
                   help="要取的标签，可重复，满足任意一条即可。如 highway=primary,secondary 或 power=generator")
    p.add_argument("--bbox", nargs=4, type=float, metavar=("S", "W", "N", "E"),
                   help="WGS84 南 西 北 东，至少一个节点落入才保留，线不裁断。省略则取整个文件")
    p.add_argument("--limit", type=int, default=500_000, help="结果数量上限，默认 500000")
    p.add_argument("-o", "--out", type=Path, required=True, help="新的 .geojson 文件")
    a = p.parse_args()
    try:
        if a.out.exists() or a.out.is_symlink():
            raise ValueError("输出已存在，请使用新文件名")
        bbox = sites.bbox_ok(a.bbox) if a.bbox else None
        features, skipped = extract(a.source, parse_tags(a.tag), bbox, a.limit)
        with a.out.open("x", encoding="utf-8") as f:
            json.dump({"type": "FeatureCollection", "attribution": "© OpenStreetMap contributors, ODbL",
                       "features": features}, f, ensure_ascii=False)
        counts = {k: sum(q["properties"]["osm_type"] == k for q in features) for k in ("node", "way")}
        print(json.dumps({"out": str(a.out), **counts, "skipped_incomplete_ways": skipped,
                          "note": "地图可能漏标，没有结果不能排除候选"}, ensure_ascii=False))
    except (ValueError, OSError, RuntimeError) as exc:
        p.error(str(exc))


if __name__ == "__main__":
    main()
