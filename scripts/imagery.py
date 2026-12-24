#!/usr/bin/env python3
"""按日期查 Sentinel-2 场景、裁出一小块地理配准影像，看地块哪年变了样，或缓存 JRC 月度水体图。"""
import argparse
import json
import math
import re
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from http.client import HTTPException
from pathlib import Path

import geo
import horizon
from sites import bbox_ok
from terrain import cached_file, optional

STAC = "https://earth-search.aws.element84.com/v1"
COLLECTION = "sentinel-2-l2a"
ASSETS = ("visual", "green", "red", "blue", "nir", "scl")
JRC = "https://s3.waw4-1.cloudferro.com/swift/v1/global-surface-water/download2024/monthlyhistory/VER1-5"


def request_json(url, timeout):
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            data = response.read((16 << 20)+1)
        if len(data) > 16 << 20:
            raise ValueError("响应大于 16 MiB，可缩小 --limit")
        return json.loads(data)
    except (OSError, ValueError, HTTPException) as exc:
        raise ValueError(f"Earth Search 请求失败。{exc}。可缩短日期范围或稍后重试") from exc


def search(bbox, dates, limit, timeout):
    if len(dates) not in (1, 2) or not 1 <= limit <= 100:
        raise ValueError("--dates 示例 2024-05-01 2024-05-31（含两端），--limit 为 1–100")
    start, end = date.fromisoformat(dates[0]), date.fromisoformat(dates[-1])
    if start > end:
        raise ValueError("--dates 结束日早于开始日")
    s, w, n, e = bbox_ok(bbox)
    params = {"collections": COLLECTION, "bbox": f"{w},{s},{e},{n}",
              "datetime": f"{start}T00:00:00Z/{end}T23:59:59.999Z", "limit": limit}
    url = STAC+"/search?"+urllib.parse.urlencode(params, safe=",:/")
    data = request_json(url, timeout)
    items = []
    for f in data["features"]:
        p = f["properties"]
        items.append({"id": f["id"], "datetime_utc": p["datetime"], "cloud_pct": p.get("eo:cloud_cover"),
                      "assets": {k: f["assets"][k]["href"] for k in ASSETS if k in f["assets"]}})
    matched = data.get("numberMatched")
    more = matched > len(items) if isinstance(matched, int) else any(
        link.get("rel") == "next" for link in data.get("links", []))
    return {"url": url, "matched": matched, "returned": len(items),
            "has_next": more, "items": items}


def window_for(ds, bbox, rio):
    from rasterio.warp import transform_bounds
    s, w, n, e = bbox_ok(bbox)
    window = ds.window(*transform_bounds("EPSG:4326", ds.crs, w, s, e, n))
    x, y = math.floor(window.col_off), math.floor(window.row_off)
    x2, y2 = math.ceil(window.col_off+window.width), math.ceil(window.row_off+window.height)
    if x < 0 or y < 0 or x2 > ds.width or y2 > ds.height:
        raise ValueError("场景未覆盖完整范围，可按图幅拆分 --bbox 或选另一景")
    if not (0 < (x2-x)*(y2-y) <= 16_000_000):
        raise ValueError("单次切片须在 1600 万像元以内，请缩小 --bbox")
    return rio.windows.Window(x, y, x2-x, y2-y)


def crop(src, bbox, out, item, asset, timeout):
    """Windowed COG read. Preserve original CRS, samples, masks, scale and offset."""
    rio = optional("rasterio")
    if out.exists() or out.is_symlink() or out.suffix.lower() not in (".tiff", ".tif"):
        raise ValueError("--out 需要新的 .tif 文件名")
    with rio.Env(GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR", GDAL_HTTP_TIMEOUT=str(timeout),
                 GDAL_HTTP_MAX_RETRY="1", GDAL_HTTP_RETRY_DELAY="1", GDAL_TIFF_INTERNAL_MASK=True):
        with rio.open(src, driver="GTiff") as ds:
            win = window_for(ds, bbox, rio)
            arr = ds.read(window=win)
            mask = ds.dataset_mask(window=win)
            tr = ds.window_transform(win)
            profile = dict(driver="GTiff", width=int(win.width), height=int(win.height), count=ds.count,
                           dtype=ds.dtypes[0], crs=ds.crs, transform=tr, compress="deflate", nodata=ds.nodata)
            with rio.io.MemoryFile() as buf:
                with buf.open(**profile) as dst:
                    dst.write(arr)
                    dst.write_mask(mask)
                    dst.scales, dst.offsets = ds.scales, ds.offsets
                    dst.update_tags(item=item, asset=asset, source=STAC)
                with out.open("xb") as f:
                    f.write(buf.read())
            return {"out": str(out), "id": item, "asset": asset, "crs": str(ds.crs),
                    "pixel_size": [tr.a, abs(tr.e)], "shape": list(arr.shape), "dtype": ds.dtypes[0],
                    "valid_fraction": round(float((mask > 0).mean()), 5), "transform": list(tr)[:6]}


def clip(args):
    if not re.fullmatch("[A-Za-z0-9_-]+", args.item):
        raise ValueError("--item 应是 search 返回的场景 ID")
    bbox_ok(args.bbox)
    if args.out.exists() or args.out.is_symlink():
        raise ValueError("--out 文件已存在，请选择新路径")
    optional("rasterio")
    f = request_json(f"{STAC}/collections/{COLLECTION}/items/{args.item}", args.timeout)
    if f.get("id") != args.item or args.asset not in f.get("assets", {}):
        raise ValueError("该场景不含指定波段，请检查 search 的 assets")
    url = f["assets"][args.asset]["href"]
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != "https" or not (parsed.hostname or "").endswith(".amazonaws.com"):
        raise ValueError("未收到可直接读取的公开 HTTPS COG 地址")
    result = crop(url, args.bbox, args.out, args.item, args.asset, args.timeout)
    result.update(url=url, datetime_utc=f["properties"]["datetime"], cloud_pct=f["properties"].get("eo:cloud_cover"))
    return result


def spots(values):
    """NAME SOUTH WEST NORTH EAST."""
    out = {}
    for name, *box in values:
        if name in out:
            raise ValueError("--spot 的名称不能重复")
        out[name] = bbox_ok(tuple(map(float, box)))
    if not out:
        raise ValueError("至少给一个 --spot 名称 南 西 北 东")
    return out


def inside_cells(np, transform, shape, crs, box):
    """Cells whose centres fall in a WGS84 box."""
    from rasterio.warp import transform as warp
    rows, cols = np.indices(shape)
    x = transform.c+(cols.ravel()+.5)*transform.a
    y = transform.f+(rows.ravel()+.5)*transform.e
    lon, lat = map(np.array, warp(crs, "EPSG:4326", x, y))
    s, w, n, e = box
    return ((lat >= s) & (lat <= n) & (lon >= w) & (lon <= e)).reshape(shape)


def greenness(np, item, bbox, wanted, timeout):
    """Mean NDVI of each spot. SCL removes cloud, shadow and snow, at 20 m resolution."""
    rio = optional("rasterio")
    from rasterio.warp import Resampling, reproject
    bands = {}
    with rio.Env(GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR", GDAL_HTTP_TIMEOUT=str(timeout), GDAL_HTTP_MAX_RETRY="1"):
        for band in ("red", "nir", "scl"):
            with rio.open(item["assets"][band], driver="GTiff") as ds:
                win = window_for(ds, bbox, rio)
                bands[band] = ds.read(1, window=win), ds.window_transform(win), ds.crs
    red, tr, crs = bands["red"]
    nir = bands["nir"][0].astype(float)
    red = red.astype(float)
    scl = np.zeros(red.shape, dtype=np.uint8)
    reproject(bands["scl"][0], scl, src_transform=bands["scl"][1], src_crs=crs, dst_transform=tr, dst_crs=crs,
              resampling=Resampling.nearest)
    clear = np.isin(scl, (4, 5, 6, 7)) & (red+nir > 0)
    out = {}
    for name, box in wanted.items():
        cells = inside_cells(np, tr, red.shape, crs, box)
        good = cells & clear
        total = int(cells.sum())
        if not total:
            raise ValueError(f"{name} 小于一个 10 米像元，放大一些")
        enough = good.sum() >= max(1, total*.7)
        out[name] = {"ndvi": round(float(((nir-red)/np.maximum(nir+red, 1))[good].mean()), 3) if enough else None,
                     "cells": total, "clear": int(good.sum())}
    return out


def series(a):
    np = optional("numpy")
    optional("rasterio")
    wanted = spots(a.spot)
    s, w, n, e = (f(v) for f, v in zip((min, min, max, max), zip(*wanted.values())))
    if geo.distance((s, w), (n, e)) > 20000:
        raise ValueError("各 --spot 相距应在 20 公里内")
    pad = .0006
    bbox = s-pad, w-pad, n+pad, e+pad
    start, end = map(date.fromisoformat, a.dates)
    items, skipped, year = {}, [], start.year
    while year <= end.year:  # One page per year keeps every summer represented.
        lo, hi = max(start, date(year, 1, 1)), min(end, date(year, 12, 31))
        if lo <= hi:
            for item in search(bbox, [str(lo), str(hi)], 100, a.timeout)["items"]:
                month = int(item["datetime_utc"][5:7])
                if (item["cloud_pct"] is None or item["cloud_pct"] <= a.max_cloud) and (not a.months or month in a.months):
                    items.setdefault(item["datetime_utc"][:10], item)
        year += 1
    if not items:
        raise ValueError("没有符合云量的场景，可调高 --max-cloud 或放宽日期")
    days = sorted(items)
    if len(days) > a.limit:
        # Spread evenly, always with the first and the last.
        days = [days[round(k*(len(days)-1)/(a.limit-1))] for k in range(a.limit)]

    def read(day):
        try:
            return day, greenness(np, items[day], bbox, wanted, a.timeout)
        except (OSError, ValueError, KeyError) as exc:
            return day, str(exc)
    with ThreadPoolExecutor(4) as pool:
        found = list(pool.map(read, days))
    rows = []
    for day, value in found:
        if isinstance(value, str):
            skipped.append({"date": day, "error": value[:160]})
        else:
            rows.append({"date": day, "id": items[day]["id"], **value})
    if not rows:
        raise ValueError(f"各场景都没读成，{skipped[0]['error']}")
    return {"rows": rows, "skipped": skipped, "available_dates": len(items),
            "note": "NDVI 高为植被，低为裸地、铺装或建筑，None 为有云雪。同季节相比，并与旁边没变的地块对照。"}


def jrc_tile(month, lat, lon):
    geo.point(lat, lon)
    if not re.fullmatch(r"202[234]-(0[1-9]|1[0-2])", month):
        raise ValueError("此入口为 JRC v1.5 月度图，--month 示例 2024-05，年份 2022–2024")
    # The filename uses the north-west corner of a 10° square.
    west = math.floor((lon if lon < 180 else -180)/10)*10
    north = math.ceil(lat/10)*10
    stamp = month.replace("-", "_")
    tile = f"{abs(west)}{'W' if west < 0 else 'E'}_{abs(north)}{'S' if north < 0 else 'N'}"
    name = f"monthlyhistory_{tile}_v1_5_{stamp}.tif"
    return stamp, name, f"{JRC}/{month[:4]}/{stamp}/{name}"


def jrc(args):
    rio = optional("rasterio")
    stamp, name, url = jrc_tile(args.month, args.lat, args.lon)
    path = args.cache/"jrc"/stamp/name

    def validate(p):
        with rio.open(p, driver="GTiff") as ds:
            if ds.count != 1 or ds.crs != rio.crs.CRS.from_epsg(4326) or ds.shape != (40000, 40000):
                raise ValueError("JRC 文件格式或尺寸异常")
            ds.read(1, window=rio.windows.Window(0, 0, 1, 1))

    downloaded = cached_file(url, path, args.offline, args.timeout, 512, validate)
    if not downloaded:
        validate(path)
    return {"path": str(path), "url": url, "month": args.month, "downloaded": downloaded,
            "source": "EC JRC/Google https://global-surface-water.appspot.com/download",
            "classes": {"0": "no data", "1": "not water", "2": "water"}}


def main():
    parser = argparse.ArgumentParser(description=__doc__+" 请求会透露区域或场景 ID，不上传照片。")
    sub = parser.add_subparsers(dest="cmd", required=True)
    for cmd, desc in (("search", "按区域和 UTC 日期列出 Sentinel-2 L2A 影像与波段链接"),
                      ("clip", "从指定场景按窗口读取真彩色、近红外等，保存 GeoTIFF，需 Rasterio"),
                      ("series", "逐期算几块地的植被指数，看绿地、铺装或工地何时出现，需 Rasterio"),
                      ("jrc", "缓存覆盖某坐标的整幅 10° 月度水体 GeoTIFF，需 Rasterio")):
        p = sub.add_parser(cmd, help=desc, description=desc)
        p.add_argument("--timeout", type=int, default=45, help="单次请求超时秒数，默认 45")
        if cmd in ("search", "clip"):
            p.add_argument("--bbox", nargs=4, type=float, required=True, metavar=("S", "W", "N", "E"),
                           help="WGS84 南 西 北 东")
        if cmd == "search":
            p.add_argument("--dates", nargs="+", required=True, help="UTC 一天或起止两天，格式 YYYY-MM-DD")
            p.add_argument("--limit", type=int, default=20, help="仅返回一页，1–100，默认 20")
        elif cmd == "clip":
            p.add_argument("--item", required=True, help="search 返回的场景 ID")
            p.add_argument("--asset", choices=ASSETS, default="visual", help="默认 visual 真彩色，nir 近红外，scl 分类")
            p.add_argument("-o", "--out", type=Path, required=True, help="新 .tif 文件")
        elif cmd == "series":
            p.add_argument("--spot", nargs=5, action="append", default=[], metavar=("NAME", "S", "W", "N", "E"),
                           help="要看的地块，可重复。另放一块旁边没变的作对照")
            p.add_argument("--dates", nargs=2, required=True, metavar=("START", "END"), help="起止日期，可跨多年")
            p.add_argument("--months", type=int, nargs="+", help="只取这些月份，如 6 7 8")
            p.add_argument("--max-cloud", type=float, default=20, help="整景云量上限，默认 20")
            p.add_argument("--limit", type=int, default=24, help="最多读几期，默认 24")
        else:
            p.add_argument("lat", type=float)
            p.add_argument("lon", type=float)
            p.add_argument("--month", required=True, help="2022–2024 年，格式 YYYY-MM")
            p.add_argument("--cache", type=Path, default=horizon.CACHE.parent)
            p.add_argument("--offline", action="store_true", help="只检查已有缓存")
            p.add_argument("--path-only", action="store_true", help="仅打印文件路径，便于传给 --mask")
    a = parser.parse_args()
    try:
        if not 1 <= a.timeout <= 300:
            raise ValueError("--timeout 须为 1–300 秒")
        if a.cmd == "search":
            result = search(a.bbox, a.dates, a.limit, a.timeout)
        elif a.cmd == "clip":
            result = clip(a)
        elif a.cmd == "series":
            if not 2 <= a.limit <= 100 or a.months and not all(1 <= m <= 12 for m in a.months):
                raise ValueError("--limit 为 2–100，--months 为 1–12")
            result = series(a)
        else:
            result = jrc(a)
            if a.path_only:
                print(result["path"])
                return
        print(json.dumps(result, ensure_ascii=False, allow_nan=False))
    except (OSError, ValueError, KeyError, TypeError, AttributeError, ArithmeticError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
