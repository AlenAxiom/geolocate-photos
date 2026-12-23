#!/usr/bin/env python3
"""拼接小范围 XYZ 影像、按图上像素量经纬度，或近似对照 WGS84 与 GCJ-02。"""
import argparse
import base64
import hashlib
import io
import json
import math as m
import shutil
import struct
import tempfile
import urllib.parse
import urllib.request
from datetime import date
from html import escape
from http.client import HTTPException
from pathlib import Path

import geo
import horizon
from sites import bbox_ok
from terrain import optional

GSI = "https://cyberjapandata.gsi.go.jp/xyz/seamlessphoto/{z}/{x}/{y}.jpg"
MODIS = ("https://gibs.earthdata.nasa.gov/wmts/epsg3857/best/"
         "MODIS_Terra_CorrectedReflectance_TrueColor/default/{date}/GoogleMapsCompatible_Level9/{z}/{y}/{x}.jpeg")
LIMIT = 2 << 20


def gcj(lat, lon):
    """Empirical map alignment for mainland GCJ layers. No boundary inference."""
    if not (0 < lat < 56 and 72 < lon < 138):
        raise ValueError("GCJ-02 近似仅适用于中国大陆对应图层，不能用于全球影像或 BD-09")
    x, y = lon-105, lat-35
    shared = (20*m.sin(6*x*m.pi)+20*m.sin(2*x*m.pi))*2/3
    north = -100+2*x+3*y+.2*y*y+.1*x*y+.2*m.sqrt(abs(x))+shared
    east = 300+x+2*y+.1*x*x+.1*x*y+.1*m.sqrt(abs(x))+shared
    north += (20*m.sin(y*m.pi)+40*m.sin(y*m.pi/3)+160*m.sin(y*m.pi/12)+320*m.sin(y*m.pi/30))*2/3
    east += (20*m.sin(x*m.pi)+40*m.sin(x*m.pi/3)+150*m.sin(x*m.pi/12)+300*m.sin(x*m.pi/30))*2/3
    phi = m.radians(lat)
    a, e2 = 6378245, .006693421622965943
    v = 1-e2*m.sin(phi)**2
    return lat+m.degrees(north*v**1.5/(a*(1-e2))), lon+m.degrees(east*m.sqrt(v)/(a*m.cos(phi)))


def wgs(lat, lon):
    a, b = lat, lon
    for _ in range(6):
        u, v = gcj(a, b)
        a, b = a+lat-u, b+lon-v
    return a, b


def convert(lat, lon, source):
    original = geo.point(lat, lon)
    earth = original if source == "wgs84" else wgs(*original)
    layer = gcj(*earth) if source == "wgs84" else original
    return {"wgs84": geo.coords(earth), "gcj02": geo.coords(layer),
            "offset_m": round(geo.distance(earth, layer), 2),
            "note": "中国大陆匹配图层的经验近似，未判断行政边界。对齐精度可用公共地标复核。"}


def world(lat, lon, z):
    geo.point(lat, lon)
    if not -horizon.MERCATOR_LIMIT <= lat <= horizon.MERCATOR_LIMIT:
        raise ValueError("超出 Web Mercator 纬度范围（约 ±85.05°）")
    size = 256 << z
    return size*(lon+180)/360, size*(1-m.asinh(m.tan(m.radians(lat)))/m.pi)/2


def inverse(x, y, z):
    size = 256 << z
    return m.degrees(m.atan(m.sinh(m.pi*(1-2*y/size)))), x*360/size-180


def layout(bbox, zoom, layer):
    s, w, n, e = bbox_ok(bbox)
    if not 0 <= zoom <= 22:
        raise ValueError("--zoom 需要 0–22")
    corners = [(lat, lon) for lat in (s, n) for lon in (w, e)]
    if layer == "gcj02":
        corners = [gcj(*p) for p in corners]
    xs, ys = zip(*(world(*p, zoom) for p in corners))
    x0, y0 = m.floor(min(xs)/256), m.floor(min(ys)/256)
    x1, y1 = m.ceil(max(xs)/256), m.ceil(max(ys)/256)
    if (x1-x0)*(y1-y0) < 1:
        raise ValueError("--bbox 过小")
    return {"zoom": zoom, "x0": x0, "y0": y0, "width": (x1-x0)*256, "height": (y1-y0)*256,
            "tiles": (x1-x0)*(y1-y0), "layer_crs": layer, "requested_bbox_wgs84": bbox,
            "northwest": geo.coords(inverse(x0*256, y0*256, zoom)),
            "southeast": geo.coords(inverse(x1*256, y1*256, zoom))}


def locate(meta, xy=None, point=None):
    z, x0, y0 = meta["zoom"], meta["x0"], meta["y0"]
    if (not all(type(v) is int for v in (z, x0, y0, meta["width"], meta["height"]))
            or not 0 <= z <= 22 or meta["layer_crs"] not in ("gcj02", "wgs84")
            or not (0 <= x0 < 2**z and 0 <= y0 < 2**z)):
        raise ValueError("拼图参数文件无效")
    shifted = meta["layer_crs"] == "gcj02"
    if xy is not None:
        x, y = xy
        if not (0 <= x <= meta["width"] and 0 <= y <= meta["height"]):
            raise ValueError("--xy 超出整幅拼图边界，原点为左上角")
        p = inverse(x+x0*256, y+y0*256, z)
        earth = wgs(*p) if shifted else p
    else:
        earth = geo.point(*point)
        p = gcj(*earth) if shifted else earth
        u, v = world(*p, z)
        x, y = u-x0*256, v-y0*256
    return {"x": round(x, 5), "y": round(y, 5), "wgs84": geo.coords(earth),
            "layer": geo.coords(p), "layer_crs": meta["layer_crs"],
            "in_image": 0 <= x < meta["width"] and 0 <= y < meta["height"]}


def image_type(data):
    """Reject error pages, wrong scales, and incomplete tiles before caching."""
    if data.startswith(b"\x89PNG\r\n\x1a\n") and data.endswith(b"IEND\xaeB\x60\x82"):
        header, _ = horizon.png_chunks(data)
        if header[:2] == (256, 256):
            return "png"
    if data.startswith(b"\xff\xd8") and data.endswith(b"\xff\xd9"):
        pos = 2
        while pos+9 < len(data) and data[pos] == 255:
            code, size = struct.unpack_from(">BH", data, pos+1)
            if code in (192, 193, 194) and struct.unpack_from(">HH", data, pos+5) == (256, 256):
                return "jpeg"
            if size < 2 or code == 218:
                break
            pos += size+2
    raise ValueError("需要完整的 256×256 PNG 或 JPEG 瓦片，请检查图源、缩放级别与访问权限")


def load_tile(url, path, offline, timeout):
    if path.is_file():
        with path.open("rb") as f:
            data = f.read(LIMIT+1)
        if len(data) > LIMIT:
            raise ValueError("缓存瓦片超过 2 MiB")
        return data, image_type(data), False
    if offline:
        raise ValueError(f"--offline 缺少缓存 {path}")
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "GeolocatePhotosSkill/1.0 (small map excerpt)"})
        with urllib.request.urlopen(req, timeout=timeout) as f:
            data = f.read(LIMIT+1)
    except (OSError, HTTPException) as exc:
        # Do not print custom template URLs, which may include credentials.
        raise ValueError(f"取图失败（{type(exc).__name__} {getattr(exc, 'code', '')}），可检查来源或重用缓存") from exc
    if len(data) > LIMIT:
        raise ValueError("响应超过 2 MiB")
    kind = image_type(data)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        try:
            f.write(data)
            f.close()
            tmp.replace(path)
        finally:
            tmp.unlink(missing_ok=True)
    return data, kind, True


def provider(a):
    if a.source == "modis":
        if not a.date or a.zoom > 9:
            raise ValueError("modis 需要 --date YYYY-MM-DD 和 --zoom 0–9")
        return MODIS.replace("{date}", date.fromisoformat(a.date).isoformat()), "NASA EOSDIS GIBS / Terra MODIS"
    if a.date:
        raise ValueError("--date 用于 --source modis")
    if a.source == "gsi":
        if not 14 <= a.zoom <= 18:
            raise ValueError("gsi 影像使用 --zoom 14–18，覆盖日本部分区域")
        return GSI, "出典 国土地理院 · 全国最新写真"
    url = urllib.parse.urlsplit(a.template)
    if (url.scheme != "https" or not url.hostname or url.fragment
            or not all(key in a.template for key in ("{x}", "{y}", "{z}"))):
        raise ValueError("--template 为获准使用的 HTTPS XYZ 瓦片地址，需含 {z}、{x}、{y}")
    return a.template, url.hostname


def mosaic(a):
    if a.layer_crs == "gcj02" and not a.template:
        raise ValueError("内置图源按 WGS84 使用，--layer-crs gcj02 仅配合相应的 --template")
    template, credit = provider(a)
    meta = layout(a.bbox, a.zoom, a.layer_crs)
    if not 1 <= a.max_tiles <= 256 or meta["tiles"] > a.max_tiles:
        raise ValueError(f"需 {meta['tiles']} 张瓦片，请缩小范围或调整 --max-tiles（1–256）")
    if not 0 < a.timeout <= 300:
        raise ValueError("--timeout 范围为 (0,300] 秒")
    out, sidecar = a.out, Path(str(a.out)+".json")
    if any(p.exists() or p.is_symlink() for p in (out, sidecar)):
        raise ValueError("拼图或同名 .json 已存在，请使用新文件名")
    if not out.parent.is_dir() or out.suffix.lower() not in (".svg", ".png"):
        raise ValueError("--out 需要已有目录内的新 .svg 或 .png 文件名")
    w, h = meta["width"], meta["height"]
    svg = out.suffix.lower() == ".svg"
    if not svg:
        image = optional("PIL.Image")
        canvas = image.new("RGBA", (w, h))
    cache = a.cache/hashlib.sha256(template.encode()).hexdigest()[:20]/str(a.zoom)
    downloaded = 0
    with tempfile.NamedTemporaryFile(dir=out.parent, delete=False) as buf:
        tmp = Path(buf.name)
        try:
            if svg:
                buf.write((f'<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" '
                           f'width="{w}" height="{h}" '
                           f'viewBox="0 0 {w} {h}"><title>{escape(credit)}</title>\n').encode())
            for j in range(0, h, 256):
                for i in range(0, w, 256):
                    x, y = meta["x0"]+i//256, meta["y0"]+j//256
                    url = template.replace("{z}", str(a.zoom)).replace("{x}", str(x)).replace("{y}", str(y))
                    try:
                        data, kind, new = load_tile(url, cache/str(x)/str(y), a.offline, a.timeout)
                    except ValueError as exc:
                        raise ValueError(f"瓦片 z/x/y={a.zoom}/{x}/{y}。{exc}") from exc
                    downloaded += int(new)
                    if svg:
                        buf.write((f'<image x="{i}" y="{j}" width="256" height="256" '
                                   f'xlink:href="data:image/{kind};base64,').encode()+base64.b64encode(data)+b'"/>\n')
                    else:
                        with image.open(io.BytesIO(data)) as tile:
                            canvas.paste(tile.convert("RGBA"), (i, j))
            if svg:
                buf.write(b"</svg>\n")
            else:
                canvas.save(buf, format="PNG")
            buf.close()
            meta.update(source=credit, date=a.date, downloaded=downloaded)
            with sidecar.open("x", encoding="utf-8") as f:
                json.dump(meta, f, ensure_ascii=False, indent=2)
            try:
                with tmp.open("rb") as src, out.open("xb") as dst:
                    shutil.copyfileobj(src, dst)
            except OSError:
                sidecar.unlink(missing_ok=True)
                raise
        finally:
            tmp.unlink(missing_ok=True)
    return dict(meta, out=str(out), metadata=str(sidecar))


def main():
    parser = argparse.ArgumentParser(description=__doc__+" 命令输入纬度在前。联网仅请求选区的影像瓦片。")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("convert", help="离线换算中国大陆地图坐标，输入纬度、经度")
    p.add_argument("lat", type=float)
    p.add_argument("lon", type=float)
    p.add_argument("--from", dest="source", choices=("wgs84", "gcj02"), required=True, help="输入坐标系")
    p.add_argument("--to", choices=("wgs84", "gcj02"), help="可省略，输出总是同时含两种坐标")
    p = sub.add_parser("mosaic", help="拼接整块影像并保存同名 .json 图框文件")
    source = p.add_mutually_exclusive_group(required=True)
    source.add_argument("--source", choices=("modis", "gsi"), help="全球逐日 MODIS 或日本国土地理院航空影像")
    source.add_argument("--template", help="获准使用的 256 像素 HTTPS XYZ 模板，含 {z} {x} {y}")
    p.add_argument("--layer-crs", choices=("wgs84", "gcj02"), default="wgs84", help="仅标识图源坐标，输入始终为 WGS84")
    p.add_argument("--date", help="MODIS 的 UTC 日期，例如 2024-05-11")
    p.add_argument("--bbox", nargs=4, type=float, required=True, metavar=("S", "W", "N", "E"))
    p.add_argument("--zoom", type=int, required=True)
    p.add_argument("-o", "--out", type=Path, required=True, help="新 .svg 文件（自包含）或 .png 文件（需 Pillow）")
    p.add_argument("--cache", type=Path, default=horizon.CACHE.parent/"xyz")
    p.add_argument("--offline", action="store_true", help="仅使用缓存")
    p.add_argument("--max-tiles", type=int, default=36, help="默认 36，最大 256")
    p.add_argument("--timeout", type=float, default=20, help="单张瓦片超时秒数")
    p = sub.add_parser("pixel", help="用拼图的 .json 文件在像素与 WGS84 之间换算，离线")
    p.add_argument("meta", type=Path)
    p.add_argument("--xy", type=float, nargs=2, action="append", default=[], metavar=("X", "Y"),
                   help="左上角为原点，可重复，可与 --point 同用")
    p.add_argument("--point", type=float, nargs=2, action="append", default=[], metavar=("LAT", "LON"),
                   help="WGS84，可重复。同用时结果先列各 --xy，再列各 --point")
    a = parser.parse_args()
    try:
        if a.cmd == "convert":
            if a.to == a.source:
                raise ValueError("--from 与 --to 相同，无需换算")
            result = convert(a.lat, a.lon, a.source)
        elif a.cmd == "mosaic":
            result = mosaic(a)
        else:
            if not a.xy and not a.point:
                raise ValueError("至少给一个 --xy X Y 或 --point LAT LON")
            data = json.loads(a.meta.read_text(encoding="utf-8"))
            result = [locate(data, xy=p) for p in a.xy]+[locate(data, point=p) for p in a.point]
        print(json.dumps(result, ensure_ascii=False, allow_nan=False))
    except (ValueError, OSError, TypeError, KeyError, ArithmeticError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
