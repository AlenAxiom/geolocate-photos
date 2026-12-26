#!/usr/bin/env python3
"""列出附近的开放街景和拍摄年月，取指定朝向的画面，在本机按与照片的相似程度排序并拼页。"""
import argparse
import csv
import gzip
import hashlib
import io
import json
import math as m
import os
import re
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from datetime import datetime, timezone
from http.client import HTTPException
from importlib import import_module
from pathlib import Path

import geo
import horizon
import sites
from layout import save
from maptiles import gcj
from overpass import as_kml, feature
from terrain import optional

PANORAMAX = "https://api.panoramax.xyz/api"
MAPILLARY = "https://graph.mapillary.com/images"
FIELDS = ("id,captured_at,compass_angle,computed_compass_angle,geometry,computed_geometry,is_pano,"
          "sequence,creator,width,height,thumb_256_url,thumb_1024_url,thumb_2048_url,thumb_original_url")
AGENT = "StreetviewLookup/1.0 (interactive, low volume)"
IMAGES = (".jpg", ".jpeg", ".png", ".webp", ".tif", ".tiff", ".bmp")
LIMIT = 48 << 20
RATIO, FAINT, CLEAR = .8, 2., 8.  # Descriptor ratio, then score levels. Unrelated pairs peaked at 1.5.
CAUTION = ("名次只用来安排先看哪张。分数低不等于地点错，季节、年份、车道、朝向和遮挡不同都会让匹配变少，"
           "不能当排除依据。分数高也要对照固定的楼、墙和窗确认。")
SOURCES = {
    "panoramax": {"mode": "可取图", "key": None, "license": "每张图自带，多为 Licence Ouverte 2.0 或 CC BY-SA 4.0",
                  "coverage": "法国最密，欧洲其他地区和别处零散"},
    "mapillary": {"mode": "可取图", "key": "MAPILLARY_TOKEN", "license": "CC BY-SA 4.0",
                  "coverage": "全球众包，中国大陆很少"},
    "google": {"mode": "只给链接", "key": None, "reason": "条款禁止批量下载街景图、缓存和离开服务使用",
               "coverage": "全球，中国大陆几乎没有"},
    "baidu": {"mode": "只给链接", "key": None, "reason": "条款禁止下载、截图、存储和缓存图片", "coverage": "中国大陆城市"},
    "tencent": {"mode": "只给链接", "key": None, "reason": "现行文档没有街景取图接口，条款禁止抓取",
                "coverage": "中国大陆部分城市，影像较旧"},
    "amap": {"mode": "只给链接", "key": None, "reason": "没有街景取图接口，条款禁止存储、缓存和抓取", "coverage": "中国大陆"},
    "kartaview": {"mode": "只给链接", "key": None, "reason": "图片为 CC BY-SA 4.0，但没能核到接口的使用条款", "coverage": "全球零散"},
}


# Network

class Web:
    """Cached, paced downloads that stop at a byte budget."""

    def __init__(self, cache, timeout=30, pause=1., max_mb=20, offline=False, refresh=False):
        if not 0 < timeout <= 300 or not 0 <= pause <= 60 or not 0 < max_mb <= 2000:
            raise ValueError("--timeout 为 (0,300]，--pause 为 0–60，--max-mb 为 (0,2000]")
        self.cache, self.timeout, self.pause, self.offline, self.refresh = cache, timeout, pause, offline, refresh
        self.budget, self.bytes, self.requests, self.last, self.closed = max_mb*1e6, 0, 0, None, {}

    def get(self, url, key, headers=None, pause=None):
        path = self.cache/key
        if path.is_file() and not self.refresh:
            return path.read_bytes()
        if self.offline:
            raise ValueError(f"--offline 缺少缓存 {path}")
        if self.bytes >= self.budget:
            raise Spent(f"已下载 {self.bytes/1e6:.1f} MB，达到 --max-mb。已取的在缓存里，调大后重跑会接着取")
        host = urllib.parse.urlsplit(url)
        if host.scheme != "https" or not host.hostname:
            raise ValueError("只接受 HTTPS 地址")
        if host.hostname in self.closed:
            raise Refused(self.closed[host.hostname])
        # Pictures may follow each other faster than queries, unless a longer pause was asked for.
        wait = (self.pause if pause is None or self.pause > 1 else min(pause, self.pause))-(time.monotonic()-self.last if self.last else 1e9)
        if wait > 0:
            time.sleep(wait)
        contact = os.environ.get("STREETVIEW_CONTACT", "").strip()
        agent = AGENT if not contact else f"{AGENT} {contact}"
        req = urllib.request.Request(url, headers={"User-Agent": agent, "Accept-Encoding": "gzip"})
        for name, value in (headers or {}).items():
            req.add_unredirected_header(name, value)  # A redirect must not carry the token elsewhere.
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as stream:
                data = self.body(stream)
                packed = stream.headers.get("Content-Encoding") == "gzip"
        except urllib.error.HTTPError as exc:
            detail = exc.read(600)
            self.bytes += len(detail)
            detail = " ".join(detail.decode("utf-8", "replace").split())[:200]
            problem = f"{host.hostname} HTTP {exc.code}。{detail}"
            if exc.code in (401, 403, 407, 451):
                problem = self.closed[host.hostname] = f"{host.hostname} 拒绝访问（HTTP {exc.code}），检查密钥或停用该来源。{detail}"
            if exc.code == 429:
                after = str((exc.headers or {}).get("Retry-After") or "")
                wait = f"请在 {after} 秒后" if after.isdigit() else "请过一阵"
                problem = self.closed[host.hostname] = f"{host.hostname} 限流（HTTP 429），{wait}再试，已取的在缓存里"
            raise (Refused if host.hostname in self.closed else ValueError)(problem) from exc
        except (OSError, HTTPException) as exc:
            raise ValueError(f"连接 {host.hostname} 失败（{type(exc).__name__}），可稍后重试，已取的在缓存里") from exc
        finally:
            self.last = time.monotonic()
            self.requests += 1
        if packed:
            try:
                with gzip.GzipFile(fileobj=io.BytesIO(data)) as f:
                    data = f.read(4*LIMIT+1)
            except (OSError, EOFError, zlib.error) as exc:
                raise ValueError(f"{host.hostname} 的响应不完整，可稍后重试") from exc
            if len(data) > 4*LIMIT:
                raise ValueError("解压后超过上限")
        starts = {".json": (b"{", b"["), ".jpg": (b"\xff\xd8", b"\x89PNG", b"RIFF", b"GIF8", b"II*", b"MM\0*")}.get(path.suffix, ())
        if starts and not data.lstrip().startswith(starts):
            # A page in place of the data. Kept out of the cache, or every later run would find it there.
            if VERIFY.search(data[:20000].decode("utf-8", "replace")):
                self.closed[host.hostname] = f"{host.hostname} 要求验证或拒绝访问，已停下，不要绕过"
                raise Refused(self.closed[host.hostname])
            raise ValueError(f"{host.hostname} 返回的不是{'预期的 JSON' if path.suffix == '.json' else '图片'}")
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
            f.write(data)
        os.replace(f.name, path)
        return data

    def body(self, stream):
        """Read no further than the budget allows, and count what came even when the line breaks."""
        room = int(self.budget-self.bytes)
        size = str(stream.headers.get("Content-Length") or "")
        data = bytearray()
        if room > 0 and (not size.isdigit() or int(size) <= room):
            while len(data) <= LIMIT and (block := stream.read(min(1 << 16, room-len(data), LIMIT+1-len(data)))):
                data += block
                self.bytes += len(block)
                if len(data) >= room and (not size.isdigit() or len(data) < int(size)):
                    break  # Perhaps complete, but finding out would cost more than allowed.
            else:
                if len(data) > LIMIT:
                    raise ValueError("响应超过 48 MiB")
                if size.isdigit() and len(data) < int(size):
                    raise ValueError("响应中途断开，可稍后重试，已取的在缓存里")
                return bytes(data)
        raise Spent(f"已下载 {self.bytes/1e6:.1f} MB，下一项会超过 --max-mb。已取的在缓存里，调大后重跑会接着取")

    def usage(self):
        return {"requests": self.requests, "downloaded_mb": round(self.bytes/1e6, 3)}


class Spent(ValueError):
    """The byte budget is used up."""


class Refused(ValueError):
    """The service said no or wants a check. Nothing more is asked of it, and never worked around."""


VERIFY = re.compile(r"captcha|verify (?:that )?you are|are you (?:a )?(?:human|robot)|not a robot|access denied|forbidden|"
                    r"too many requests|rate limit|unusual traffic|验证码|人机验证|安全验证|访问被拒|禁止访问|访问过于频繁", re.I)


# Where to look

def targets(a):
    """Named WGS84 positions from --point, --sites or --route."""
    if a.point:
        found = [{"name": f"point/{i}", "lat": lat, "lon": lon}
                 for i, (lat, lon) in enumerate((geo.point(*p) for p in a.point), 1)]
    elif a.sites:
        found = [{"name": s.name or s.source_id, "lat": s.lat, "lon": s.lon} for s in sites.csv_sites(a.sites)]
    else:
        found = [{"name": f"{s.name or s.source_id}@{s.along_m:.0f}m" if s.along_m is not None else s.name or s.source_id,
                  "lat": s.lat, "lon": s.lon} for s in sites.feature_sites(a.route, a.spacing_m, [0])]
    if not found:
        raise ValueError("没有可查的位置")
    if any(abs(t["lat"]) > 85 for t in found):
        raise ValueError("纬度需在 ±85° 之内")
    return found


def boxes(found, radius, side=400):
    """Merge neighbouring targets, so that a route needs few requests. Longitudes may run past 180."""
    result = []
    for t in found:
        dy = m.degrees(radius/geo.R)
        dx = dy/m.cos(m.radians(t["lat"]))
        if result:
            s, w, n, e = result[-1]
            lon = t["lon"]+360*round(((w+e)/2-t["lon"])/360)
            s, w, n, e = min(s, t["lat"]-dy), min(w, lon-dx), max(n, t["lat"]+dy), max(e, lon+dx)
            size = max(side, 2.01*radius)
            if m.radians(n-s)*geo.R <= size and m.radians(e-w)*geo.R*m.cos(m.radians(t["lat"])) <= size:
                result[-1] = s, w, n, e
                continue
        result.append((t["lat"]-dy, t["lon"]-dx, t["lat"]+dy, t["lon"]+dx))
    split = []
    for s, w, n, e in result:
        if w < -180:
            split += [(s, w+360, n, 180.), (s, -180., n, e)]
        elif e > 180:
            split += [(s, w, n, 180.), (s, -180., n, e-360)]
        else:
            split.append((s, w, n, e))
    return split


def spans(years):
    """Consecutive years become one interval, padded by a day for time zones."""
    if not years:
        return [None]
    runs = []
    for y in sorted(set(years)):
        if not 1850 <= y <= 2100:
            raise ValueError("--years 需要四位年份")
        if runs and y == runs[-1][1]+1:
            runs[-1][1] = y
        else:
            runs.append([y, y])
    return [(f"{a-1}-12-31T00:00:00Z", f"{b+1}-01-01T23:59:59Z") for a, b in runs]


def queries(source, box, years, limit, endpoint):
    s, w, n, e = box
    for span in spans(years):
        q = {"bbox": f"{w:.6f},{s:.6f},{e:.6f},{n:.6f}", "limit": limit}
        if source == "panoramax":
            if span:
                q["datetime"] = "/".join(span)
            yield f"{endpoint.rstrip('/')}/search?"+urllib.parse.urlencode(q, safe=",/:")
        else:
            q["fields"] = FIELDS
            if span:
                q["start_captured_at"], q["end_captured_at"] = span
            yield MAPILLARY+"?"+urllib.parse.urlencode(q, safe=",/:")


def number(v, low=-m.inf, high=m.inf):
    ok = isinstance(v, (int, float)) and not isinstance(v, bool) and m.isfinite(v) and low <= v <= high
    return float(v) if ok else None


def panoramax_item(f):
    p, links = f["properties"], f.get("links") or []
    lon, lat = f["geometry"]["coordinates"][:2]
    lens = p.get("pers:interior_orientation") or {}
    fov = number(lens.get("field_of_view"), 1, 360)
    size = lens.get("sensor_array_dimensions") or [None, None]
    licence = next((x for x in links if x.get("rel") == "license"), {})
    producers = [x["name"] for x in f.get("providers") or [] if "producer" in (x.get("roles") or []) and x.get("name")]
    matrix = next(iter((p.get("tiles:tile_matrix_sets") or {}).values()), {}).get("tileMatrix") or []
    template = ((f.get("asset_templates") or {}).get("tiles") or {}).get("href")
    assets = {k: v["href"] for k, v in (f.get("assets") or {}).items() if k in ("thumb", "sd", "hd") and v.get("href")}
    tiles = None
    if matrix and template:
        t = matrix[-1]
        tiles = {"template": template, "columns": int(t["matrixWidth"]), "rows": int(t["matrixHeight"]),
                 "width": int(t["tileWidth"]), "height": int(t["tileHeight"])}
    return {"id": str(f["id"]), "source": "panoramax", "lat": lat, "lon": lon,
            "date": str(p.get("datetimetz") or p.get("datetime") or "")[:10] or None,
            "heading": number(p.get("view:azimuth"), 0, 360), "pano": fov == 360,
            "fov": fov, "pitch": number(p.get("pers:pitch"), -90, 90), "roll": number(p.get("pers:roll"), -180, 180),
            "size": size, "accuracy_m": number(p.get("quality:horizontal_accuracy"), 0),
            "sequence": str(f.get("collection") or ""), "credit": ", ".join(dict.fromkeys(producers)) or "Panoramax",
            "license": p.get("license"), "license_url": licence.get("href"),
            "page": f"https://api.panoramax.xyz/?focus=pic&pic={f['id']}", "assets": assets, "tiles": tiles}


def mapillary_item(f):
    lon, lat = (f.get("computed_geometry") or f["geometry"])["coordinates"][:2]
    stamp = datetime.fromtimestamp(f["captured_at"]/1000, timezone.utc)
    name = (f.get("creator") or {}).get("username")
    heading = number(f.get("computed_compass_angle"))
    heading = number(f.get("compass_angle")) if heading is None else heading
    pano = bool(f.get("is_pano"))
    assets = {k: f[v] for k, v in (("thumb", "thumb_1024_url"), ("sd", "thumb_2048_url"), ("hd", "thumb_original_url")) if f.get(v)}
    return {"id": str(f["id"]), "source": "mapillary", "lat": lat, "lon": lon, "date": stamp.date().isoformat(),
            "heading": None if heading is None else heading % 360, "pano": pano, "fov": 360. if pano else None,
            "pitch": None, "roll": None, "size": [f.get("width"), f.get("height")], "accuracy_m": None,
            "sequence": str(f.get("sequence") or ""), "credit": f"{name} / Mapillary" if name else "Mapillary",
            "license": "CC-BY-SA-4.0", "license_url": "https://creativecommons.org/licenses/by-sa/4.0/",
            "page": f"https://www.mapillary.com/app/?pKey={f['id']}", "assets": assets, "tiles": None}


def keep(p, years, months):
    if not years and not months:
        return True
    date = p["date"] or ""
    return (bool(re.match(r"\d{4}-\d\d", date)) and (not years or int(date[:4]) in years)
            and (not months or int(date[5:7]) in months))


def thin(rows, step):
    """Within one drive, drop frames closer than step to one already kept."""
    kept = {}
    for p in rows:
        near = kept.setdefault((p["source"], p["sequence"], p["date"]), [])
        if step <= 0 or all(geo.distance((p["lat"], p["lon"]), q) >= step for q in near):
            near.append((p["lat"], p["lon"]))
            yield p


def list_points(a, web):
    found = targets(a)
    if not 1 <= a.radius_m <= 1000 or not 1 <= a.limit <= 1000 or a.step_m < 0:
        raise ValueError("--radius-m 为 1–1000，--limit 为 1–1000，--step-m 不小于 0")
    if any(not 1 <= x <= 12 for x in a.months or []):
        raise ValueError("--months 为 1–12")
    headers = {}
    if a.source == "mapillary":
        token = os.environ.get("MAPILLARY_TOKEN", "").strip()
        if not token and not (a.dry_run or a.offline):
            raise ValueError("Mapillary 需要先自行申请免费密钥，再设环境变量 MAPILLARY_TOKEN。没有密钥可用 --source panoramax 或 links")
        headers = {"Authorization": f"OAuth {token}"}
    urls = [(box, url) for box in boxes(found, a.radius_m)
            for url in queries(a.source, box, a.years, a.limit, a.endpoint)]
    if a.dry_run:
        return {"dry_run": True, "sites": len(found), "requests": len(urls), "urls": [u for _, u in urls]}
    if len(urls) > a.max_requests:
        raise ValueError(f"需要 {len(urls)} 次查询，超过 --max-requests {a.max_requests}。"
                         "请缩短路线、分批或减少候选。平台要求不要用网格扫大片区域")
    rows, crowded = {}, []
    for box, url in urls:
        raw = web.get(url, f"{a.source}/list/{hashlib.sha256(url.encode()).hexdigest()[:32]}.json", headers)
        try:
            data = json.loads(raw)
            items = data["features"] if a.source == "panoramax" else data["data"]
        except (ValueError, KeyError, TypeError) as exc:
            raise ValueError(f"{a.source} 返回的不是预期的 JSON，请检查 --endpoint 或稍后再试") from exc
        if len(items) >= a.limit:
            crowded.append([round(x, 6) for x in box])
        for f in items:
            try:
                p = (panoramax_item if a.source == "panoramax" else mapillary_item)(f)
                here = geo.point(p["lat"], p["lon"])
            except (KeyError, TypeError, ValueError, IndexError):
                continue
            near = min(found, key=lambda t: geo.distance(here, (t["lat"], t["lon"])))
            p["site"], p["distance_m"] = near["name"], round(geo.distance(here, (near["lat"], near["lon"])), 1)
            if p["distance_m"] <= a.radius_m and keep(p, a.years, a.months):
                rows[p["id"]] = p
    points = list(thin(sorted(rows.values(), key=lambda p: (p["distance_m"], p["id"])), a.step_m))
    months = {}
    for p in points:
        months[(p["date"] or "未知")[:7]] = months.get((p["date"] or "未知")[:7], 0)+1
    return {"source": a.source, "sites": len(found), "count": len(points), "by_month": dict(sorted(months.items())),
            "truncated_boxes": crowded, **web.usage(), "points": points,
            "note": ("有查询碰到 --limit 上限，只拿到离框中心最近的一批，可加 --years 分批或调大 --limit。" if crowded else "")
            + "没有结果只说明这个来源没有，其他平台用 links 生成链接手动看。"}


def geojson(result):
    rows = []
    for p in result["points"]:
        keys = ("id", "source", "date", "heading", "pano", "fov", "credit", "license", "page", "site", "distance_m")
        rows.append(feature("Point", [p["lon"], p["lat"]], dict({"name": f"{p['date']} {p['source']}"}, **{k: p[k] for k in keys})))
    return rows


def links(lat, lon, heading=None, pitch=0, fov=75, years=None):
    """Documented map URLs only. Nothing is fetched."""
    here = f"{lat:.6f},{lon:.6f}"
    when = "拍摄年份要在页面里手动选" + (f"，想看 {'、'.join(map(str, sorted(years)))} 年" if years else "")
    aim = "" if heading is None else f"，把画面转到真方位 {heading:.0f}°"
    google = {"api": 1, "map_action": "pano", "viewpoint": here, "pitch": f"{pitch:g}", "fov": f"{min(100, max(10, fov)):g}"}
    if heading is not None:
        google["heading"] = f"{geo.angle(heading):g}"
    quote = urllib.parse.urlencode
    dates = {"date_from": f"{min(years)}-01-01", "date_to": f"{max(years)}-12-31"} if years else {}
    rows = [
        ("google", "https://www.google.com/maps/@?"+quote(google, safe=","), f"自动跳到最近的全景，{when}（查看更多日期）"),
        ("panoramax", "https://api.panoramax.xyz/?"+quote(dict(dates, focus="map", map=f"18/{lat:.6f}/{lon:.6f}"), safe="/"),
         ("年份已带上，" if years else "")+"点圆点看图"+aim),
        ("mapillary", "https://www.mapillary.com/app/?"+quote({"lat": f"{lat:.6f}", "lng": f"{lon:.6f}", "z": 17}), when+aim),
        ("kartaview", f"https://kartaview.org/map/@{here},18z", when+aim)]
    try:
        gcj(lat, lon)
    except ValueError:
        return [{"source": s, "url": u, "note": n} for s, u, n in rows]
    text = {"title": "候选", "content": "候选"}
    rows += [
        ("baidu", "https://api.map.baidu.com/marker?"+quote(dict(text, location=here, coord_type="wgs84", output="html",
         src="webapp.streetview.lookup"), safe=","), f"打开的是标注点，再点“全景”，{when}（时光机）{aim}"),
        ("tencent", "https://apis.map.qq.com/uri/v1/marker?"+quote({"marker": f"coord:{here};title:候选", "coord_type": 1,
         "referer": "streetview-lookup"}, safe=",:;"), f"打开的是标注点，有街景的城市再点“街景”，{when}{aim}"),
        ("amap", "https://uri.amap.com/marker?"+quote({"position": f"{lon:.6f},{lat:.6f}", "name": "候选", "coordinate": "wgs84"},
         safe=","), "打开的是标注点，看附近商户实拍。没有历史街景")]
    return [{"source": s, "url": u, "note": n} for s, u, n in rows]


# Panoramas

def cv():
    try:
        return import_module("cv2")
    except (ImportError, OSError) as exc:
        raise ValueError(f"无法加载 cv2，当前解释器是 {sys.executable}。在虚拟环境里装 opencv-python-headless，步骤见 references/setup.md。"
                         f"列点和生成链接不需要它。{exc}") from exc


def turned(np, axis, degrees):
    """Rotation matrix in right, forward, up axes. Right-handed about the given axis."""
    c, s = m.cos(m.radians(degrees)), m.sin(m.radians(degrees))
    return np.array({"x": [[1, 0, 0], [0, c, -s], [0, s, c]], "y": [[c, 0, s], [0, 1, 0], [-s, 0, c]],
                     "z": [[c, -s, 0], [s, c, 0], [0, 0, 1]]}[axis])


def sphere(np, columns, rows, focal, width, height, heading, pitch, camera):
    """Longitude and latitude in the panorama, in radians, for pixel centres of a level pinhole view."""
    x, y = np.meshgrid(np.asarray(columns, float)+.5-width/2, np.asarray(rows, float)+.5-height/2)
    ray = np.stack([x, np.full_like(x, focal), -y], axis=-1)
    ray /= np.linalg.norm(ray, axis=-1, keepdims=True)
    pano_heading, pano_pitch, pano_roll = camera
    # A compass heading turns clockwise, hence the minus. Up is positive pitch, right side down is positive roll.
    world = turned(np, "z", pano_heading-heading) @ turned(np, "x", pitch)
    body = turned(np, "x", pano_pitch) @ turned(np, "y", pano_roll)
    ray = ray @ (body.T @ world).T
    return np.arctan2(ray[..., 0], ray[..., 1]), np.arcsin(np.clip(ray[..., 2], -1, 1))


def shape(fov, aspect, full_width, width=None):
    """Focal length and size that keep the panorama's own resolution, then the size asked for."""
    if not 10 <= fov <= 130 or not .3 <= aspect <= 4:
        raise ValueError("--fov 为 10–130，--aspect 为 0.3–4")
    if width is not None and not 64 <= width <= 6000:
        raise ValueError("--width 为 64–6000")
    native = 2*m.tan(m.radians(fov/2))*full_width/(2*m.pi)
    w = max(64, min(6000, round(max(native, width or 0))))
    out = (width or w, max(16, round((width or w)/aspect)))
    return w, max(16, round(w/aspect)), geo.focal_px(w, fov), out


def perspective(image, heading, fov=75, pitch=0, width=None, aspect=4/3, camera=(0, 0, 0), full=None, origin=(0, 0)):
    """Cut a level pinhole view from an equirectangular image whose centre column looks along camera[0].

    full and origin place a partial image, such as a few tiles, on the whole sphere.
    """
    np, cv2 = optional("numpy"), cv()
    if not -90 <= pitch <= 90:
        raise ValueError("--pitch 为 -90 到 90，向上为正")
    high, wide = image.shape[:2]
    full_w, full_h = full or (wide, high)
    if not 1.98 <= full_w/full_h <= 2.02:
        raise ValueError(f"全景应为 2:1 的等距柱状图，这张是 {full_w}×{full_h}。只拍了一圈的条幅先补成 2:1")
    w, h, focal, out = shape(fov, aspect, full_w, width)
    lon, lat = sphere(np, range(w), range(h), focal, w, h, heading, pitch, camera)
    u = ((lon/(2*m.pi)+.5)*full_w-origin[0]) % full_w-.5
    v = np.clip((.5-lat/m.pi)*full_h-.5-origin[1], 0, high-1)
    edge = cv2.BORDER_WRAP if wide == full_w else cv2.BORDER_REPLICATE
    view = cv2.remap(image, u.astype(np.float32), v.astype(np.float32), cv2.INTER_LINEAR, borderMode=edge)
    return view if out == (w, h) else cv2.resize(view, out, interpolation=cv2.INTER_AREA)


def tile_span(np, tiles, heading, fov, pitch, aspect, camera):
    """First column, column count, first row, row count of the tiles a view touches."""
    full_w = tiles["columns"]*tiles["width"]
    w, h, focal, _ = shape(fov, aspect, full_w)
    lon, lat = sphere(np, np.linspace(0, w-1, 60), np.linspace(0, h-1, 60), focal, w, h, heading, pitch, camera)
    cols = np.unique(((lon/(2*m.pi)+.5)*tiles["columns"]).astype(int) % tiles["columns"]).tolist()
    rows = np.clip((.5-lat/m.pi)*tiles["rows"], 0, tiles["rows"]-1).astype(int)
    # Start after the widest empty gap, so a view across the seam stays in one piece.
    gaps = [((b-a) % tiles["columns"] or tiles["columns"], b) for a, b in zip([cols[-1], *cols], cols)]
    gap, first = max(gaps)
    return first, tiles["columns"]-gap+1, int(rows.min()), int(rows.max()-rows.min()+1)


def read(path_or_bytes, name="图片"):
    np, cv2 = optional("numpy"), cv()
    data = path_or_bytes if isinstance(path_or_bytes, bytes) else Path(path_or_bytes).read_bytes()
    image = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR) if data else None
    if image is None:
        raise ValueError(f"{name} 不是可读的图片，HEIC 等格式请先转成 JPEG")
    return image


def encode(image, path):
    ok, data = cv().imencode(path.suffix or ".jpg", image)
    if not ok:
        raise ValueError(f"无法写出 {path.suffix}")
    save(path, lambda f: f.write(data.tobytes()))


# Fetching views

def choose(points, count):
    """Nearest first, taking turns between sites and drives so one drive cannot fill the page."""
    drives = {}
    for p in sorted(points, key=lambda p: (p.get("distance_m") or 0, p["id"])):
        drives.setdefault((p.get("site"), p.get("sequence")), []).append(p)
    turn, ranked = {}, []
    for (site, _), rows in drives.items():
        turn[site] = turn.get(site, 0)+1
        ranked += [(depth, turn[site], p.get("distance_m") or 0, p["id"], p) for depth, p in enumerate(rows)]
    return [r[-1] for r in sorted(ranked, key=lambda r: r[:-1])][:count]


def directions(p, a):
    """True bearings to cut. A panorama without a known heading can only be cut all round."""
    here = p["lat"], p["lon"]
    if p["pano"] and p["heading"] is None:
        return [360*i/a.around for i in range(a.around)]
    if a.look_at:
        goal = geo.point(*a.look_at)
        if geo.distance(here, goal) < 1:
            return []
        return [geo.bearing(here, goal)]
    if a.heading:
        return [geo.angle(h) for h in a.heading]
    start = p["heading"] or 0
    return [(start+360*i/a.around) % 360 for i in range(a.around)]


def panorama_view(web, p, heading, a):
    camera = (p["heading"] or 0, 0 if a.keep_tilt else p["pitch"] or 0, 0 if a.keep_tilt else p["roll"] or 0)
    tiles = p.get("tiles")
    if a.quality != "hd" or not tiles:
        kind = a.quality if a.quality in p["assets"] else "sd"
        image = read(image_bytes(web, p, kind))
        return perspective(image, heading, a.fov, a.pitch, a.width, a.aspect, camera), kind
    np = optional("numpy")
    first, columns, top, rows = tile_span(np, tiles, heading, a.fov, a.pitch, a.aspect, camera)
    tw, th = tiles["width"], tiles["height"]
    canvas = np.zeros((rows*th, columns*tw, 3), np.uint8)
    for i in range(columns):
        for j in range(rows):
            x, y = (first+i) % tiles["columns"], top+j
            url = tiles["template"].replace("{TileCol}", str(x)).replace("{TileRow}", str(y))
            tile = read(web.get(url, f"{p['source']}/{safe(p['id'])}/{x}_{y}.jpg", pause=.1), "全景切片")
            if tile.shape[:2] != (th, tw):
                raise ValueError("全景切片尺寸与说明不符")
            canvas[j*th:(j+1)*th, i*tw:(i+1)*tw] = tile
    return perspective(canvas, heading, a.fov, a.pitch, a.width, a.aspect, camera,
                       (tiles["columns"]*tw, tiles["rows"]*th), (first*tw, top*th)), "hd"


def safe(text):
    return re.sub(r"[^0-9A-Za-z_-]", "_", str(text))[:80]


def image_bytes(web, p, kind):
    # Mapillary addresses expire, so the cache is keyed by picture, not address.
    return web.get(p["assets"][kind], f"{p['source']}/{safe(p['id'])}/{kind}.jpg", pause=.2)


def fetch(a, web):
    data = json.loads(a.points.read_text(encoding="utf-8"))
    points = [p for p in data["points"] if keep(p, a.years, a.months)]
    if a.ids:
        points = [p for p in points if any(p["id"].startswith(i) for i in a.ids)]
    if not 1 <= a.max_images <= 400 or not 1 <= a.around <= 12:
        raise ValueError("--max-images 为 1–400，--around 为 1–12")
    shape(a.fov, a.aspect, 2048, a.width)
    jobs, away = [], 0
    for p in points:
        wanted = directions(p, a)
        if p["pano"] and a.quality != "thumb":
            goals = wanted
        elif not a.look_at and not a.heading:
            goals = [p["heading"]]  # A fixed frame has only its own direction.
        else:
            goals = [p["heading"]] if p["heading"] is not None and any(
                abs(geo.delta(h, p["heading"])) <= a.tolerance for h in wanted) else []
        away += not goals
        if goals and p["assets"]:
            jobs.append((p, goals))
    allowed = {p["id"] for p in choose([p for p, _ in jobs], a.max_images)}
    jobs = [(p, goals) for p, goals in jobs if p["id"] in allowed]
    typical = {"thumb": .035, "sd": .35, "hd": 1.5}[a.quality]
    if a.dry_run:
        return {"dry_run": True, "pictures": len(jobs), "skipped_other_direction": away,
                "estimated_mb": round(typical*len(jobs), 1),
                "urls": [p["assets"].get(a.quality) or next(iter(p["assets"].values())) for p, _ in jobs]}
    if not jobs:
        raise ValueError(f"没有符合条件的街景点，朝向不合的有 {away} 个。可放宽 --years、--tolerance，或先用 list 扩大半径")
    cv()
    if a.out.exists():
        raise ValueError(f"输出目录已存在 {a.out}")
    a.out.mkdir(parents=True)
    views, failed, stopped = [], [], None
    for p, goals in jobs:
        try:
            for goal in goals:
                if p["pano"] and a.quality != "thumb":
                    raw = None
                    image, kind = panorama_view(web, p, goal, a)
                    fov, pitch = a.fov, a.pitch
                else:
                    kind = a.quality if a.quality in p["assets"] else next(iter(p["assets"]))
                    # The small picture of a panorama is its forward 90 by 54 degrees, left as it is.
                    raw, fov, pitch = image_bytes(web, p, kind), None if p["pano"] else p["fov"], p["pitch"]
                    image = read(raw)
                    if a.width and image.shape[1] > a.width:
                        high = round(image.shape[0]*a.width/image.shape[1])
                        image, raw = cv().resize(image, (a.width, high), interpolation=cv().INTER_AREA), None
                known = goal if p["heading"] is not None else None
                turn = "x" if goal is None else f"{goal:03.0f}"
                name = f"{len(views)+1:03d}_{p['date'] or 'nodate'}_{safe(p['id'])[:8]}_{turn}.jpg"
                if raw is None:
                    encode(image, a.out/name)
                else:
                    save(a.out/name, lambda f: f.write(raw))  # Pressing a JPEG again moves the scores.
                views.append(dict({k: p.get(k) for k in ("id", "source", "lat", "lon", "date", "sequence", "site", "distance_m",
                                                         "credit", "license", "license_url", "page")},
                                  file=name, heading=None if known is None else round(known, 1), pitch=pitch, fov=fov,
                                  cut_from_pano=p["pano"], quality=kind, size=[image.shape[1], image.shape[0]]))
        except (Spent, Refused) as exc:
            stopped = str(exc)
            break
        except (ValueError, KeyError) as exc:
            failed.append({"id": p["id"], "error": str(exc)})
    if not views:
        a.out.rmdir()
        raise ValueError("一张也没取到。"+(stopped or "；".join(sorted({f["error"] for f in failed})[:3])))
    text = json.dumps({"views": views}, ensure_ascii=False, indent=1)
    save(a.out/"views.json", lambda f: f.write(text.encode()))
    return {"out": str(a.out), "views": len(views), "skipped_other_direction": away, "failed": failed, "stopped": stopped,
            **web.usage(), "note": "views.json 记着每张的坐标、朝向、年月、作者和许可。公开使用时要署名，裁过的要注明。"}


# Comparing on this machine

def mask(np, size, scale, regions, excluded):
    high, wide = size
    keep_px = np.zeros((high, wide), bool) if regions else np.ones((high, wide), bool)
    for boxes_, value in ((regions, True), (excluded, False)):
        for x, y, w, h in boxes_ or []:
            if w <= 0 or h <= 0 or x < 0 or y < 0 or (x+w)*scale > wide+2 or (y+h)*scale > high+2:
                raise ValueError(f"区域 {x:g} {y:g} {w:g} {h:g} 超出照片，顺序为左上角 X Y 和宽、高，用原图像素")
            keep_px[round(y*scale):round((y+h)*scale), round(x*scale):round((x+w)*scale)] = value
    return keep_px


def features(image, side, regions=None, excluded=None):
    """SIFT points and square-rooted descriptors. Points come back in the pixels of the image given."""
    np, cv2 = optional("numpy"), cv()
    scale = min(1., side/max(image.shape[:2]))
    small = image if scale == 1 else cv2.resize(image, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
    allowed = mask(np, gray.shape, scale, regions, excluded).astype(np.uint8)*255
    points, desc = cv2.SIFT_create(nfeatures=6000, contrastThreshold=.02).detectAndCompute(gray, allowed)
    if not points:
        return np.zeros((0, 2)), np.zeros((0, 128), np.float32), gray.shape, scale
    desc = np.sqrt(desc/np.maximum(desc.sum(axis=1, keepdims=True), 1e-9)).astype(np.float32)
    return np.array([p.pt for p in points]), desc, gray.shape, scale


def chance(total, inside, sample, share):
    """-log10 of the expected number of equally good models among random matches (a contrario test).

    Below zero means that luck alone would do better, but the value still orders weak candidates.
    """
    if inside <= sample or total <= sample:
        return -99.

    def choose_log(n, k):
        return (m.lgamma(n+1)-m.lgamma(k+1)-m.lgamma(n-k+1))/m.log(10)
    return -(m.log10(total-sample)+choose_log(total, inside)+choose_log(inside, sample)+(inside-sample)*m.log10(share))


def match(one, two):
    """Mutual nearest descriptors, then the better of a homography and an epipolar fit."""
    np, cv2 = optional("numpy"), cv()
    empty = {"score": -99., "inliers": 0, "matches": 0, "model": None, "pairs": []}
    if len(one[0]) < 8 or len(two[0]) < 8:
        return empty
    finder = cv2.BFMatcher(cv2.NORM_L2)
    back = {}
    for best, second in finder.knnMatch(two[1], one[1], k=2):
        back[best.queryIdx] = best.trainIdx
    seen, pairs = set(), []
    for best, second in finder.knnMatch(one[1], two[1], k=2):
        if best.distance < RATIO*second.distance and back[best.trainIdx] == best.queryIdx:
            p, q = one[0][best.queryIdx], two[0][best.trainIdx]
            spot = tuple((np.concatenate((p, q))//4).astype(int))  # SIFT repeats a point once per orientation.
            if spot not in seen:
                seen.add(spot)
                pairs.append((p, q))
    empty["matches"] = len(pairs)
    if len(pairs) < 8:
        return empty
    p, q = (np.array(v, np.float64) for v in zip(*pairs))
    results = []
    high, wide = two[2]
    cv2.setRNGSeed(1)
    h, good = cv2.findHomography(p, q, cv2.USAC_MAGSAC, 4., maxIters=5000, confidence=.999)
    if h is not None and np.linalg.det(h[:2, :2]) > 0:
        n = int(good.sum())
        results.append((chance(len(p), n, 4, m.pi*4**2/(high*wide)), "平面", good.ravel() > 0))
    f, good = cv2.findFundamentalMat(p, q, cv2.USAC_MAGSAC, 1.5, .999, 5000)
    if f is not None and good is not None:
        n = int(good.sum())
        results.append((chance(len(p), n, 7, 2*1.5*m.hypot(high, wide)/(high*wide)), "立体", good.ravel() > 0))
    if not results:
        return empty
    score, model, good = max(results, key=lambda r: r[0])
    return {"score": score, "inliers": int(good.sum()), "matches": len(p), "model": model,
            "pairs": np.hstack((p/one[3], q/two[3]))[good].round(1).tolist()}


def gather(a):
    """Candidate pictures with whatever is known about them."""
    rows = []
    for where in a.images:
        if where.is_dir():
            known = {}
            if (where/"views.json").is_file():
                known = {v["file"]: v for v in json.loads((where/"views.json").read_text(encoding="utf-8"))["views"]}
            rows += [dict(known.get(f.name, {}), file=str(f)) for f in sorted(where.iterdir())
                     if f.suffix.lower() in IMAGES and not f.name.startswith(".")]
        else:
            rows.append({"file": str(where)})
    if a.meta:
        with a.meta.open(encoding="utf-8-sig", newline="") as f:
            table = csv.DictReader(f)
            if "file" not in (table.fieldnames or []):
                raise ValueError("--meta 的表头需要 file，可选 lat,lon,heading,date,source,credit,license,page")
            notes = {Path(r["file"]).name: r for r in table}
        for row in rows:
            extra = notes.get(Path(row["file"]).name) or {}
            for key in ("lat", "lon", "heading"):
                if extra.get(key):
                    row[key] = float(extra[key])
            row.update({k: extra[k] for k in ("date", "source", "credit", "license", "page") if extra.get(k)})
    if not rows:
        raise ValueError("没有找到候选图片")
    if len(rows) > 2000:
        raise ValueError("一次最多比 2000 张")
    return rows


def compare(a):
    if not 300 <= a.side <= 3000:
        raise ValueError("--side 为 300–3000")
    if a.out and a.out.exists():
        raise ValueError(f"输出文件已存在 {a.out}")
    photo = read(a.photo, str(a.photo))
    mine = features(photo, a.side, a.region, a.exclude)
    if len(mine[0]) < 20:
        raise ValueError(f"照片里只有 {len(mine[0])} 个可用特征点，放大 --region，或换一块有纹理的地方")
    rows, failed, order = [], [], {}
    own = a.photo.resolve()
    for row in gather(a):
        if Path(row["file"]).resolve() == own:
            continue
        try:
            found = match(mine, features(read(row["file"], row["file"]), a.side))
        except ValueError as exc:
            failed.append({"file": row["file"], "error": str(exc)})
            continue
        order[row["file"]] = found["score"]
        rows.append(dict({"rank": 0, "score": round(max(0, found["score"]), 1), "level": level(found["score"]), "inliers": found["inliers"],
                          "matches": found["matches"], "model": found["model"]}, **dict(row, pairs=found["pairs"])))
    if not rows:
        raise ValueError("没有一张候选能比。"+"；".join(f["error"] for f in failed[:3]))
    rows.sort(key=lambda r: (-order[r["file"]], -r["matches"], r["file"]))
    for i, r in enumerate(rows, 1):
        r["rank"] = i
    return {"photo": str(a.photo), "photo_size": [photo.shape[1], photo.shape[0]], "regions": a.region or [], "excluded": a.exclude or [],
            "photo_features": len(mine[0]), "compared": len(rows), "failed": failed,
            "undecided": sum(r["score"] < CLEAR for r in rows), "by_site": by_site(rows), "results": rows,
            "note": ("没有一张有几何支持，这次的名次接近随机。" if rows[0]["score"] < FAINT else "")+CAUTION}


def by_site(rows):
    """Best view of each candidate place, for a CSV of candidates or points along a route."""
    best = {}
    for r in rows:
        if r.get("site"):
            best.setdefault(r["site"], {"site": r["site"], "best_rank": r["rank"], "score": r["score"], "level": r["level"], "views": 0})
            best[r["site"]]["views"] += 1
    return list(best.values())


def level(score):
    return "几何对得上，再看连线落在哪" if score >= CLEAR else "略有对应，需人看" if score >= FAINT else "看不出来，不代表不是"


def font(size):
    draw = optional("PIL.ImageFont")
    for name in ("/System/Library/Fonts/PingFang.ttc", "/System/Library/Fonts/Hiragino Sans GB.ttc",
                 "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc", "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
                 "C:/Windows/Fonts/msyh.ttc", "/System/Library/Fonts/STHeiti Light.ttc"):
        try:
            return draw.truetype(name, size), True
        except OSError:
            continue
    try:
        return draw.load_default(size), False
    except TypeError:  # Pillow before 10.1 has one fixed size.
        return draw.load_default(), False


def caption(r):
    place = f"{r['lat']:.6f}, {r['lon']:.6f}" if r.get("lat") is not None and r.get("lon") is not None else Path(r["file"]).name
    turn = f"朝 {r['heading']:.0f}°" if r.get("heading") is not None else "朝向不明"
    top = f"#{r['rank']}　{r['score']} 分　{r['inliers']} 点" if "score" in r else f"#{r['rank']}"
    owner = " ".join(str(r[k]) for k in ("credit", "license") if r.get(k))
    cut = "，由全景裁出" if r.get("cut_from_pano") else ""
    return [f"{top}　{(r.get('date') or '日期不明')[:7]}　{turn}", f"{place}　{r.get('source') or '本地图片'}",
            f"© {owner}{cut}" if owner else "作者和许可未注明"]


def sheet(a):
    image, draw = optional("PIL.Image"), optional("PIL.ImageDraw")
    kind = {".png": "PNG", ".jpg": "JPEG", ".jpeg": "JPEG"}.get(a.out.suffix.lower())
    if not kind or a.out.exists():
        raise ValueError(f"--out 请用新的 .jpg 或 .png 文件名 {a.out}")
    if not 1 <= a.top <= 60 or not 1 <= a.columns <= 8 or not 160 <= a.size <= 1200:
        raise ValueError("--top 为 1–60，--columns 为 1–8，--size 为 160–1200")
    data = json.loads(a.results.read_text(encoding="utf-8"))
    if "results" in data:
        rows, photo = data["results"], data["photo"]
    else:
        rows = [dict(v, rank=i, file=str(a.results.parent/v["file"])) for i, v in enumerate(data["views"], 1)]
        photo = str(a.photo) if a.photo else None
    rows = [r for r in rows if r["rank"] in a.ranks] if a.ranks else rows[:a.top]
    if not rows:
        raise ValueError("没有选中候选")
    letters, wide_ok = font(13)

    def write(pen, x, y, text, **extra):
        pen.text((x, y), text if wide_ok else text.encode("latin-1", "replace").decode("latin-1"), font=letters, **extra)

    def picture(path, marks=(), boxes_=()):
        try:
            img = read(path, path)[:, :, ::-1]
        except (ValueError, OSError):
            cell = image.new("RGB", (a.size, room), "#dddddd")
            write(draw.Draw(cell), 8, 8, "图片打不开", fill="black")
            return cell
        scale = min(a.size/img.shape[1], room/img.shape[0])
        small = image.fromarray(img).resize((max(1, round(img.shape[1]*scale)), max(1, round(img.shape[0]*scale))),
                                            image.Resampling.LANCZOS if hasattr(image, "Resampling") else image.LANCZOS)
        cell = image.new("RGB", (a.size, room), "#eeeeee")
        left, top = (a.size-small.width)//2, (room-small.height)//2
        cell.paste(small, (left, top))
        pen = draw.Draw(cell)
        for x, y in marks:
            x, y = left+x*scale, top+y*scale
            pen.ellipse((x-2, y-2, x+2, y+2), outline="black", fill="#ffd21f")
        for (x, y, w, h), colour in boxes_:
            pen.rectangle((left+x*scale, top+y*scale, left+(x+w)*scale, top+(y+h)*scale), outline=colour, width=2)
        return cell
    room, text = round(a.size*.75), 54
    cells = [(picture(r["file"], [p[2:] for p in r.get("pairs") or []] if a.dots and r.get("score", 0) >= FAINT else ()), caption(r)) for r in rows]
    if photo:
        marks = [(b, "#30c8ff") for b in data.get("regions") or []]+[(b, "#ff3b30") for b in data.get("excluded") or []]
        cells.insert(0, (picture(photo, (), marks), ["照片", "蓝框参与比对，红框不比" if marks else "", "黄点是和照片对上的位置" if a.dots else ""]))
    columns = min(a.columns, len(cells))
    page = image.new("RGB", (columns*(a.size+6), -(-len(cells)//columns)*(room+text+6)+24), "white")
    pen = draw.Draw(page)
    for i, (cell, lines) in enumerate(cells):
        x, y = i % columns*(a.size+6)+3, i//columns*(room+text+6)+3
        page.paste(cell, (x, y))
        for j, line in enumerate(lines):
            write(pen, x+2, y+room+1+j*17, line, fill="black")
    write(pen, 5, page.height-20, "名次只供先看哪张。分数低不等于地点错。", fill="#a00000")
    save(a.out, lambda f: page.save(f, kind, quality=88))
    return {"out": str(a.out), "size": [page.width, page.height], "ranks": [r["rank"] for r in rows],
            "credits": sorted({f"{r['credit']} {r.get('license') or ''}".strip() for r in rows if r.get("credit")}), "note": CAUTION}


def pair(a):
    """Photo and one candidate side by side, with lines between the matched points."""
    np, cv2 = optional("numpy"), cv()
    data = json.loads(a.results.read_text(encoding="utf-8"))
    row = next((r for r in data["results"] if r["rank"] == a.rank), None)
    if row is None:
        raise ValueError(f"结果里没有第 {a.rank} 名")
    one, two = read(data["photo"]), read(row["file"])
    high = 700
    s, t = high/one.shape[0], high/two.shape[0]
    left = cv2.resize(one, (round(one.shape[1]*s), high), interpolation=cv2.INTER_AREA)
    right = cv2.resize(two, (round(two.shape[1]*t), high), interpolation=cv2.INTER_AREA)
    page = np.hstack((left, right))
    lines = row["pairs"][::max(1, -(-len(row["pairs"])//a.lines))]
    for i, (x, y, u, v) in enumerate(lines):
        colour = [int(c) for c in cv2.cvtColor(np.uint8([[[i*180//max(1, len(lines)), 220, 255]]]), cv2.COLOR_HSV2BGR)[0, 0]]
        p, q = (round(x*s), round(y*s)), (round(u*t)+left.shape[1], round(v*t))
        cv2.line(page, p, q, colour, 1, cv2.LINE_AA)
        cv2.circle(page, p, 3, colour, -1)
        cv2.circle(page, q, 3, colour, -1)
    encode(page, a.out)
    return {"out": str(a.out), "rank": a.rank, "file": row["file"], "lines": len(lines), "of": len(row["pairs"]),
            "note": "看连线落在哪。落在楼、墙、窗上才算数，落在车、招牌字体、路面标线、树和水印上的不算。"}


def cut(a):
    image = read(a.pano, str(a.pano))
    view = perspective(image, a.heading, a.fov, a.pitch, a.width, a.aspect, (a.pano_heading, a.pano_pitch, a.pano_roll))
    encode(view, a.out)
    return {"out": str(a.out), "size": [view.shape[1], view.shape[0]], "heading": geo.angle(a.heading), "pitch": a.pitch, "fov": a.fov}


def add_targets(p):
    where = p.add_mutually_exclusive_group(required=True)
    where.add_argument("--point", nargs=2, type=float, action="append", metavar=("LAT", "LON"), help="WGS84，纬度在前，可重复")
    where.add_argument("--sites", type=Path, help="带 lat,lon 表头的 CSV，可另加 name")
    where.add_argument("--route", type=Path, help="GeoJSON 路线，沿线取点")
    p.add_argument("--spacing-m", type=float, default=30, help="沿路线取点的间隔，默认 30")
    p.add_argument("--years", type=int, nargs="+", help="只要这些年份，例如 2019 2024")


def add_web(p, mb):
    p.add_argument("--cache", type=Path, default=horizon.CACHE.parent/"streetview")
    p.add_argument("--offline", action="store_true", help="只用缓存")
    p.add_argument("--refresh", action="store_true", help="不用缓存，重新下载")
    p.add_argument("--timeout", type=float, default=30, help="单次网络操作超时秒数，默认 30")
    p.add_argument("--pause", type=float, default=1, help="两次查询至少隔几秒，默认 1")
    p.add_argument("--max-mb", type=float, default=mb, help=f"本次下载上限，默认 {mb} MB")
    p.add_argument("--dry-run", action="store_true", help="只列出要请求的地址，不联网")


def add_view(p):
    p.add_argument("--fov", type=float, default=75, help="水平视场角，默认 75")
    p.add_argument("--pitch", type=float, default=0, help="俯仰，向上为正，默认 0")
    p.add_argument("--width", type=int, help="输出宽度像素，默认按全景本身的清晰度")
    p.add_argument("--aspect", type=float, default=4/3, help="宽高比，默认 1.333")


def main():
    parser = argparse.ArgumentParser(description=__doc__+" 坐标为 WGS84，方位为真北顺时针。照片只在本机处理，不上传。")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("sources", help="列出各平台哪些能取图、哪些只给链接、要不要密钥，离线")
    p = sub.add_parser("list", help="列出点、路线或候选附近的街景、年月、朝向和许可")
    add_targets(p)
    p.add_argument("--source", choices=("panoramax", "mapillary"), default="panoramax")
    p.add_argument("--endpoint", default=PANORAMAX, help="Panoramax 实例的 API 地址")
    p.add_argument("--radius-m", type=float, default=40, help="离目标多远以内，默认 40")
    p.add_argument("--months", type=int, nargs="+", help="只要这些月份，用来挑同季节")
    p.add_argument("--step-m", type=float, default=5, help="同一车次相隔不到这么远的只留一张，默认 5，0 为全留")
    p.add_argument("--limit", type=int, default=200, help="每次查询最多几张，默认 200，每张说明约占 1.5 KB 流量")
    p.add_argument("--max-requests", type=int, default=20, help="查询次数上限，默认 20")
    p.add_argument("--format", choices=("json", "geojson", "kml"), default="json")
    p.add_argument("-o", "--out", type=Path, help="另存到新文件。fetch 需要 JSON 格式的这份文件")
    add_web(p, 5)
    p = sub.add_parser("links", help="生成各平台能点开的街景或地图链接，离线")
    add_targets(p)
    p.add_argument("--heading", type=float, help="真方位")
    p.add_argument("--pitch", type=float, default=0)
    p.add_argument("--fov", type=float, default=75)
    p = sub.add_parser("fetch", help="按 list 的结果取图，全景在本机裁成普通画面")
    p.add_argument("points", type=Path, help="list -o 存下的 JSON")
    p.add_argument("-o", "--out", type=Path, required=True, help="新目录")
    aim = p.add_mutually_exclusive_group()
    aim.add_argument("--look-at", type=float, nargs=2, metavar=("LAT", "LON"), help="每张都朝向这个地物")
    aim.add_argument("--heading", type=float, nargs="+", help="一个或几个真方位")
    p.add_argument("--around", type=int, default=4, help="没给朝向时，每个全景均分成几张，默认 4")
    p.add_argument("--tolerance", type=float, default=40, help="普通照片与所要朝向最多差几度，默认 40")
    add_view(p)
    p.add_argument("--quality", choices=("thumb", "sd", "hd"), default="sd",
                   help="thumb 约 35 KB 且全景只有正前方，sd 约 0.35 MB，hd 约 1–3 MB")
    p.add_argument("--keep-tilt", action="store_true", help="不按来源给的俯仰和侧倾校平全景")
    p.add_argument("--years", type=int, nargs="+", help="只取这些年份")
    p.add_argument("--months", type=int, nargs="+", help="只取这些月份")
    p.add_argument("--ids", nargs="+", help="只取编号以此开头的点")
    p.add_argument("--max-images", type=int, default=24, help="最多取几个点，默认 24")
    add_web(p, 20)
    p = sub.add_parser("crop", help="把本地 2:1 全景裁成普通透视画面，离线")
    p.add_argument("pano", type=Path)
    p.add_argument("out", type=Path)
    p.add_argument("--heading", type=float, required=True, help="要看的真方位")
    p.add_argument("--pano-heading", type=float, default=0, help="全景正中一列的真方位，默认 0")
    p.add_argument("--pano-pitch", type=float, default=0, help="拍摄时相机上仰的度数")
    p.add_argument("--pano-roll", type=float, default=0, help="拍摄时相机向右倾的度数")
    add_view(p)
    p = sub.add_parser("compare", help="照片与一批图片比对排序，离线")
    p.add_argument("photo", type=Path)
    p.add_argument("images", type=Path, nargs="+", help="fetch 的目录、任意图片目录或图片文件")
    p.add_argument("--region", type=float, nargs=4, action="append", metavar=("X", "Y", "W", "H"),
                   help="只比照片的这一块，原图像素，可重复")
    p.add_argument("--exclude", type=float, nargs=4, action="append", metavar=("X", "Y", "W", "H"), help="不比这一块，例如树和车，可重复")
    p.add_argument("--meta", type=Path, help="手工存图的说明 CSV，表头 file，可选 lat,lon,heading,date,source,credit,license,page")
    p.add_argument("--side", type=int, default=1000, help="比对前把长边缩到多少像素，默认 1000")
    p.add_argument("-o", "--out", type=Path, help="另存完整结果，sheet 和 pair 要用")
    p.add_argument("--top", type=int, default=20, help="屏幕上列出几名，默认 20，完整名单在 --out")
    p = sub.add_parser("sheet", help="把靠前的画面和照片拼成一页")
    p.add_argument("results", type=Path, help="compare -o 的结果，或 fetch 目录里的 views.json")
    p.add_argument("-o", "--out", type=Path, required=True, help="新的 .jpg 或 .png")
    p.add_argument("--photo", type=Path, help="用 views.json 时放在第一格的照片")
    p.add_argument("--top", type=int, default=11, help="前几名，默认 11")
    p.add_argument("--ranks", type=int, nargs="+", help="只拼这些名次")
    p.add_argument("--columns", type=int, default=4)
    p.add_argument("--size", type=int, default=360, help="每格宽度像素，默认 360")
    p.add_argument("--dots", action="store_true", help="用黄点标出对上的位置")
    p = sub.add_parser("pair", help="照片和某一名并排，连出对上的点")
    p.add_argument("results", type=Path, help="compare -o 的结果")
    p.add_argument("--rank", type=int, default=1)
    p.add_argument("--lines", type=int, default=60, help="最多画几条线，默认 60")
    p.add_argument("-o", "--out", type=Path, required=True, help="新的 .jpg 或 .png")
    a = parser.parse_args()
    try:
        if getattr(a, "out", None) and a.out.exists():
            raise ValueError(f"输出已存在，请换新名字 {a.out}")
        web = Web(a.cache, a.timeout, a.pause, a.max_mb, a.offline, a.refresh) if hasattr(a, "cache") else None
        if a.cmd == "sources":
            result = {"sources": SOURCES, "key_present": {"MAPILLARY_TOKEN": bool(os.environ.get("MAPILLARY_TOKEN"))}}
        elif a.cmd == "links":
            found = targets(a)
            if len(found) > 50:
                raise ValueError(f"共 {len(found)} 处，一次最多 50 处，可调大 --spacing-m")
            result = {"sites": [dict(t, links=links(t["lat"], t["lon"], a.heading, a.pitch, a.fov, a.years)) for t in found]}
        elif a.cmd == "list":
            result = list_points(a, web)
            if a.format == "kml" and not a.dry_run:
                write(as_kml(geojson(result), "街景点", "来源、作者和许可见各点属性"), a.out)
                return
            if a.format == "geojson" and not a.dry_run:
                result = {"type": "FeatureCollection", "features": geojson(result)}
        else:
            result = {"fetch": lambda: fetch(a, web), "crop": lambda: cut(a), "compare": lambda: compare(a),
                      "sheet": lambda: sheet(a), "pair": lambda: pair(a)}[a.cmd]()
        text = json.dumps(result, ensure_ascii=False, allow_nan=False)
        if a.cmd in ("list", "compare") and a.out:
            write(text, a.out)
            shown = {k: v for k, v in result.items() if k not in ("points", "results", "features")}
            if a.cmd == "compare":
                shown["results"] = brief(result["results"][:a.top])
            text = json.dumps(dict(shown, out=str(a.out)), ensure_ascii=False)
        elif a.cmd == "compare":
            text = json.dumps(dict(result, results=brief(result["results"][:a.top])), ensure_ascii=False)
        print(text)
    except (ValueError, OSError, TypeError, KeyError, ArithmeticError) as exc:
        parser.error(str(exc))


def brief(rows):
    return [{k: v for k, v in r.items() if k != "pairs"} for r in rows]


def write(text, path):
    if path is None:
        print(text)
    else:
        save(path, lambda f: f.write((text+"\n").encode()))


if __name__ == "__main__":
    main()
