#!/usr/bin/env python3
"""按名字列出所有同名地点的坐标，或列出某个行政区的全部下一级。默认查 OpenStreetMap，坐标 WGS84。"""
import argparse
import csv
import hashlib
import http.client
import io
import json
import os
import re
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import geo
import lookup
import maptiles
import overpass
import sites

AGENT = "GeolocatePhotosSkill/1.0 (manual place lookup)"
KEYS = ("name", "name:zh", "name:en", "alt_name", "official_name", "short_name", "old_name")
AREA_KEYS = ("name", "name:zh", "name:en", "official_name")
KINDS = ("amenity", "shop", "tourism", "historic", "leisure", "office", "healthcare", "craft", "aeroway", "railway",
         "public_transport", "man_made", "power", "natural", "waterway", "highway", "landuse", "place", "boundary",
         "building", "type")
SUFFIXES = ("市", "省", "县", "区")
HAN = re.compile("[\u4e00-\u9fff]{2,}")
FULL = re.compile("[省市县縣区區]$")   # Not 州 or 都, as in 福州 and 成都.
SOURCES = {
    "osm": ("OpenStreetMap", None, overpass.COPYRIGHT),
    "nominatim": ("Nominatim", None, overpass.COPYRIGHT),
    "gaode": ("高德地图", "AMAP_KEY", "高德地图，GCJ-02 已换成 WGS84。服务协议不允许存储、缓存或抓取，结果只作当次查询用"),
    "baidu": ("百度地图", "BAIDU_AK", "百度地图，按 GCJ-02 取回后换成 WGS84。服务协议不允许存储、缓存或抓取，结果只作当次查询用"),
    "tianditu": ("天地图", "TIANDITU_TK", "天地图，CGCS2000，与 WGS84 的差别可忽略"),
}
COLUMNS = ("lat", "lon", "name", "source_id", "category", "region", "south", "west", "north", "east")
CAUTION = "地图没收录不等于不存在。同名点可能很多，也可能是公交站、道路或分校，用类别和行政区区分后再核对画面。"


class Web:
    """Cached, paced access. Keyed services are never cached, as their terms forbid it."""

    def __init__(self, a):
        self.cache, self.timeout, self.offline = a.cache, a.timeout, a.offline
        self.endpoint, self.limit = a.endpoint, a.max_mb*1024**2
        self.requests = self.received = 0

    def pace(self):
        self.cache.mkdir(parents=True, exist_ok=True)
        stamp = self.cache/".last"
        if stamp.exists():
            time.sleep(min(1, max(0, 1.05-(time.time()-stamp.stat().st_mtime))))
        stamp.touch()

    def cached(self, key, load, check):
        path = self.cache/(hashlib.sha256(key.encode()).hexdigest()[:24]+".json")
        if path.is_file():
            return check(path.read_bytes())
        if self.offline:
            raise ValueError("--offline 缺少这次查询的缓存")
        self.pace()
        raw = load()
        self.requests, self.received = self.requests+1, self.received+len(raw)
        data = check(raw)
        tmp = path.with_suffix(f".{os.getpid()}.tmp")
        tmp.write_bytes(raw)
        tmp.replace(path)
        return data

    def overpass(self, query):
        def load():
            for wait in (5, 10, None):      # The public servers ask busy clients to back off.
                try:
                    return overpass.fetch(query, self.endpoint, "auto", self.timeout, self.limit,
                                          "也可用 links 生成网页地图的搜索链接")
                except ValueError as exc:
                    if "HTTP 429" not in str(exc) or wait is None:
                        raise
                    print(f"服务器忙，{wait} 秒后重试", file=sys.stderr)
                    time.sleep(wait)

        return self.cached(self.endpoint+"\n"+query, load,
                           lambda raw: overpass.decode(raw, self.limit))["elements"]

    def get(self, url, who, secret=None):
        def load():
            request = urllib.request.Request(url, headers={"User-Agent": AGENT, "Accept": "application/json"})
            try:
                with urllib.request.urlopen(request, timeout=self.timeout) as r:
                    return r.read(self.limit+1)
            except urllib.error.HTTPError as exc:
                raise ValueError(f"{who} HTTP {exc.code}，检查密钥、额度或稍后再试") from exc
            except (urllib.error.URLError, OSError, http.client.HTTPException) as exc:
                raise ValueError(f"无法连接{who}，{hide(str(exc), secret)}") from exc

        def check(raw):
            if len(raw) > self.limit:
                raise ValueError(f"{who}的响应超过 --max-mb")
            try:
                return json.loads(raw)
            except ValueError as exc:
                raise ValueError(f"{who}没有返回 JSON") from exc

        if secret is None:
            return self.cached(url, load, check)
        if self.offline:
            raise ValueError(f"{who}的结果不缓存，不能用 --offline")
        self.pace()
        raw = load()
        self.requests, self.received = self.requests+1, self.received+len(raw)
        return check(raw)


def hide(text, secret):
    return text.replace(urllib.parse.quote(secret), "***").replace(secret, "***") if secret else text


def quoted(text):
    return '"'+text.replace("\\", "\\\\").replace('"', '\\"')+'"'


def pattern(names):
    return "|".join(re.sub(r"([\\.^$*+?()\[\]{}|])", r"\\\1", n) for n in names)


def clean(names):
    names = list(dict.fromkeys(" ".join(n.split()) for n in names))
    if not all(names) or any(ord(c) < 32 for n in names for c in n):
        raise ValueError("名字不能为空")
    return names


# Overpass QL -----------------------------------------------------------------

BRIEF = ('convert place ::id=id(),osm=type()+"/"+id(),name=t["name"],zh=t["name:zh"],'
         'en=t["name:en"],level=t["admin_level"];out;')


def variants(name):
    """福州 is mapped as 福州市, so a bare Chinese name is also tried with the usual endings."""
    return [name]+[name+s for s in SUFFIXES] if HAN.fullmatch(name) and not FULL.search(name) else [name]


def area_query(path):
    """Named administrative relations into .p, each step of 省/市/区 restricted to the one before."""
    if path.startswith("relation/") or path.isdigit():
        number = path.split("/")[-1]
        if not number.isdigit():
            raise ValueError("行政区编号写成 relation/数字")
        return f"rel({number})->.p;"
    steps = clean(re.split(r"[/／>]", path))
    text, scope = "", ""
    for k, name in enumerate(steps):
        rows = [f'rel["boundary"="administrative"][{quoted(key)}={quoted(v)}]{scope};'
                for key in AREA_KEYS for v in (variants(name) if key == "name" else [name])]
        text += "("+"".join(rows)+")->.p;"
        if k < len(steps)-1:
            text += ".p map_to_area->.s;"
            scope = "(area.s)"
    return text


def kind_filter(kind):
    """amenity=school, place=village|hamlet or just shop, as a tag filter."""
    if not kind:
        return ""
    found = re.fullmatch(r"([a-z_:]+)(?:=([\w:;|-]+))?", kind)
    if not found:
        raise ValueError("--kind 写成 OSM 标签，如 amenity=school、place=village|hamlet、shop")
    key, value = found.groups()
    if not value:
        return f"[{quoted(key)}]"
    return f'[{quoted(key)}~"^({value})$"]' if "|" in value else f"[{quoted(key)}={quoted(value)}]"


def find_query(names, inside, box, near, match, kind, seconds, most):
    text, scope = f"[out:json][timeout:{seconds}];", ""
    if inside:
        text += area_query(inside)+".p out ids bb;.p "+BRIEF+".p map_to_area->.a;"
        scope = "(area.a)"
    if box:
        scope += "("+",".join(f"{x:.6f}" for x in box)+")"
    if near:
        scope += f"(around:{near[2]*1000:.0f},{near[0]:.6f},{near[1]:.6f})"
    if match == "contains":
        test = f'[~"^({"|".join(KEYS)})$"~{quoted(pattern(names))},i]'
        # Gathering the kind first and then reading names is far cheaper than a name scan over a city.
        text += f"nwr{kind_filter(kind)}{scope}->.s;nwr.s{test}->.r;" if kind else f"nwr{test}{scope}->.r;"
    else:
        rows = [f"nwr[{quoted(k)}={quoted(n)}]{kind_filter(kind)}{scope};" for k in KEYS for n in names]
        text += "("+"".join(rows)+")->.r;"
    return text+f".r out count;.r out tags center {most};"


def children_query(number, level, seconds):
    """Walk down the levels. A deeper unit counts only where no listed unit already covers it,
    which keeps county-level cities run directly by a province."""
    text = f"[out:json][timeout:{seconds}];rel({number});map_to_area->.a;"
    for k, step in enumerate(level):
        text += f'rel(area.a)["boundary"="administrative"]["admin_level"="{step}"]->.d;'
        if k:
            text += "rel.d(area.c)->.n;(.d;- .n;)->.d;"
        text += ".d out ids bb;.d "+BRIEF
        if k < len(level)-1:
            text += ("(.u;.d;)->.u;" if k else ".d->.u;")+".u map_to_area->.c;"
    return text


def region_query(points, seconds):
    return f"[out:json][timeout:{seconds}];"+"".join(
        f'make mark n={k};out;is_in({lat:.6f},{lon:.6f})->.i;area.i["boundary"="administrative"];'
        'convert place ::id=id(),name=t["name"],level=t["admin_level"];out;'
        for k, (lat, lon) in enumerate(points))


# Reading answers -------------------------------------------------------------

def number(level):
    return int(level) if level and level.isdigit() else 99


def units(elements):
    """Relations with bounds joined to their short descriptions."""
    boxes = {e["id"]: e["bounds"] for e in elements if e.get("type") == "relation" and e.get("bounds")}
    out = {}
    for e in elements:
        if e.get("type") == "place" and e["id"] in boxes and e["tags"].get("osm") == f"relation/{e['id']}":
            t, b = e["tags"], boxes[e["id"]]
            out[e["id"]] = {"name": t["name"] or t["zh"] or t["en"], "name_zh": t["zh"], "name_en": t["en"],
                            "level": number(t["level"]), "source_id": t["osm"],
                            "bbox": [b["minlat"], b["minlon"], b["maxlat"], b["maxlon"]]}
    return list(out.values())


def middle(box):
    s, w, n, e = box
    lon = (w+e)/2 if w <= e else ((w+e+360)/2+180) % 360-180
    return round((s+n)/2, 6), round(lon, 6)


def category(tags):
    for key in KINDS:
        if tags.get(key) and tags[key] != "no":
            return f"{key}={tags[key]}"
    return ""


def linear(row):
    return row["category"].split("=")[0] in ("highway", "railway", "waterway") and row["source_id"][0] == "w"


def transit(row):
    return row["category"].startswith("public_transport=") or row["category"] in (
        "highway=bus_stop", "amenity=bus_station", "railway=platform", "railway=stop", "railway=subway_entrance")


def merged(rows):
    """Segments of one road or river within 2 km of each other become a single row."""
    out = []
    for row in rows:
        if linear(row):
            twins = [r for r in out if r.get("_spots") and r["name"] == row["name"]
                     and r["category"].split("=")[0] == row["category"].split("=")[0]
                     and any(geo.distance(p, (row["lat"], row["lon"])) <= 2000 for p in r["_spots"])]
            row["_spots"], row["segments"] = [(row["lat"], row["lon"])], 1
            for r in twins[1:]:
                twins[0]["_spots"] += r["_spots"]
                twins[0]["segments"] += r["segments"]
                out.remove(r)
            if twins:
                twins[0]["_spots"] += row["_spots"]
                twins[0]["segments"] += 1
                continue
        out.append(row)
    for row in out:
        row.pop("_spots", None)
    return out


def matched(tags, names, name):
    """The other tag that matched, for a place shown under a different main name."""
    words = [n.casefold() for n in names]
    if any(w in name.casefold() for w in words):
        return ""
    return next((f"{k}={tags[k]}" for k in KEYS if any(w in tags.get(k, "").casefold() for w in words)), "")


def osm_places(elements, names=()):
    rows, seen = [], set()
    for e in elements:
        xy = overpass.coord(e if e.get("type") == "node" else e.get("center"))
        ident = f"{e.get('type')}/{e.get('id')}"
        if e.get("type") not in ("node", "way", "relation") or xy is None or ident in seen:
            continue
        seen.add(ident)
        tags = e.get("tags") or {}
        name = tags.get("name") or tags.get("name:zh") or tags.get("name:en") or ""
        rows.append({"name": name, "matched": matched(tags, names, name),
                     "name_zh": tags.get("name:zh", ""), "name_en": tags.get("name:en", ""),
                     "category": category(tags), "lat": round(xy[1], 6), "lon": round(xy[0], 6),
                     "region": "", "source_id": ident, "url": "https://www.openstreetmap.org/"+ident})
    # Mapped outlines before single points, since signs and entrances often borrow the name of the real thing.
    return sorted(merged(rows), key=lambda r: (transit(r), bool(r["matched"]), r["source_id"].startswith("node")))


def label(chain):
    """Nested names from country down. Coterminous levels often share a name."""
    names = [name for _, name in sorted(chain, key=lambda c: c[0]) if name]
    return " / ".join(dict.fromkeys(names))


def add_regions(rows, web, seconds):
    for k in range(0, len(rows), 40):
        part = rows[k:k+40]
        found, now = {}, None
        for e in web.overpass(region_query([(r["lat"], r["lon"]) for r in part], seconds)):
            if e["type"] == "mark":
                now = found.setdefault(int(e["tags"]["n"]), [])
            elif now is not None:
                now.append((number(e["tags"].get("level")), e["tags"].get("name")))
        for i, row in enumerate(part):
            row["region"] = label(found.get(i, []))


# Keyed map services ----------------------------------------------------------

def key_for(source):
    name, variable, _ = SOURCES[source]
    value = os.environ.get(variable, "").strip()
    if not value:
        raise ValueError(f"{name}需要密钥，先在环境变量 {variable} 里设好自己申请的密钥。没有密钥可用 links 打开网页查")
    return value


def keyed_url(source, name, inside, key, page):
    if source == "gaode":
        base, q = "https://restapi.amap.com/v5/place/text", {
            "keywords": name, "page_size": 25, "page_num": page+1, "key": key}
        if inside:
            q.update(region=inside, city_limit="true")
    elif source == "baidu":
        base, q = "https://api.map.baidu.com/place/v3/region", {
            "query": name, "region": inside or "全国", "region_limit": "true" if inside else "false",
            "ret_coordtype": "gcj02ll", "output": "json", "page_size": 20, "page_num": page, "ak": key}
    else:
        if not inside:
            raise ValueError("天地图要配 --in，写省、市或区县的名字或国标码")
        post = {"keyWord": name, "queryType": 12, "start": page*50, "count": 50, "specify": inside}
        base, q = "http://api.tianditu.gov.cn/v2/search", {
            "postStr": json.dumps(post, ensure_ascii=False, separators=(",", ":")), "type": "query", "tk": key}
    return base+"?"+urllib.parse.urlencode(q)


def earth(lat, lon):
    lat, lon = maptiles.wgs(*geo.point(lat, lon))
    return round(lat, 6), round(lon, 6)


def keyed_rows(source, data):
    """One page of results. Raises with the service's own message when it refuses."""
    out = []

    def add(name, lat, lon, kind, region, ident, address):
        out.append({"name": name, "category": kind or "", "lat": lat, "lon": lon,
                    "region": " / ".join(dict.fromkeys(str(x) for x in region if x)),
                    "source_id": f"{source}/{ident}", "address": address or ""})

    if source == "gaode":
        if str(data.get("status")) != "1":
            raise ValueError(f"高德地图拒绝了请求，{data.get('info')} {data.get('infocode', '')}")
        for p in data.get("pois") or []:
            lon, lat = map(float, p["location"].split(","))
            add(p["name"], *earth(lat, lon), p.get("type"), (p.get("pname"), p.get("cityname"), p.get("adname")),
                p["id"], p.get("address"))
    elif source == "baidu":
        if data.get("status") != 0:
            raise ValueError(f"百度地图拒绝了请求，{data.get('message')} {data.get('status')}")
        for p in data.get("results") or []:
            if p.get("location"):       # Without a match the service lists cities, which have no position.
                add(p["name"], *earth(float(p["location"]["lat"]), float(p["location"]["lng"])),
                    (p.get("detail_info") or {}).get("classified_poi_tag"),
                    (p.get("province"), p.get("city"), p.get("area")), p.get("uid", ""), p.get("address"))
    else:
        status = data.get("status") or {}
        if str(status.get("infocode", data.get("code"))) != "1000":
            raise ValueError(f"天地图拒绝了请求，{status.get('cndesc') or data.get('message') or data.get('msg')}")
        for p in data.get("pois") or []:
            lon, lat = map(float, re.split("[, ]+", p["lonlat"].strip()))
            add(p["name"], *(round(v, 6) for v in geo.point(lat, lon)), p.get("typeName"),
                (p.get("province"), p.get("city"), p.get("county")), p.get("hotPointID", ""), p.get("address"))
    return out


def keyed_places(source, names, inside, match, limit, web):
    """Rows, and the names whose last page was still full."""
    key, size, out, more = key_for(source), {"gaode": 25, "baidu": 20, "tianditu": 50}[source], {}, []
    for name in names:
        for page in range(max(1, -(-limit//size))):
            data = web.get(keyed_url(source, name, inside, key, page), SOURCES[source][0], key)
            got = keyed_rows(source, data)
            out.update((r["source_id"], r) for r in got if match != "exact" or r["name"] == name)
            if not got or len(data.get("results" if source == "baidu" else "pois") or []) < size:
                break
        else:
            more.append(name)
    return list(out.values()), more


# Nominatim, only at an address the user names --------------------------------

def nominatim_url(server, name, inside, box):
    parts = urllib.parse.urlsplit(server)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise ValueError("--nominatim 应是完整的 http(s) 服务地址")
    q = {"q": f"{name}, {inside}" if inside else name, "format": "jsonv2", "limit": 40, "addressdetails": 0,
         "dedupe": 0, "accept-language": "zh,en"}
    if box:
        q.update(viewbox=f"{box[1]},{box[0]},{box[3]},{box[2]}", bounded=1)
    return server.rstrip("/")+"/search?"+urllib.parse.urlencode(q)


def nominatim_places(data):
    if not isinstance(data, list):
        raise ValueError("Nominatim 返回的不是结果列表")
    rows = {}
    for p in data:
        ident = f"{p.get('osm_type')}/{p.get('osm_id')}"
        lat, lon = geo.point(float(p["lat"]), float(p["lon"]))
        rows.setdefault(ident, {"name": p.get("name") or p["display_name"].split(",")[0],
                                "category": f"{p.get('category')}={p.get('type')}", "lat": round(lat, 6),
                                "lon": round(lon, 6), "region": p["display_name"], "source_id": ident,
                                "url": "https://www.openstreetmap.org/"+ident})
    return list(rows.values())


# Commands --------------------------------------------------------------------

def scope_of(a):
    box = sites.bbox_ok(a.bbox) if a.bbox else None
    near = None
    if a.near:
        geo.point(*a.near)
        if not 0 < a.km <= 200:
            raise ValueError("--km 取 0–200")
        near = (*a.near, a.km)
    if a.source in ("gaode", "baidu", "tianditu") and (box or near):
        raise ValueError("国内地图只按 --in 限定范围，--bbox 和 --near 用于 OSM")
    if a.source == "nominatim" and near:
        raise ValueError("Nominatim 用 --in 或 --bbox 限定范围")
    return box, near


def find(a, web):
    names = clean(a.names)
    box, near = scope_of(a)
    if not 1 <= a.limit <= 400:
        raise ValueError("--limit 取 1–400")
    match = a.match
    if a.kind and a.source != "osm":
        raise ValueError("--kind 是 OSM 标签，只用于 --source osm")
    if a.source == "osm" and match == "contains" and not (a.inside or box or near):
        raise ValueError("全球范围只能查完全相同的名字，查包含时加 --in、--bbox 或 --near")
    areas, total, notes = [], None, []
    if a.source == "osm":
        query = find_query(names, a.inside, box, near, match, a.kind, a.timeout, 400)
        if a.dry_run:
            return {"overpass": query, "endpoint": a.endpoint, "then": "再按坐标查一次所在行政区"}
        try:
            got = web.overpass(query)
        except ValueError as exc:
            if match == "contains" and not a.kind and "timed out" in str(exc):
                raise ValueError(f"按包含查太慢，加 --kind（如 amenity=school）或缩小范围。{exc}") from exc
            raise
        if a.inside:
            areas = units(got)
            if not areas:
                raise ValueError(f"OSM 里没有叫“{a.inside}”的行政区。换全称、当地文字或英文名，或改用 --bbox")
        mark = next(k for k, e in enumerate(got) if e.get("type") == "count")
        total = int(got[mark]["tags"]["total"])
        rows = osm_places(got[mark+1:], names)
        if total > 400:
            notes.append(f"共 {total} 个对象，只取回 400 个，请缩小范围")
        if len({u["name"] for u in areas}) < len(areas) or len(areas) > 1:
            notes.append("有多个行政区符合 --in，已全部查过，见 areas。可写成 省/市/区 或 relation/编号 指定")
    elif a.source == "nominatim":
        if not a.nominatim:
            raise ValueError("Nominatim 要用 --nominatim 指定服务地址，公共服务器有使用限制，见 references/places.md")
        urls = [nominatim_url(a.nominatim, n, a.inside, box) for n in names]
        if a.dry_run:
            return {"requests": urls}
        got = [web.get(u, "Nominatim") for u in urls]
        rows = nominatim_places([p for part in got for p in part])
        more = [n for n, part in zip(names, got) if len(part) >= 40]
        if more:
            notes.append(f"“{'”“'.join(more)}”取满了 40 个，这是一次的上限，后面可能还有，请缩小范围")
        if match == "exact":
            rows = [r for r in rows if r["name"] in names]
    else:
        if a.dry_run:
            return {"requests": [keyed_url(a.source, n, a.inside, "***", 0) for n in names]}
        rows, more = keyed_places(a.source, names, a.inside, match, a.limit, web)
        if more:
            notes.append(f"“{'”“'.join(more)}”取到最后一页仍是满的，后面可能还有。可加大 --limit（最多 400）或缩小范围")
    kept = rows[:a.limit]
    if len(rows) > len(kept):
        notes.append(f"另有 {len(rows)-len(kept)} 个没列出，可加大 --limit 或缩小范围")
    if a.source == "osm" and kept and not a.no_region:
        try:
            add_regions(kept, web, a.timeout)
        except ValueError as exc:
            notes.append(f"坐标已查到，所在行政区没查成。{exc}")
    if not rows:
        notes.append("没有查到。可试当地文字、英文名、旧名或简称，去掉 --kind，放宽范围，或用 links 打开网页地图查")
    if not rows and match == "exact":
        notes.append("只查了名字完全相同的。要找名字里含这几个字的，加 --match contains 和 --in，超时再加 --kind。"
                     "山和景区本身常没标，同名的路、村、车站、博物馆却在，也能定出位置")
    return {"query": names, "match": match, "source": a.source, "areas": areas, "total": len(rows),
            "count": len(kept), "places": kept, "notes": notes, "caution": CAUTION,
            "credit": SOURCES[a.source][2]}


def same(a, b):
    return all(abs(x-y) < 1e-4 for x, y in zip(a["bbox"], b["bbox"]))


def pick(found, name):
    """One relation. Levels covering the same ground, as in Paris, count as one, taken at its deepest."""
    groups = []
    for u in sorted(found, key=lambda u: -u["level"]):
        if not any(same(u, g) for g in groups):
            groups.append(u)
    if not groups:
        raise ValueError(f"OSM 里没有叫“{name}”的行政区。换全称、当地文字或英文名")
    if len(groups) > 1:
        lines = "；".join(f"{u['source_id']} {u['name']} 级别 {u['level']} 中心 {middle(u['bbox'])}" for u in groups[:12])
        raise ValueError(f"有 {len(groups)} 个行政区符合，请写成 省/市/区 或用编号指定。{lines}")
    return groups[0]


def official(name):
    """Names of the next level in the bundled Ministry of Civil Affairs table, when it has this place."""
    rows = lookup.load("cn_counties.csv")
    city = [r for r in rows if r["city"] == name]
    if city:
        return [n for r in city for n in r["counties"].split("、") if n != name]
    if name.endswith("省") or name.endswith("自治区"):
        return [r["city"] for r in rows if r["province"] == name]
    return []


def children(a, web):
    query = f"[out:json][timeout:{a.timeout}];"+area_query(a.area)+".p out ids bb;.p "+BRIEF
    if a.level is not None and not 3 <= a.level <= 11:
        raise ValueError("--level 取 3–11，是 OSM 的 admin_level")
    if a.dry_run:
        return {"overpass": query, "endpoint": a.endpoint, "then": "再按选中的行政区编号查下一级"}
    parent = pick(units(web.overpass(query)), a.area)
    if parent["level"] == 99:
        raise ValueError(f"{parent['source_id']} 没有行政级别，不能判断下一级")
    first = parent["level"]+1
    batches = [[a.level]] if a.level is not None else [range(k, min(k+3, 12)) for k in range(first, 12, 3)]
    rows = []
    for levels in batches:
        got = units(web.overpass(children_query(parent["source_id"].split("/")[1], list(levels), a.timeout)))
        rows = [u for u in got if u["source_id"] != parent["source_id"] and not same(u, parent)]
        if rows:
            break
    top = min((u["level"] for u in rows), default=None)
    rows.sort(key=lambda u: (u["level"], u["name"]))
    places = [{"name": u["name"], "name_zh": u["name_zh"], "name_en": u["name_en"],
               "category": f"admin_level={u['level']}", "lat": middle(u["bbox"])[0], "lon": middle(u["bbox"])[1],
               "region": parent["name"], "source_id": u["source_id"], "bbox": u["bbox"],
               "url": "https://www.openstreetmap.org/"+u["source_id"]} for u in rows]
    notes = [] if places else ["OSM 没有这个行政区的下一级边界"]
    if any(u["level"] > top for u in rows):
        notes.append("级别较深的几个不属于上面任何一个，由上级直接管辖，或是上一级还没画进 OSM")
    known = official(parent["name"]) if a.level is None else []
    result = {"query": a.area, "source": "osm", "parent": parent, "total": len(places), "count": len(places),
              "places": places}
    if known:
        names = {p["name"] for p in places}
        result["official"] = {"count": len(known), "missing_in_osm": [n for n in known if n not in names],
                              "only_in_osm": [p["name"] for p in places if p["name"] not in known],
                              "source": "随 Skill 自带的民政部区划表"}
    return {**result, "notes": notes, "caution": "坐标是范围框的中心，可能落在界外。bbox 顺序南 西 北 东。",
            "credit": overpass.COPYRIGHT}


def links(a):
    names = clean(a.names)
    out = []
    for n in names:
        full = f"{a.inside} {n}" if a.inside else n
        rows = (("高德地图", "https://uri.amap.com/search", {"keyword": n, "city": a.inside, "view": "map"}),
                ("百度地图", "https://api.map.baidu.com/place/search",
                 {"query": n, "region": a.inside or "全国", "output": "html", "src": "webapp.manual.lookup"}),
                ("OpenStreetMap", "https://www.openstreetmap.org/search", {"query": full}),
                ("Google 地图", "https://www.google.com/maps/search/", {"api": 1, "query": full}))
        out += [{"name": n, "map": m, "url": base+"?"+urllib.parse.urlencode({k: v for k, v in q.items() if v})}
                for m, base, q in rows]
    return {"query": names, "links": out,
            "caution": "网页上显示或复制的坐标，高德是 GCJ-02，百度是 BD-09，都要先换算，不能直接当 WGS84。"}


def table(rows):
    text = io.StringIO()
    w = csv.DictWriter(text, COLUMNS, extrasaction="ignore", lineterminator="\n")
    w.writeheader()
    for r in rows:
        w.writerow({**r, **dict(zip(("south", "west", "north", "east"), r.get("bbox") or ()))})
    return text.getvalue().rstrip("\n")


def render(result, how):
    if how == "json":
        return json.dumps(result, ensure_ascii=False, indent=1)
    if how == "csv":
        return table(result["places"])
    features = []
    for r in result["places"]:
        attributes = {k: v for k, v in r.items() if k not in ("lat", "lon", "bbox") and v != ""}
        f = overpass.feature("Point", [r["lon"], r["lat"]], attributes)
        if r.get("bbox"):
            s, w, n, e = r["bbox"]
            f["bbox"] = [w, s, e, n]
            attributes["bbox_swne"] = f"{s} {w} {n} {e}"
        features.append(f)
    if how == "kml":
        return overpass.as_kml(features, "地名查询", result["credit"])
    return json.dumps({"type": "FeatureCollection", "attribution": result["credit"], "features": features},
                      ensure_ascii=False, indent=1)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="command", required=True)
    f = sub.add_parser("find", help="名字转坐标，列出所有同名点")
    f.add_argument("names", nargs="+", metavar="名字", help="小区、学校、店铺、设施、村镇等。可给几个写法，符合任一个就算")
    f.add_argument("--in", dest="inside", metavar="行政区", help="如 福州、福建省/福州市/鼓楼区、Paris，或 relation/编号")
    f.add_argument("--bbox", type=float, nargs=4, metavar=("S", "W", "N", "E"), help="南 西 北 东，WGS84")
    f.add_argument("--near", type=float, nargs=2, metavar=("纬度", "经度"), help="只查这一点周围，配 --km")
    f.add_argument("--km", type=float, default=10, help="--near 的半径，默认 10 公里")
    f.add_argument("--match", choices=("exact", "contains"), default="exact",
                   help="默认名字完全相同。contains 找名字里含这几个字的，要有范围，整座城市再加 --kind")
    f.add_argument("--kind", metavar="标签", help="只要这类，OSM 标签如 amenity=school、place=village|hamlet、shop")
    f.add_argument("--source", choices=list(SOURCES), default="osm", help="默认 osm。gaode、baidu、tianditu 要自己的密钥")
    f.add_argument("--nominatim", metavar="地址", help="配 --source nominatim，填自建或获准使用的服务地址")
    f.add_argument("--limit", type=int, default=50, help="最多列出几个，默认 50")
    f.add_argument("--no-region", action="store_true", help="不查所在行政区，少一次请求")
    c = sub.add_parser("children", help="列出行政区的全部下一级，带范围框")
    c.add_argument("area", metavar="行政区", help="如 福州市、福建省/福州市、京都府，或 relation/编号")
    c.add_argument("--level", type=int, help="指定 OSM 的 admin_level，默认自动取下一级")
    k = sub.add_parser("links", help="生成可点开的网页地图搜索链接，不联网")
    k.add_argument("names", nargs="+", metavar="名字")
    k.add_argument("--in", dest="inside", metavar="城市", help="限定城市")
    for q in (f, c):
        q.add_argument("--endpoint", default=overpass.DEFAULT_URL, help=f"Overpass 地址，亚洲备用 {overpass.ASIA_URL}")
        q.add_argument("--timeout", type=int, default=40, help="超时秒数，默认 40")
        q.add_argument("--max-mb", type=int, default=4, help="单次响应上限 MiB，默认 4")
        q.add_argument("--cache", type=Path, default=Path(tempfile.gettempdir())/"geolocate-places")
        q.add_argument("--offline", action="store_true", help="只用缓存")
        q.add_argument("--dry-run", action="store_true", help="只显示要发出的请求，不联网")
        q.add_argument("--format", choices=("json", "csv", "geojson", "kml"), default="json",
                       help="csv 可直接给 scan.py、sites.py 的 --sites 和 layout.py 的 --places")
        q.add_argument("-o", "--output", help="另存到新文件，默认标准输出")
    a = p.parse_args()
    try:
        if a.command == "links":
            print(json.dumps(links(a), ensure_ascii=False, indent=1))
            return
        if not 1 <= a.max_mb <= 64 or not 1 <= a.timeout <= 300:
            raise ValueError("--max-mb 取 1–64，--timeout 取 1–300")
        if a.output not in (None, "-") and Path(a.output).exists():
            raise ValueError(f"输出文件已存在，请选择新路径 {a.output}")
        web = Web(a)
        result = (find if a.command == "find" else children)(a, web)
        if a.dry_run:
            print(json.dumps(result, ensure_ascii=False, indent=1))
            return
        if a.format != "json" or a.output not in (None, "-"):
            print("；".join([f"{result['count']} 个地点"]+result["notes"]), file=sys.stderr)
        overpass.write(render(result, a.format), a.output)
    except (ValueError, OSError, KeyError, TypeError) as exc:
        p.error(str(exc))


if __name__ == "__main__":
    main()
