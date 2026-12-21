#!/usr/bin/env python3
"""从 .osm.pbf、Overpass JSON 或 GeoJSON 提取架空电力线，供 towers.py 反复搜索。"""
import argparse
import json
import sqlite3
import struct
from array import array
from contextlib import closing
from pathlib import Path

import geo
import overpass
import sites
import terrain

POWERS = ("line", "minor_line")
KEYS = ("power", "voltage", "circuits", "cables")
KINDS = (None, "tower", "pole", "other")
NODE = struct.Struct("<ddqB")  # lat, lon, optional OSM node id (0 = unknown), power code
SCHEMA = "powerlines/1"


def tags_of(tags):
    return {k: str(tags[k]) for k in KEYS if k in tags}


def kind(power):
    return KINDS.index(power) if power in KINDS else 3


def parts(way_id, tags, nodes, counts):
    # Missing references and clipped out geom must never create phantom spans.
    piece, line = 0, []
    for node in nodes:
        if node is None:
            counts["missing_nodes"] += 1
            if len(line) >= 2:
                yield way_id, piece, tags, line
                piece += 1
            line = []
        else:
            line.append(node)
    if len(line) >= 2:
        yield way_id, piece, tags, line


def pbf_ways(path, counts, fast=False):
    osm = terrain.optional("osmium")
    if not hasattr(osm, "FileProcessor"):
        raise ValueError("读取 PBF 需要新版 pyosmium，可用 python3 -m pip install -U 'osmium>=4'")
    # Keep only the references of power ways, never a planet-wide location index.
    select = osm.filter.TagFilter(*[("power", v) for v in POWERS])
    ways = [(way.id, tags_of(way.tags), array("q", (n.ref for n in way.nodes)))
            for way in osm.FileProcessor(str(path), osm.osm.WAY).with_filter(select)]
    if not ways:
        return
    locations = dict.fromkeys(i for _, _, refs in ways for i in refs)
    reader = osm.FileProcessor(str(path), osm.osm.NODE)
    if fast:
        # IdFilter trades memory (a bitmap up to the largest OSM id) for speed.
        reader = reader.with_filter(osm.filter.IdFilter(locations))
    for node in reader:
        if node.id in locations and node.location.valid():
            locations[node.id] = NODE.pack(node.lat, node.lon, node.id, kind(node.tags.get("power")))
    del reader
    for way_id, tags, refs in ways:
        nodes = (NODE.unpack(locations[i]) if locations[i] else None for i in refs)
        yield from parts(way_id, tags, nodes, counts)


def osm_nodes(way, lookup):
    refs = way.get("nodes", [])
    geometry = way.get("geometry")
    if geometry is None:
        if not lookup:
            raise ValueError("只有节点编号或中心点，请用 out geom，或一并返回 node 坐标")
        geometry = [lookup.get(i) for i in refs]
    if not geometry or (refs and len(geometry) != len(refs)):
        raise ValueError("OSM way 需要 out geom，或节点编号和相应的 node 坐标")
    for i, item in enumerate(geometry):
        if item is None:
            yield None
            continue
        if overpass.coord(item) is None:
            raise ValueError("OSM geometry 中需要有效的 lat、lon")
        ref = refs[i] if refs else 0
        tags = lookup.get(ref, {}).get("tags", {})
        yield (*geo.point(item["lat"], item["lon"]), int(ref), kind(tags.get("power")))


def json_ways(path, counts):
    if path.stat().st_size > 128 << 20:
        raise ValueError("JSON 超过 128 MiB，可分区导出或用 .osm.pbf")
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict):
        raise ValueError("需要 GeoJSON 对象，或含 elements 列表的 Overpass JSON")
    if data.get("remark"):
        raise ValueError("Overpass 返回异常，结果可能不完整。"+overpass.brief(str(data["remark"])))
    if isinstance(data.get("elements"), list):
        lookup = {e["id"]: e for e in data["elements"] if e.get("type") == "node"}
        for way in data["elements"]:
            tags = way.get("tags", {})
            if way.get("type") == "way" and tags.get("power") in POWERS:
                yield from parts(int(way["id"]), tags_of(tags), osm_nodes(way, lookup), counts)
        return

    if data.get("type") not in ("FeatureCollection", "Feature"):
        raise ValueError("输入应是 GeoJSON 要素集、含 elements 的 Overpass JSON 或电力线数据库")
    for feature in data["features"] if data["type"] == "FeatureCollection" else [data]:
        tags = feature.get("properties") or {}
        if tags.get("power") not in POWERS:
            continue
        ident = str(tags.get("osm_id", feature.get("id", "")))
        if ident.startswith(("node/", "relation/")):
            continue
        way_id = ident.removeprefix("way/")
        if not way_id.removeprefix("-").isdigit():
            raise ValueError("GeoJSON 电力线需要 properties.osm_id（way/编号）或数值 id")
        geom = feature["geometry"]
        if geom["type"] not in ("LineString", "MultiLineString"):
            raise ValueError("电力线需要折线，Overpass 请用 out geom，不能用 out center")
        xy = geom["coordinates"]
        lines = [xy] if geom["type"] == "LineString" else xy
        for i, line in enumerate(lines):
            if len(line) < 2:
                raise ValueError("GeoJSON 折线至少需要两个点")
            yield int(way_id), i, tags_of(tags), [(*sites.position(p), 0, 0) for p in line]


def extract(path, output, fast=False):
    counts = {"parts": 0, "nodes": 0, "tower_nodes": 0, "missing_nodes": 0}
    pbf = path.suffix.lower() == ".pbf"
    if fast and not pbf:
        raise ValueError("--fast-pbf 仅适用于 .osm.pbf")
    rows = pbf_ways(path, counts, fast) if pbf else json_ways(path, counts)
    # Exclusive creation protects the input and any existing cache.
    output.touch(exist_ok=False)
    try:
        with closing(sqlite3.connect(output)) as db, db:
            db.execute("CREATE TABLE lines (way INTEGER, part INTEGER, tags TEXT, south REAL, "
                       "west REAL, north REAL, east REAL, nodes BLOB)")
            for way_id, piece, tags, nodes in rows:
                lat, lon, _, codes = zip(*nodes)
                coords = b"".join(NODE.pack(*n) for n in nodes)
                db.execute("INSERT INTO lines VALUES (?,?,?,?,?,?,?,?)",
                           (way_id, piece, json.dumps(tags, separators=(",", ":")),
                            min(lat), min(lon), max(lat), max(lon), coords))
                counts["parts"] += 1
                counts["nodes"] += len(nodes)
                counts["tower_nodes"] += codes.count(1)
            db.execute("CREATE TABLE meta (schema TEXT, attribution TEXT)")
            db.execute("INSERT INTO meta VALUES (?,?)", (SCHEMA, overpass.COPYRIGHT))
    except BaseException:
        output.unlink(missing_ok=True)
        raise
    return dict(counts, bytes=output.stat().st_size, attribution=overpass.COPYRIGHT)


def read(path, bbox, counts):
    """Yield (OSM way id, contiguous part number, tags, nodes) in source order."""
    if path.suffix.lower() == ".pbf":
        raise ValueError("请先运行 python3 scripts/powerlines.py 区域.osm.pbf -o lines.db，再搜索 lines.db")
    with path.open("rb") as stream:
        database = stream.read(16) == b"SQLite format 3\0"
    if not database:
        yield from json_ways(path, counts)
        return
    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro", uri=True)) as db:
        if db.execute("SELECT schema FROM meta").fetchone() != (SCHEMA,):
            raise ValueError("请用 powerlines.py 生成电力线数据库")
        query = "SELECT way, part, tags, nodes FROM lines"
        if bbox:
            query += " WHERE north>=? AND east>=? AND south<=? AND west<=?"
        for way, part, tags, nodes in db.execute(query+" ORDER BY rowid", bbox or ()):
            yield way, part, json.loads(tags), list(NODE.iter_unpack(nodes))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("input", type=Path, help="power=line / minor_line 的原始数据。仅 .osm.pbf 需 osmium>=4")
    p.add_argument("-o", "--output", required=True, type=Path, help="新的 SQLite 文件，如 lines.db")
    p.add_argument("--fast-pbf", action="store_true", help="用额外位图加速 PBF，可能多占约 2 GiB 内存")
    args = p.parse_args()
    try:
        print(json.dumps(extract(args.input, args.output, args.fast_pbf), ensure_ascii=False))
    except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError,
            RuntimeError, sqlite3.Error, struct.error) as exc:
        p.error(f"提取失败，检查输入格式及新文件路径。{exc}")


if __name__ == "__main__":
    main()
