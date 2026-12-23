#!/usr/bin/env python3
"""生成可编辑的候选机位。可用区域网格、CSV、GeoJSON 线与岸界，或分类栅格的临水像元。"""
import csv
import itertools
import json
import math
import sys
from bisect import bisect_right
from dataclasses import asdict, dataclass, replace
from pathlib import Path

import geo


@dataclass(frozen=True)
class Site:
    lat: float
    lon: float
    source_id: str
    name: str = ""
    along_m: float = None
    axis_deg: float = None
    offset_m: float = None
    look_deg: float = None


def bbox_ok(bbox):
    s, w, n, e = bbox
    if not (-90 < s < n < 90 and -180 <= w < e <= 180):
        raise ValueError("--bbox 顺序为南 西 北 东，跨 180° 时可分成两个范围")
    return bbox


def inside(lat, lon, bbox):
    return not bbox or bbox[0] <= lat <= bbox[2] and bbox[1] <= lon <= bbox[3]


def grid(bbox, spacing):
    """Centres of cells. Recompute column count per parallel."""
    s, w, n, e = bbox_ok(bbox)
    dy = math.degrees(spacing/geo.R)
    rows = max(1, math.ceil((n-s)/dy))
    for j in range(rows):
        lat = n-(j+.5)*(n-s)/rows
        cols = max(1, math.ceil((e-w)*math.cos(math.radians(lat))/dy))
        for i in range(cols):
            yield Site(lat, w+(i+.5)*(e-w)/cols, "grid")


def csv_sites(path):
    with path.open(encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        if not {"lat", "lon"}.issubset(reader.fieldnames or []):
            raise ValueError("--sites 需要带 lat,lon 表头的 CSV，可另加 name 和 source_id")
        for row in reader:
            try:
                pos = geo.point(float(row["lat"]), float(row["lon"]))
                params = [float(row[k]) if row.get(k) else None
                          for k in ("along_m", "axis_deg", "offset_m", "look_deg" if "look_deg" in row else "heading_deg")]
                if None in row or not all(v is None or math.isfinite(v) for v in params):
                    raise ValueError
            except (TypeError, ValueError) as exc:
                raise ValueError(f"{path.name} 第 {reader.line_num} 行需要有效的 lat,lon 和数值列") from exc
            yield Site(*pos, row.get("source_id") or f"row/{reader.line_num}", row.get("name") or "", *params)


def position(xy):
    if not isinstance(xy, (list, tuple)) or len(xy) < 2:
        raise ValueError("GeoJSON 坐标应为 [经度, 纬度]")
    return geo.point(float(xy[1]), float(xy[0]))


class Path2D:
    """Local flat copy of a line, enough to compare directions a few hundred metres apart."""

    def __init__(self, line):
        points = [position(p) for p in line]
        lat0, lon0 = points[0]
        ky = math.radians(geo.R)
        kx = ky*math.cos(math.radians(lat0))
        self.xy, self.chain = [(0., 0.)], [0.]
        for lat, lon in points[1:]:
            p = ((lon-lon0+180) % 360-180)*kx, (lat-lat0)*ky
            step = math.dist(p, self.xy[-1])
            if step > 1.e-6:
                self.xy.append(p)
                self.chain.append(self.chain[-1]+step)

    def at(self, t):
        t = min(max(t, 0), self.chain[-1])
        i = min(bisect_right(self.chain, t), len(self.chain)-1)
        (x, y), (u, v) = self.xy[i-1], self.xy[i]
        f = (t-self.chain[i-1])/(self.chain[i]-self.chain[i-1])
        return x+f*(u-x), y+f*(v-y)

    def direction(self, t):
        (x, y), (u, v) = self.at(t-10), self.at(t+10)
        return math.degrees(math.atan2(u-x, v-y))

    def bends(self, t, rules):
        """Unknown past the end of a way, which often just continues as another one."""
        here = self.direction(t)
        return all(t+ahead > self.chain[-1] or low <= geo.delta(self.direction(t+ahead), here) <= high
                   for ahead, low, high in rules)


def both_ways(line, spacing, offsets, source_id, name, rules):
    """Every place once per direction of travel. Chainage still counts from the first point."""
    for reverse in (False, True):
        path = line[::-1] if reverse else line
        flat = Path2D(path)
        total = None
        rows = along_line(path, spacing, offsets, source_id, name)
        if reverse:
            rows = list(rows)
            total = rows[-1].along_m if position(line[0]) != position(line[-1]) else flat.chain[-1]
        for site in rows:
            if flat.bends(site.along_m, rules):
                yield replace(site, along_m=round(total-site.along_m, 3)) if reverse else site


def on_ground(source, rules, dem):
    """Keep sites whose surroundings lie the given number of metres above or below them."""
    source = iter(source)
    while batch := list(itertools.islice(source, 1024)):
        if any(s.axis_deg is None for s in batch):
            raise ValueError("--ground 要有行进方向，用于 --features 的线，或带 axis_deg 列的 --sites")
        spots = [[(s.lat, s.lon)]+[geo.project((s.lat, s.lon), s.axis_deg+b, d) for b, d, _, _ in rules]
                 for s in batch]
        if hasattr(dem, "sample_array"):
            lat, lon = dem.np.moveaxis(dem.np.array(spots), 2, 0)
            heights = dem.sample_array(lat, lon).tolist()
        else:
            heights = [[dem.sample(*p) for p in row] for row in spots]
        for site, (here, *around) in zip(batch, heights):
            if all(low <= z-here <= high for z, (_, _, low, high) in zip(around, rules)):
                yield site


def along_line(line, spacing, offsets, source_id, name):
    """Keep constant chainage over bends. Include the last end of open ways."""
    if len(line) < 2:
        raise ValueError("线几何至少需要两个端点")
    first = prev = position(line[0])
    chain, next_at, bearing = 0., 0., None
    for point in line[1:]:
        end = position(point)
        length = geo.distance(prev, end)
        if length < 1.e-6:
            continue
        initial = geo.bearing(prev, end)
        while next_at < chain+length-1.e-6:
            p = geo.project(prev, initial, max(0, next_at-chain))
            axis = geo.bearing(p, end) if chain+length-next_at > .001 else initial
            for d in offsets:
                q = geo.project(p, axis+math.copysign(90, d), abs(d)) if d else p
                yield Site(*q, source_id, name, round(next_at, 3), round(axis, 6) % 360, d)
            next_at += spacing
        chain += length
        bearing = (geo.bearing(end, prev)+180) % 360
        prev = end
    if bearing is None:
        raise ValueError(f"{source_id} 没有非零长度的线段")
    if prev != first:
        for d in offsets:
            q = geo.project(prev, bearing+math.copysign(90, d), abs(d)) if d else prev
            yield Site(*q, source_id, name, round(chain, 3), round(bearing, 6) % 360, d)


def feature_sites(path, spacing, offsets, directed=False, rules=()):
    """GeoJSON from overpass.py keeps discontinuous ways as separate parts."""
    if path.stat().st_size > 128 << 20:
        raise ValueError("GeoJSON 大于 128 MiB，可分区导出或改用流式 --sites CSV")
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if data.get("type") == "FeatureCollection":
        features = data["features"]
    elif data.get("type") == "Feature":
        features = [data]
    else:
        features = [{"geometry": data}]
    for i, f in enumerate(features, 1):
        attrs = f.get("properties") or {}
        source = str(attrs.get("osm_id") or attrs.get("source_id") or f.get("id") or f"feature/{i}")
        name = str(attrs.get("name") or attrs.get("ref") or "")
        geom = f.get("geometry") or {}
        kind, coords = geom.get("type"), geom.get("coordinates")
        if kind in ("Point", "MultiPoint"):
            if attrs.get("geometry_hint") == "bbox_center":
                raise ValueError(f"{source} 只有包围框中心，沿线采样可用 Overpass 的 out geom")
            if directed:
                raise ValueError(f"{source} 是点，没有道路方向。沿路筛选和 --view 用于线")
            for p in ([coords] if kind == "Point" else coords):
                yield Site(*position(p), source, name)
            continue
        if kind == "LineString":
            lines = [coords]
        elif kind in ("Polygon", "MultiLineString"):
            lines = coords
        elif kind == "MultiPolygon":
            lines = (line for polygon in coords for line in polygon)
        else:
            raise ValueError("需要 GeoJSON 点、线或面边界，原始 Overpass JSON 可用 overpass.py --input 转换")
        for line in lines:
            if directed:
                yield from both_ways(line, spacing, offsets, source, name, rules)
            else:
                yield from along_line(line, spacing, offsets, source, name)


def shore_sites(path, bbox, spacing, water, land, near_m=None):
    """Read a halo on every side, including across processing blocks."""
    from terrain import optional, xy
    np, rio = optional("numpy"), optional("rasterio")
    from rasterio.warp import transform, transform_bounds

    if not path.is_file():
        raise ValueError("--mask 需要本地分类 GeoTIFF")
    if set(water) & set(land):
        raise ValueError("--water 和 --land 的像元值不能重叠")
    with rio.open(path, driver="GTiff") as ds:
        tr = ds.transform
        if not ds.crs or tr.b or tr.d or tr.a <= 0 or tr.e >= 0:
            raise ValueError("分类 GeoTIFF 须带坐标系且正北向上")
        left, top, right, bottom = 0, 0, ds.width, ds.height
        if bbox:
            south, west, north, east = bbox
            native = transform_bounds("EPSG:4326", ds.crs, west, south, east, north)
            a, b = xy(~tr, native[0], native[3])
            c, d = xy(~tr, native[2], native[1])
            left, top = max(0, math.floor(a)), max(0, math.floor(b))
            right, bottom = min(right, math.ceil(c)), min(bottom, math.ceil(d))
            if right <= left or bottom <= top:
                raise ValueError("--bbox 与分类栅格不相交")
        midx, midy = xy(tr, (left+right)/2, (top+bottom)/2)
        lng, lat = transform(ds.crs, "EPSG:4326", [midx, midx+tr.a, midx], [midy, midy, midy+tr.e])
        centres = list(zip(lat, lng))
        dx_m, dy_m = (geo.distance(centres[0], p) for p in centres[1:])
        sx, sy = (max(1, round(spacing/d)) for d in (dx_m, dy_m))
        rx, ry = (max(1, round(near_m/d)) if near_m else 1 for d in (dx_m, dy_m))
        if max(rx, ry) > 512:
            raise ValueError("--near-water-m 超过 512 个像元，请缩小邻域或改用较粗的栅格")
        if max(sx, sy) > 2048:
            raise ValueError("间距超过 2048 个像元，可减小 --spacing-m 或使用较粗分辨率的分类图")
        # Integer multiples keep cells aligned at block boundaries.
        block_w, block_h = max(1, 1024//sx)*sx, max(1, 1024//sy)*sy
        for y in range(top, bottom, block_h):
            rows = min(bottom-y, block_h)
            for x in range(left, right, block_w):
                cols = min(right-x, block_w)
                win = rio.windows.Window(x-rx, y-ry, cols+2*rx, rows+2*ry)
                raw = ds.read(1, window=win, boundless=True, masked=True)
                valid = ~np.ma.getmaskarray(raw)
                wet = np.isin(raw.data, water) & valid
                # A summed-area table avoids repeatedly scanning overlapping windows.
                sums = np.pad(wet, ((1, 0), (1, 0))).cumsum(0, dtype=np.int32)
                sums.cumsum(1, out=sums)
                h, w = 2*ry+1, 2*rx+1
                adjacent = (sums[h:, w:]-sums[:-h, w:]-sums[h:, :-w]+sums[:-h, :-w]) > 0
                adjacent &= valid[ry:-ry, rx:-rx] & np.isin(raw.data[ry:-ry, rx:-rx], land)
                iy, ix = np.nonzero(adjacent)
                if bbox and len(iy):
                    # Filter before thinning. A bin's first pixel may be
                    # outside the geographic box while the next is inside.
                    eligible = np.empty(len(iy), dtype=bool)
                    for start in range(0, len(iy), 65536):
                        sl = slice(start, start+65536)
                        lon, lat = xy(tr, x+ix[sl]+.5, y+iy[sl]+.5)
                        if ds.crs != rio.crs.CRS.from_epsg(4326):
                            lon, lat = map(np.asarray, transform(ds.crs, "EPSG:4326", lon, lat))
                        eligible[sl] = (lat >= south) & (lat <= north) & (lon >= west) & (lon <= east)
                    iy, ix = iy[eligible], ix[eligible]
                if not len(iy):
                    continue
                bins = (iy//sy)*math.ceil(cols/sx)+ix//sx
                keep = np.unique(bins, return_index=True)[1]
                px, py = xy(tr, x+ix[keep]+.5, y+iy[keep]+.5)
                lons, lats = transform(ds.crs, "EPSG:4326", px, py)
                for lat, lon in zip(lats, lons):
                    if inside(lat, lon, bbox):
                        yield Site(*geo.point(lat, lon), "shore")


def add_args(p):
    source = p.add_mutually_exclusive_group()
    source.add_argument("--sites", type=Path, help="有 lat,lon 表头的 WGS84 CSV，可带 name、source_id，以及已知朝向 heading_deg")
    source.add_argument("--features", type=Path, help="GeoJSON 的点、道路、岸线或面边界，可接 overpass.py 输出")
    source.add_argument("--mask", type=Path, help="本地分类 GeoTIFF，取与水相邻的陆地像元，需 Rasterio")
    p.add_argument("--bbox", type=float, nargs=4, metavar=("S", "W", "N", "E"),
                   help="WGS84 南 西 北 东，单独给出则铺网格，配文件则筛选落框机位")
    p.add_argument("--spacing-m", type=float, default=250, help="网格、沿线或岸边采样间距，默认 250 米")
    p.add_argument("--offset-m", type=float, nargs="+", help="沿线侧移量，按线方向左负右正，如 -50 0 50")
    p.add_argument("--both-ways", action="store_true",
                   help="沿线每处按来回两个行进方向各给一条，axis_deg 为行进方向。用了 --bend、--ground 时自动如此")
    p.add_argument("--bend", type=float, nargs=3, action="append", metavar=("AHEAD", "MIN", "MAX"),
                   help="沿线筛选，前方多少米处路向转过的角度范围，右正左负，可重复。如前方右弯 --bend 60 10 90")
    p.add_argument("--ground", type=float, nargs=4, action="append", metavar=("BEARING", "DIST", "MIN", "MAX"),
                   help="沿线筛选，相对行进方向某角度、某距离处比路面高多少米，可重复。"
                        "如右侧是坡、左侧是谷 --ground 90 70 0 999 --ground -90 80 -999 -10。会查高程")
    p.add_argument("--water", type=int, nargs="+", help="分类图水体值，默认 2（JRC 月度）")
    p.add_argument("--land", type=int, nargs="+", help="分类图陆地值，默认 1（JRC 月度非水）")
    p.add_argument("--near-water-m", type=float, help="临水方形邻域的半边长，默认 1 像元，取近似米数")


def candidates(args):
    if args.bbox:
        bbox_ok(args.bbox)
    if not .1 <= args.spacing_m <= 1.e7:
        raise ValueError("--spacing-m 须为 0.1 至 10000000 米")
    if args.offset_m and (not args.features or not all(abs(d) < math.pi*geo.R for d in args.offset_m)):
        raise ValueError("--offset-m 适用于 --features 中的线，单位米，如 --offset-m -50 0 50")
    if (args.water or args.land or args.near_water_m is not None) and not args.mask:
        raise ValueError("--water、--land 和 --near-water-m 用于 --mask")
    if args.near_water_m is not None and not 0 < args.near_water_m < math.inf:
        raise ValueError("--near-water-m 须为正，如 --near-water-m 200")
    bends, ground = args.bend or [], args.ground or []
    directed = bool(args.both_ways or bends or ground or getattr(args, "view", None))
    if (args.both_ways or bends) and not args.features or ground and not (args.features or args.sites):
        raise ValueError("--both-ways、--bend 用于 --features 中的线，--ground 也可用于带 axis_deg 的 --sites")
    if not all(0 < a <= 5000 and -180 <= low <= high <= 180 for a, low, high in bends):
        raise ValueError("--bend 写成 前方米数 最小角 最大角，角度右正左负，如 --bend 60 10 90")
    if not all(-360 <= b <= 360 and 0 < d <= 50000 and low <= high for b, d, low, high in ground):
        raise ValueError("--ground 写成 相对方向 距离米 最低 最高，如左侧 80 米处低 10 米以上 --ground -90 80 -999 -10")
    if args.sites:
        source = csv_sites(args.sites)
    elif args.features:
        source = feature_sites(args.features, args.spacing_m, args.offset_m or [0.], directed, bends)
    elif args.mask:
        source = shore_sites(args.mask, args.bbox, args.spacing_m, args.water or [2], args.land or [1], args.near_water_m)
    elif args.bbox:
        source = grid(args.bbox, args.spacing_m)
    else:
        raise ValueError("候选来源可用 --bbox 南 西 北 东、--sites、--features 或 --mask")
    source = (site for site in source if inside(site.lat, site.lon, args.bbox))
    dem = None
    if ground:
        import horizon
        dem = horizon.open_dem(args)
        source = on_ground(source, ground, dem)
    found = False
    try:
        for site in source:
            found = True
            yield site
    finally:
        if hasattr(dem, "close"):
            dem.close()
    if not found:
        raise ValueError("未生成候选，请检查输入、范围、采样间距和分类值。空结果不能排除地点")


def main():
    import horizon
    parser = horizon.Parser(description=__doc__+" 输出 CSV，坐标顺序为纬度、经度。只有 --ground 会联网查高程。")
    add_args(parser)
    horizon.add_dem_args(parser.add_argument_group("--ground 用的高程"))
    parser.add_argument("--summary", action="store_true", help="仅统计数量和采样范围，输出 JSON")
    args = parser.parse_args()
    try:
        writer = csv.DictWriter(sys.stdout, list(Site.__annotations__), lineterminator="\n")
        s, w, n, e = 90, 180, -90, -180
        for count, site in enumerate(candidates(args), 1):
            if args.summary:
                s, w, n, e = min(s, site.lat), min(w, site.lon), max(n, site.lat), max(e, site.lon)
            else:
                if count == 1:
                    writer.writeheader()
                writer.writerow(asdict(site))
        if args.summary:
            print(json.dumps({"sites": count, "sample_bbox": [s, w, n, e]}))
    except (OSError, ValueError, KeyError, TypeError, AttributeError, csv.Error, ArithmeticError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
