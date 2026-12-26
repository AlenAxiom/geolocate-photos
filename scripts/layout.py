#!/usr/bin/env python3
"""由照片里几栋楼的相对位置，在建筑轮廓中找布局相同的院落，给出机位和朝向。需 NumPy。"""
import argparse
import csv
import hashlib
import io
import json
import math
import os
import re
import sys
import tempfile
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import geo
import maptiles
import overpass
from sites import bbox_ok, csv_sites
from terrain import optional

ATLAS = "https://data.source.coop/tge-labs/globalbuildingatlas-lod1"
CREDIT = "GlobalBuildingAtlas LoD1, https://github.com/zhu-xlab/GlobalBuildingAtlas"
COLUMNS = ("lat", "lon", "length", "width", "axis", "height", "fill")
SIDES = ("left", "right", "left-end", "right-end", "center", "open")
M = math.pi*geo.R/180  # Metres in one degree of latitude.
CAP = 9.  # Most a single reading may cost, equal to three tolerances.


# Building outlines -> oriented rectangles.

def rectangles(np, lat, lon):
    """Smallest rectangle along one of the longest walls. Rows are closed rings of equal length."""
    lat0, lon0 = lat[:, :1], lon[:, :1]
    y = (lat-lat0)*M
    x = (lon-lon0)*M*np.cos(np.radians(lat0))
    dx, dy = np.diff(x), np.diff(y)
    size = np.hypot(dx, dy)
    walls = np.argsort(-size, axis=1)[:, :12]
    row = np.arange(len(x))[:, None]
    span = np.maximum(size[row, walls], 1.e-9)
    c, s = dx[row, walls]/span, dy[row, walls]/span
    u = c[:, :, None]*x[:, None]+s[:, :, None]*y[:, None]
    v = c[:, :, None]*y[:, None]-s[:, :, None]*x[:, None]
    a, b = np.ptp(u, axis=2), np.ptp(v, axis=2)
    best = (a*b).argmin(axis=1)
    row = row[:, 0]
    a, b, c, s = a[row, best], b[row, best], c[row, best], s[row, best]
    mu = (u[row, best].max(axis=1)+u[row, best].min(axis=1))/2
    mv = (v[row, best].max(axis=1)+v[row, best].min(axis=1))/2
    area = abs((x[:, :-1]*y[:, 1:]-x[:, 1:]*y[:, :-1]).sum(axis=1))/2
    axis = np.degrees(np.arctan2(c, s))+np.where(b > a, 90, 0)  # Clockwise from north.
    return np.stack((lat0[:, 0]+(mu*s+mv*c)/M,
                     lon0[:, 0]+(mu*c-mv*s)/M/np.cos(np.radians(lat0[:, 0])),
                     np.maximum(a, b), np.minimum(a, b), axis % 180, np.zeros(len(a)),
                     area/np.maximum(a*b, 1.e-9)), axis=1)


def from_wkb(np, column, heights):
    """Outer rings of little-endian WKB polygons, handled in groups of equal vertex count."""
    blob = column.combine_chunks() if hasattr(column, "combine_chunks") else column
    raw = np.frombuffer(blob.buffers()[2], dtype=np.uint8)
    at = np.frombuffer(blob.buffers()[1], dtype=np.int32)[blob.offset:blob.offset+len(blob)+1].astype(np.int64)
    start, size = at[:-1], np.diff(at)
    ok = size >= 13+64
    ok[ok] = (raw[start[ok]] == 1) & (raw[start[ok]+1] == 3) & (raw[start[ok]+2] == 0)
    count = np.zeros(len(start), dtype=np.int64)
    count[ok] = raw[start[ok][:, None]+np.arange(9, 13)].copy().view("<u4")[:, 0]
    ok &= (count >= 4) & (count <= 400) & (13+count*16 <= size)
    out = []
    for n in np.unique(count[ok]):
        rows = np.flatnonzero(ok & (count == n))
        for part in np.array_split(rows, len(rows)*int(n)//400000+1):
            ring = raw[start[part][:, None]+np.arange(13, 13+16*n)].copy().view("<f8").reshape(-1, n, 2)
            box = rectangles(np, ring[:, :, 1], ring[:, :, 0])
            box[:, 5] = np.nan_to_num(heights[part])
            out.append(box)
    return np.concatenate(out) if out else np.zeros((0, len(COLUMNS)))


NUMBER = r"(?:\d+(?:\.\d*)?|\.\d+)"
UNITS = {"m": 1, "cm": .01, "mm": .001}


def tall(tags):
    """Height in metres, else three metres per storey, else 0. The whole text must make sense, a range does not."""
    text = str(tags.get("height", "")).strip().lower()
    if m := re.fullmatch(rf"({NUMBER})\s*(m|cm|mm)?", text):
        return float(m[1])*UNITS.get(m[2], 1)
    # 100 ft or 40'6", as in the OSM documentation.
    if m := re.fullmatch(rf"""({NUMBER})\s*(?:ft|feet|['′’])\s*(?:({NUMBER})\s*(?:["″”]|''|in)?)?""", text):
        return (float(m[1])+float(m[2] or 0)/12)*.3048
    levels = str(tags.get("building:levels", "")).strip()
    return float(levels)*3 if re.fullmatch(NUMBER, levels) else 0.


def outlines(tags, geometry):
    """Closed outer rings of one feature, and how many of its pieces do not close.

    A building relation keeps its outline in the pieces it was drawn in. They are joined here
    where they share an end point. Other features, such as shores, are taken as they are."""
    kind, xy = geometry.get("type"), geometry.get("coordinates")
    lines = {"Polygon": lambda: xy[:1], "MultiPolygon": lambda: [p[0] for p in xy],
             "LineString": lambda: [xy], "MultiLineString": lambda: xy}.get(kind, list)()
    lines = [[p[:2] for p in line] for line in lines if line]
    rings, loose = [v for v in lines if v[0] == v[-1]], [v for v in lines if v[0] != v[-1]]
    torn = []
    if "building" in tags or "building:part" in tags:
        while loose:
            line = loose.pop()
            while line[0] != line[-1]:
                k = next((k for k, v in enumerate(loose) if line[-1] in (v[0], v[-1])), None)
                if k is None:
                    torn.append(line)
                    break
                more = loose.pop(k)
                line = line+(more if more[0] == line[-1] else more[::-1])[1:]
            else:
                rings.append(line)
    return [r for r in rings if len(r) >= 4], torn


def from_geojson(np, path, torn=None):
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if data.get("type") != "FeatureCollection":
        raise ValueError(f"{path.name} 需要 GeoJSON FeatureCollection，Overpass 结果先用 overpass.py 转换")
    items = [(f.get("properties") or {}, f["geometry"]) for f in data["features"] if f.get("geometry")]
    if any("building" in tags for tags, _ in items):
        items = [(tags, g) for tags, g in items if "building" in tags]
    out, broken = [], 0
    for tags, g in items:
        rings, loose = outlines(tags, g)
        broken += bool(loose)
        for ring in rings:
            lon, lat = np.array(ring, dtype=float).T
            box = rectangles(np, lat[None], lon[None])
            box[:, 5] = tall(tags)
            out.append(box)
    if broken:
        print(f"{path.name} 有 {broken} 栋建筑的外环断开、接不上，没有读入", file=sys.stderr)
        if torn is not None:
            torn.append(broken)
    return np.concatenate(out) if out else np.zeros((0, len(COLUMNS)))


def load(np, paths, torn=None):
    """All outlines as rectangles. The numbers of buildings left out because of a gap go to torn."""
    parts = []
    for path in paths:
        if path.suffix.lower() == ".npz":
            with np.load(path, allow_pickle=False) as data:
                if "buildings" not in data or data["buildings"].shape[1:] != (len(COLUMNS),):
                    raise ValueError(f"{path.name} 不是 layout.py fetch 的输出")
                parts.append(data["buildings"])
        else:
            parts.append(from_geojson(np, path, torn))
    rows = np.concatenate(parts)
    if not len(rows):
        raise ValueError("没有读到建筑轮廓。数据漏绘也会这样，不能据此排除地点")
    return rows


# Reading a few city-sized boxes out of the public GeoParquet files.

class Remote(io.RawIOBase):
    """Seekable view of an HTTPS file. Only the requested byte ranges are transferred."""

    def __init__(self, url, timeout, size=None):
        self.url, self.timeout, self.at, self.used = url, timeout, 0, 0
        self.size = size or int(self.open(method="HEAD").headers["Content-Length"])

    def open(self, method="GET", **headers):
        headers["User-Agent"] = "GeolocatePhotosSkill/1.0 (building footprints excerpt)"
        for attempt in range(3):
            try:
                return urllib.request.urlopen(urllib.request.Request(self.url, headers=headers, method=method),
                                              timeout=self.timeout)
            except urllib.error.HTTPError as exc:
                if exc.code < 500 and exc.code != 429 or attempt == 2:
                    raise
            except OSError:
                if attempt == 2:
                    raise
            time.sleep(1+2*attempt)

    def readable(self):
        return True

    def seekable(self):
        return True

    def tell(self):
        return self.at

    def seek(self, offset, whence=0):
        self.at = (0, self.at, self.size)[whence]+offset
        return self.at

    def read(self, count=-1):
        count = self.size-self.at if count is None or count < 0 else min(count, self.size-self.at)
        if count <= 0:
            return b""
        with self.open(Range=f"bytes={self.at}-{self.at+count-1}") as r:
            if r.status != 206:
                raise ValueError("服务器没有按范围返回，已停止，以免下载整个文件")
            data = r.read()
        if len(data) != count:
            raise ValueError("建筑数据下载不完整，请重试")
        self.at += count
        self.used += count
        return data


def tile_name(lat, lon):
    """Files cover 5 degrees and are named west_north_east_south."""
    south, west = math.floor(lat/5)*5, math.floor(lon/5)*5

    def ew(v):
        return f"{'w' if v < 0 else 'e'}{abs(v):03}"

    def ns(v):
        return f"{'s' if v < 0 else 'n'}{abs(v):02}"
    return f"{ew(west)}_{ns(south+5)}_{ew(west+5)}_{ns(south)}.parquet"


def boxes(a):
    if a.places:
        rows = [("" if s.name is None else s.name, s.lat, s.lon) for s in csv_sites(a.places)]
        if not 0 < a.km <= 60:
            raise ValueError("--km 是半边长，须在 (0,60]")
        out = []
        for name, lat, lon in rows:
            dy = a.km*1000/M
            dx = dy/math.cos(math.radians(lat))
            out.append((name, bbox_ok((lat-dy, lon-dx, lat+dy, lon+dx))))
        return out
    return [("", bbox_ok(a.bbox))]


def fetch(a):
    np, pq = optional("numpy"), optional("pyarrow.parquet")
    if a.out.exists():
        raise ValueError(f"输出文件已存在 {a.out}")
    areas = boxes(a)
    files = {}
    for _, (s, w, n, e) in areas:
        for i in range(math.floor(s/5), math.floor(n/5)+1):
            for j in range(math.floor(w/5), math.floor(e/5)+1):
                files.setdefault(tile_name(i*5, j*5), []).append((s, w, n, e))
    jobs, plan, size, cached = [], [], 0, 0
    keys = ("bbox.xmin", "bbox.ymin", "bbox.xmax", "bbox.ymax")

    def footer(name):
        path = a.cache/name/"footer"
        if path.is_file():
            return pq.read_metadata(path)
        if a.offline:
            raise ValueError(f"--offline 缺少缓存 {path}")
        try:
            meta = pq.ParquetFile(Remote(f"{a.source}/{name}", a.timeout)).metadata
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return None
            raise ValueError(f"取建筑数据失败 HTTP {exc.code}") from exc
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(f".{os.getpid()}.tmp")
        meta.write_metadata_file(tmp)
        tmp.replace(path)
        return meta
    with ThreadPoolExecutor(6) as pool:
        found = list(pool.map(footer, files))
    for (name, wanted), meta in zip(files.items(), found):
        if meta is None:
            print(f"{name} 不存在，这一片没有数据", file=sys.stderr)
            continue
        columns = [meta.row_group(0).column(k).path_in_schema for k in range(meta.num_columns)]
        at = [columns.index(k) for k in keys]
        for g in range(meta.num_row_groups):
            group = meta.row_group(g)
            stats = [group.column(k).statistics for k in at]
            if any(x is None or not x.has_min_max for x in stats) or any(
                    stats[0].min <= e and stats[2].max >= w and stats[1].min <= n and stats[3].max >= s
                    for s, w, n, e in wanted):
                path = a.cache/name/f"{g}.npy"
                jobs.append((name, meta, g, wanted, path))
                if path.is_file():
                    cached += 1
                else:
                    size += sum(group.column(columns.index(k)).total_compressed_size for k in ("height", "geometry"))
        plan.append(name)
    report = {"files": plan, "row_groups": len(jobs), "cached": cached, "download_mb": round(size/1e6, 1), "source": CREDIT}
    if a.dry_run:
        return report
    if size > a.max_mb*1e6:
        raise ValueError(f"约需下载 {size/1e6:.0f} MB，超过 --max-mb {a.max_mb}。可减少地点、缩小 --km 或调高上限")

    def work(job):
        name, meta, g, wanted, path = job
        if path.is_file():
            box = np.load(path, allow_pickle=False)
        elif a.offline:
            raise ValueError(f"--offline 缺少缓存 {path}")
        else:
            # The size only matters for reading a footer, which is already here.
            f = Remote(f"{a.source}/{name}", a.timeout, 1 << 50)
            part = pq.ParquetFile(f, metadata=meta).read_row_group(g, columns=["height", "geometry"])
            box = from_wkb(np, part.column("geometry"), part.column("height").to_numpy())
            tmp = path.with_suffix(f".{os.getpid()}.tmp")
            with tmp.open("wb") as out:
                np.save(out, box)
            tmp.replace(path)
        keep = np.zeros(len(box), dtype=bool)
        for s, w, n, e in wanted:
            keep |= (box[:, 0] >= s) & (box[:, 0] <= n) & (box[:, 1] >= w) & (box[:, 1] <= e)
        return box[keep]
    with ThreadPoolExecutor(6) as pool:
        parts = list(pool.map(work, jobs))
    rows = np.concatenate(parts) if parts else np.zeros((0, len(COLUMNS)))
    rows = rows[(rows[:, 2] >= 6) & (rows[:, 3] >= 3)]
    if not len(rows):
        raise ValueError("范围内没有建筑轮廓。数据漏绘也会这样，不能据此排除地点")
    save(a.out, lambda f: np.savez_compressed(f, buildings=rows))
    return dict(report, buildings=len(rows), out=str(a.out))


def save(path, writer):
    """Publish a finished file only, and never replace an existing one."""
    with tempfile.NamedTemporaryFile(dir=path.parent, suffix=path.suffix, delete=False) as f:
        tmp = Path(f.name)
    try:
        with tmp.open("wb") as f:
            writer(f)
        if path.exists():
            raise ValueError(f"输出文件已存在 {path}")
        tmp.chmod(0o644)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


# Photo measurements -> plan seen from the camera.

def table(path, required, optional_columns):
    with path.open(encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        names = set(reader.fieldnames or [])
        if not set(required) <= names or names-set(required)-set(optional_columns):
            raise ValueError(f"{path.name} 的表头需要 {','.join(required)}，可选 {','.join(optional_columns)}")
        return [{k: (v or "").strip() for k, v in r.items()} for r in reader]


def plan(a):
    focal = a.focal or geo.focal_px(a.width, a.fov)
    cx = a.width/2 if a.cx is None else a.cx
    out = []
    for k, r in enumerate(table(a.marks, ("x", "bottom"), ("name", "top", "size", "side", "radius")), 1):
        x, bottom, side = float(r["x"]), float(r["bottom"]), r.get("side") or "center"
        if side not in SIDES:
            raise ValueError(f"side 只能是 {'、'.join(SIDES)}")
        if r.get("top"):
            size, span = float(r.get("size") or a.size or 0), bottom-float(r["top"])
            if size <= 0 or span <= 0:
                raise ValueError("量了 top 的行需要 bottom > top，并用 --size 或 size 列给出这一段的实际高度（米）")
            depth = focal*size/span
        else:
            if a.camera_height is None or a.horizon_y is None or bottom <= a.horizon_y:
                raise ValueError("只有 bottom 的行按地面点计算，需要 --camera-height、--horizon-y，且点在水平线以下")
            depth = focal*a.camera_height/(bottom-a.horizon_y)
        out.append({"name": r.get("name") or str(k), "x": round((x-cx)/focal*depth, 2), "y": round(depth, 2),
                    "side": side, "radius": r.get("radius") or ""})
    if a.out:
        text = io.StringIO()
        w = csv.DictWriter(text, ("name", "x", "y", "side", "radius"), lineterminator="\n")
        w.writeheader()
        w.writerows(out)
        save(a.out, lambda f: f.write(text.getvalue().encode()))
    return {"focal_px": round(focal, 1), "items": out}


def template(path):
    items, clear = [], []
    for k, r in enumerate(table(path, ("x", "y"), ("name", "side", "radius")), 1):
        side, x, y = r.get("side") or "center", float(r["x"]), float(r["y"])
        if side not in SIDES or not (abs(x) <= 2000 and 0 < y <= 2000):
            raise ValueError(f"side 只能是 {'、'.join(SIDES)}，x、y 以相机为原点，y 向前为正，单位米")
        if side == "open":
            clear.append((x, y, float(r.get("radius") or 5)))
        else:
            items.append((r.get("name") or str(k), x, y, side))
    if len(items) < 3 or sum(i[3] != "center" for i in items) < 2:
        raise ValueError("至少要三栋楼，其中两栋标明 side 为 left、right 或 left-end、right-end")
    if len(items) > 20:
        raise ValueError("最多 20 栋楼，可先用错位、间距最有特点的几栋")
    return items, clear


# Search.

class Near:
    """Fixed-radius neighbours on a hashed grid."""

    def __init__(self, np, points, cell):
        self.np, self.points, self.cell = np, points, cell
        self.low = points.min(axis=0)-cell if len(points) else np.zeros(2)
        ij = ((points-self.low)//cell).astype(np.int64)
        self.stride = int(ij[:, 1].max())+3 if len(points) else 3
        key = ij[:, 0]*self.stride+ij[:, 1]
        self.order = np.argsort(key, kind="stable")
        self.key = key[self.order]

    def pairs(self, query):
        """Indices (query, point) for everything in the surrounding cells, before any distance test."""
        np = self.np
        ij = ((query-self.low)//self.cell).astype(np.int64)
        found = []
        for di in (-1, 0, 1):
            row = ij[:, 0]+di
            lo = np.searchsorted(self.key, row*self.stride+np.maximum(ij[:, 1]-1, 0), "left")
            hi = np.searchsorted(self.key, row*self.stride+np.minimum(ij[:, 1]+1, self.stride-1), "right")
            hi = np.where((row >= 0) & (ij[:, 1] >= -1) & (ij[:, 1] < self.stride), np.maximum(hi, lo), lo)
            n = hi-lo
            q = np.repeat(np.arange(len(query)), n)
            start = np.repeat(lo-np.concatenate(([0], np.cumsum(n)[:-1])), n) if len(n) else lo
            found.append((q, self.order[np.arange(len(q))+start]))
        return tuple(np.concatenate(v) for v in zip(*found))


class Finder:
    def __init__(self, a, items, clear, stretch):
        self.np = np = optional("numpy")
        self.a, self.n = a, len(items)
        self.side = [i[3] for i in items]
        self.t = np.array([complex(i[1], i[2]*stretch) for i in items])
        self.clear = [(complex(x, y*stretch), r) for x, y, r in clear]
        self.tol = np.hypot(a.tolerance, a.relative*abs(self.t))
        self.missing = a.missing
        # Both ends of one facade may be measured. Any other two items are two buildings.
        self.facade = {(i, j) for i in range(self.n) for j in range(self.n)
                       if (self.side[i], self.side[j]) in (("right", "left"), ("right-end", "left-end")) and items[i][1] < items[j][1]}
        self.facade |= {(j, i) for i, j in self.facade}
        if self.n-self.missing < 3:
            raise ValueError("扣掉 --missing 后至少要剩三栋能对上的楼")

    def seeds(self):
        """Short, well measured baselines between two oriented corners. One spare pair per missing item."""
        known = [k for k in range(self.n) if self.side[k] != "center"]
        order = sorted(((abs(self.t[i]-self.t[j]) < 15, abs(self.t[i]-self.t[j])+2*(self.tol[i]+self.tol[j]), i, j)
                        for i in known for j in known if i < j))
        chosen, used = [], set()
        for _, _, i, j in order:
            if len(chosen) <= self.missing and not used & {i, j}:
                chosen.append((i, j))
                used |= {i, j}
        for _, _, i, j in order:
            # Not enough disjoint pairs. Overlapping ones still cover most single gaps.
            if len(chosen) <= 2*self.missing and (i, j) not in chosen:
                chosen.append((i, j))
        return chosen

    def tables(self, b):
        """Visible corners. From a right-hand building the body runs right and the depth runs away."""
        np = self.np
        along = np.exp(1j*np.radians(90-b[:, 4]))  # East + i north.
        z = b[:, 1]+1j*b[:, 0]
        out = {"center": (z, np.zeros(len(b), dtype=complex), np.arange(len(b)))}
        # With an end wall towards the camera the same corners are read with length and width exchanged.
        for end, face, wide, deep in (("", along, b[:, 2], b[:, 3]), ("-end", along*1j, b[:, 3], b[:, 2])):
            for side, turn in (("right", 1j), ("left", -1j)):
                z2, d2 = [], []
                for d in (face, -face):
                    z2.append(z-d*wide/2-d*turn*deep/2)
                    d2.append(d)
                out[side+end] = np.concatenate(z2), np.concatenate(d2), np.tile(np.arange(len(b)), 2)
        return out

    def apart(self, k, p, m, at):
        """Whether corner p for item k and corner at for item m can both be right. Unfound items never clash."""
        np = self.np
        (_, d1, own1), (_, d2, own2) = self.table[self.side[k]], self.table[self.side[m]]
        ok = (at < 0) | (own1[p] != own2[at])
        # The body runs from either end of a facade towards the other one.
        return ok | (abs(d1[p]+d2[at]) < 1.e-6) if (k, m) in self.facade else ok

    def lookup(self, near, spots, k, turn, ids):
        """Best corner for item k around each predicted spot that no other item has taken. Cost is in squared tolerances."""
        np = self.np
        z, d, _ = self.table[self.side[k]]
        q, p = near[self.side[k]].pairs(np.stack((spots.real, spots.imag), axis=1))
        off = abs(z[p]-spots[q])/self.tol[k]
        cost = off*off
        if self.side[k] != "center":
            tilt = self.tilt(d[p], turn[q], k)
            cost = np.where(abs(tilt) <= self.a.skew, cost, np.inf)
        good = cost < CAP
        for m in range(self.n):
            if m != k:
                good &= self.apart(k, p, m, ids[q, m])
        q, p, cost = q[good], p[good], cost[good]
        order = np.lexsort((cost, q))
        q, p, cost = q[order], p[order], cost[order]
        first = np.r_[True, q[1:] != q[:-1]] if len(q) else np.zeros(0, dtype=bool)
        index, best = np.full(len(spots), -1), np.full(len(spots), CAP)
        index[q[first]], best[q[first]] = p[first], cost[first]
        return index, best

    def tilt(self, d, turn, k):
        """Degrees between the wall facing the camera and the picture plane."""
        rest = d/turn*(1 if self.side[k].startswith("right") else -1)
        return self.np.degrees(self.np.angle(rest))

    def solve(self, ids, prior=.12):
        """Weighted similarity: world = c + g*template, with |g| pulled gently towards one."""
        np = self.np
        world = np.stack([np.where(ids[:, k] >= 0, self.table[s][0][ids[:, k]] if len(self.table[s][0]) else 0, 0)
                          for k, s in enumerate(self.side)], axis=1)
        w = (ids >= 0)/self.tol**2
        total = w.sum(axis=1)
        mt, mw = (w*self.t).sum(axis=1)/total, (w*world).sum(axis=1)/total
        dt, dw = self.t-mt[:, None], world-mw[:, None]
        spread = (w*abs(dt)**2).sum(axis=1)
        g = (w*dw*dt.conj()).sum(axis=1)/np.maximum(spread, 1.e-9)
        size = np.maximum(abs(g), 1.e-9)
        g *= (spread*size+1/prior**2)/(spread+1/prior**2)/size
        c = mw-g*mt
        res = abs(world-c[:, None]-g[:, None]*self.t)/self.tol
        return c, g, np.where(ids >= 0, res, 0)

    def search(self, b, core):
        np, a = self.np, self.a
        self.table = self.tables(b)
        reach = float(max(self.tol)*3)
        near = {s: Near(np, np.stack((self.table[s][0].real, self.table[s][0].imag), axis=1), reach)
                for s in set(self.side)}
        low, high = 1-a.scale, 1+a.scale
        kept = []
        for i, j in self.seeds():
            base = self.t[j]-self.t[i]
            zi, di, oi = self.table[self.side[i]]
            zj, dj, oj = self.table[self.side[j]]
            wide = abs(base)*high+self.tol[i]+self.tol[j]
            far = Near(np, np.stack((zj.real, zj.imag), axis=1), wide)
            starts = np.flatnonzero(core[oi])
            for part in np.array_split(starts, len(starts)//20000+1):
                q, p = far.pairs(np.stack((zi[part].real, zi[part].imag), axis=1))
                q = part[q]
                v = zj[p]-zi[q]
                slack = (self.tol[i]+self.tol[j])/2
                ok = (abs(v) >= abs(base)*low-slack) & (abs(v) <= abs(base)*high+slack) & (abs(v) > 1)
                q, p, v = q[ok], p[ok], v[ok]
                turn = v/base
                turn /= abs(turn)
                give = a.skew+math.degrees(math.atan2(slack, abs(base)))
                ti, tj = self.tilt(di[q], turn, i), self.tilt(dj[p], turn, j)
                apart = abs((ti-tj+90) % 180-90)
                ok = (abs(ti) <= give) & (abs(tj) <= give) & (apart <= 3*a.parallel) & self.apart(i, q, j, p)
                q, p, v = q[ok], p[ok], v[ok]
                if not len(q):
                    continue
                ids = np.full((len(q), self.n), -1)
                ids[:, i], ids[:, j] = q, p
                g = v/base
                g *= np.clip(abs(g), low, high)/abs(g)
                c = (zi[q]+zj[p])/2-g*(self.t[i]+self.t[j])/2
                for k in sorted((k for k in range(self.n) if k not in (i, j)),
                                key=lambda k: abs(self.t[k]-self.t[i])+abs(self.t[k]-self.t[j])):
                    ids[:, k], _ = self.lookup(near, c+g*self.t[k], k, g/abs(g), ids)
                    ok = (ids >= 0).sum(axis=1)+self.left(k, i, j) >= self.n-self.missing
                    ids = ids[ok]
                    if not len(ids):
                        break
                    c, g, _ = self.solve(ids)
                if not len(ids):
                    continue
                for _ in range(2):
                    for k in range(self.n):
                        ids[:, k], _ = self.lookup(near, c+g*self.t[k], k, g/abs(g), ids)
                    ids = ids[(ids >= 0).sum(axis=1) >= self.n-self.missing]
                    if not len(ids):
                        break
                    c, g, _ = self.solve(ids)
                if len(ids):
                    ids = np.unique(ids, axis=0)
                    kept.append(self.rate(b, ids))
        kept = [k for k in kept if k is not None]
        return kept

    def left(self, k, i, j):
        order = sorted((m for m in range(self.n) if m not in (i, j)),
                       key=lambda m: abs(self.t[m]-self.t[i])+abs(self.t[m]-self.t[j]))
        return len(order)-1-order.index(k)

    def rate(self, b, ids):
        np, a = self.np, self.a
        c, g, res = self.solve(ids)
        turn = g/abs(g)
        there = ids >= 0
        cost = np.where(there, np.minimum(res*res, CAP), CAP).sum(axis=1)
        cost += (np.log(abs(g))/.12)**2
        owner = np.stack([np.where(ids[:, k] >= 0, self.table[s][2][ids[:, k]], -1-k)
                          for k, s in enumerate(self.side)], axis=1)
        tilt = np.stack([np.where(there[:, k], self.tilt(self.table[s][1][ids[:, k]], turn, k), np.nan)
                         if s != "center" else np.full(len(ids), np.nan)
                         for k, s in enumerate(self.side)], axis=1)
        # Rows of one estate are parallel. Doubling the angle ignores which end is seen.
        double = np.exp(2j*np.radians(tilt))
        mean = np.where(np.isnan(tilt), 0, double).sum(axis=1)
        odd = np.degrees(np.angle(double/mean[:, None]))/2
        cost += np.where(np.isnan(tilt), 0, np.minimum((odd/a.parallel)**2, CAP)).sum(axis=1)
        good = (np.diff(np.sort(owner, axis=1), axis=1, prepend=-99) > 0).sum(axis=1)-(~there).sum(axis=1) >= 3
        good &= (abs(g) >= 1-a.scale*1.2) & (abs(g) <= 1+a.scale*1.2)
        if a.heading:
            lo, hi = a.heading
            good &= (90-np.degrees(np.angle(g*1j))-lo) % 360 <= hi-lo
        order = np.flatnonzero(good)
        order = order[np.argsort(cost[order], kind="stable")[:4000]]
        if not len(order):
            return None
        blocked, crowd, indoors = self.surroundings(b, c[order], g[order], ids[order], owner[order])
        cost = cost[order]+3*blocked+crowd
        if a.window:
            cost += np.minimum((indoors/8)**2, CAP)
        return {"score": cost, "camera": c[order], "gain": g[order], "ids": ids[order], "owner": owner[order],
                "residual": (res*self.tol)[order], "blocked": blocked, "indoors": indoors}

    def surroundings(self, b, c, g, ids, owner):
        """Walls across the lines of sight, buildings on ground that should be open, and the camera's own building."""
        np, a = self.np, self.a
        z = b[:, 1]+1j*b[:, 0]
        along = np.exp(1j*np.radians(90-b[:, 4]))
        high = (b[:, 5] == 0) | (b[:, 5] >= a.camera_height-1)
        reach = float(max(abs(self.t))*(1+a.scale*1.2)+max(b[:, 2].max(), 60)/2+20)
        near = Near(np, np.stack((z.real, z.imag), axis=1), reach)
        blocked, crowd = np.zeros(len(c)), np.zeros(len(c))
        indoors = np.full(len(c), 999.)
        for part in np.array_split(np.arange(len(c)), len(c)//200+1):
            q, p = near.pairs(np.stack((c[part].real, c[part].imag), axis=1))
            q = part[q]
            here = self.gap(c[q], z[p], along[p], b[p])
            np.minimum.at(indoors, q, here)
            wall = high[p] & (here > 12) & ~(owner[q] == p[:, None]).any(axis=1)
            qq, pp = q[wall], p[wall]
            for k, side in enumerate(self.side):
                has = ids[qq, k] >= 0
                q2, p2 = qq[has], pp[has]
                target = self.table[side][0][ids[q2, k]]
                hit = self.crosses(c[q2], target, z[p2], along[p2], b[p2])
                count = np.zeros(len(c), dtype=bool)
                count[q2[hit]] = True
                blocked += count
            for spot, radius in self.clear:
                room = self.gap(c[q]+g[q]*spot, z[p], along[p], b[p])
                worst = np.full(len(c), 999.)
                np.minimum.at(worst, q, room)
                crowd += np.where(np.isin(np.arange(len(c)), part), 4*np.clip(1-worst/radius, 0, 1), 0)
        return blocked, crowd, indoors

    def gap(self, spot, z, along, b):
        np = self.np
        d = (spot-z)*along.conj()
        return np.hypot(np.maximum(0, abs(d.real)-b[:, 2]/2), np.maximum(0, abs(d.imag)-b[:, 3]/2))

    def crosses(self, start, end, z, along, b):
        """Segment against rectangle by clipping, stopping short of the target wall."""
        np = self.np
        p, q = (start-z)*along.conj(), (end-z)*along.conj()
        d = q-p
        enter, leave = np.zeros(len(p)), 1-np.minimum(4/np.maximum(abs(d), 1.e-6), 1)
        for a, v, half in ((p.real, d.real, b[:, 2]/2-1), (p.imag, d.imag, b[:, 3]/2-1)):
            v = np.where(abs(v) < 1.e-9, 1.e-9, v)
            t1, t2 = (-half-a)/v, (half-a)/v
            enter, leave = np.maximum(enter, np.minimum(t1, t2)), np.minimum(leave, np.maximum(t1, t2))
        return enter < leave


def search(a):
    np = optional("numpy")
    if not (0 < a.scale <= .5 and 0 < a.tolerance <= 50 and 0 <= a.relative <= .5 and 0 < a.skew <= 45
            and 0 < a.parallel <= 45 and 0 <= a.missing <= 5 and a.top > 0 and a.per_site > 0):
        raise ValueError("检查 --scale、--tolerance、--relative、--skew、--parallel、--missing、--top 和 --per-site 的范围")
    if not a.stretch or not all(.4 <= s <= 2.5 for s in a.stretch):
        raise ValueError("--stretch 应在 0.4–2.5 之间")
    if a.heading:
        lo, hi = a.heading
        if not (0 <= lo <= 360 and 0 <= hi <= 360):
            raise ValueError("--heading 用 0–360 的真方位，跨正北写成如 300 60")
        a.heading = lo, hi if hi > lo else hi+360
    if a.out and a.out.exists():
        raise ValueError(f"输出文件已存在 {a.out}")
    items, clear = template(a.template)
    torn = []
    rows = load(np, a.buildings, torn)
    total = len(rows)
    rows = rows[(rows[:, 2] >= a.length[0]) & (rows[:, 2] <= a.length[1])
                & (rows[:, 3] >= a.depth[0]) & (rows[:, 3] <= a.depth[1])
                & ((rows[:, 5] == 0) | (rows[:, 5] >= a.height[0]) & (rows[:, 5] <= a.height[1]))]
    # The same building may come from two sources or two overlapping boxes.
    _, first = np.unique(np.round(rows[:, :2]*1.e5).astype(np.int64), axis=0, return_index=True)
    rows = rows[np.sort(first)]
    if len(rows) < 3:
        raise ValueError("符合 --length、--depth、--height 的建筑不足三栋，放宽后再试")
    names = [(s.name or "", s.lat, s.lon) for s in csv_sites(a.places)] if a.places else []
    margin = max(math.hypot(x, y) for _, x, y, _ in items)*max(a.stretch)*1.6+150
    step, found, began = .1, [], time.time()
    cells = np.floor(rows[:, :2]/step).astype(np.int64)
    for i, j in np.unique(cells, axis=0):
        lat0, lon0 = (i+.5)*step, (j+.5)*step
        kx = M*math.cos(math.radians(lat0))
        block = rows.copy() if len(rows) < 1000 else rows[
            (abs(rows[:, 0]-lat0) <= step/2+margin/M) & (abs(rows[:, 1]-lon0) <= step/2+margin/kx)]
        core = (np.floor(block[:, :2]/step).astype(np.int64) == (i, j)).all(axis=1)
        local = block.copy()
        local[:, 0], local[:, 1] = (block[:, 0]-lat0)*M, (block[:, 1]-lon0)*kx
        for stretch in a.stretch:
            finder = Finder(a, items, clear, stretch)
            for hit in finder.search(local, core):
                for r in np.argsort(hit["score"], kind="stable")[:300]:
                    c, g = hit["camera"][r], hit["gain"][r]
                    entry = {"score": float(hit["score"][r]), "lat": lat0+c.imag/M, "lon": lon0+c.real/kx,
                             "heading": float(90-np.degrees(np.angle(g*1j))) % 360,
                             "scale": float(abs(g)), "stretch": stretch, "blocked": int(hit["blocked"][r]),
                             "camera_to_building_m": float(hit["indoors"][r]), "items": []}
                    for k, (name, _, _, side) in enumerate(items):
                        at = hit["ids"][r, k]
                        if at < 0:
                            entry["items"].append({"name": name, "found": False})
                            continue
                        z, o = finder.table[side][0][at], block[hit["owner"][r, k]]
                        entry["items"].append({
                            "name": name, "lat": round(lat0+z.imag/M, 6), "lon": round(lon0+z.real/kx, 6),
                            "off_m": round(float(hit["residual"][r, k]), 1), "length": round(float(o[2]), 1),
                            "width": round(float(o[3]), 1), "height": round(float(o[5]), 1)})
                    found.append(entry)
    found.sort(key=lambda r: r["score"])
    best, spots = [], []
    for r in found:
        if len(best) >= a.top:
            break
        here = r["lat"], r["lon"]
        close = [geo.distance(here, p) for p in spots if abs(here[0]-p[0]) < .004]
        if any(d < 25 for d in close) or sum(d < 400 for d in close) >= a.per_site:
            continue
        spots.append(here)
        if names:
            name, lat, lon = min(names, key=lambda n: geo.distance(here, n[1:]))
            r = dict({"place": name}, **r)
        best.append(dict({"rank": len(best)+1}, **{k: round(v, d) if (d := {
            "score": 2, "lat": 6, "lon": 6, "heading": 1, "scale": 3, "camera_to_building_m": 1}.get(k)) else v
            for k, v in r.items()}))
    result = {"buildings": total, "used": len(rows), "seconds": round(time.time()-began, 1),
              "template": [dict(zip(("name", "x", "y", "side"), i)) for i in items],
              "results": best, "note": "分数越低越像，只用来排先后。漏绘的院落不会出现，逐个看卫星图再定。"}
    if torn:
        result["broken_outlines"] = sum(torn)
        result["note"] += f"另有 {sum(torn)} 栋的外环断开、接不上，没有参加比对。"
    if a.out:
        save(a.out, lambda f: f.write(json.dumps(result, ensure_ascii=False, indent=1).encode()))
        for r in best[:10]:
            print(f"{r['rank']:>3} {r['score']:7.2f} {r['lat']:.5f},{r['lon']:.5f} 朝向 {r['heading']:.0f}° {r.get('place', '')}",
                  file=sys.stderr)
        return {"out": str(a.out), "candidates": len(best), "buildings": total, "seconds": result["seconds"]}
    return result


# Contact sheet turned so that the view direction points up, like the photo.

def sheet(a):
    np, image, draw = optional("numpy"), optional("PIL.Image"), optional("PIL.ImageDraw")
    if a.out.exists():
        raise ValueError(f"输出文件已存在 {a.out}")
    data = json.loads(a.results.read_text(encoding="utf-8"))
    wanted = set(a.ranks or range(1, a.top+1))
    rows = [r for r in data["results"] if r["rank"] in wanted]
    if not rows or len(rows) > 40:
        raise ValueError("没有选中候选，或一次超过 40 个")
    if a.template and (not a.template.startswith("https://") or not all(k in a.template for k in ("{z}", "{x}", "{y}"))):
        raise ValueError("--template 需要 HTTPS 地址，含 {z} {x} {y}")
    buildings = load(np, a.buildings) if a.buildings else np.zeros((0, len(COLUMNS)))
    deep = max(i["y"] for i in data["template"])*1.35
    side, columns = a.size, min(a.columns, len(rows))
    scale = side/(deep*1.25)  # Pixels per metre.
    page = image.new("RGB", (columns*side, math.ceil(len(rows)/columns)*(side+18)), "white")
    failed = []
    for n, r in enumerate(rows):
        here, heading = (r["lat"], r["lon"]), math.radians(r["heading"])
        kx = M*math.cos(math.radians(here[0]))

        def px(lat, lon):
            e, north = (lon-here[1])*kx, (lat-here[0])*M
            right, ahead = e*math.cos(heading)-north*math.sin(heading), e*math.sin(heading)+north*math.cos(heading)
            return side/2+right*scale, side*.92-ahead*scale

        def back(x, y):
            right, ahead = (x-side/2)/scale, (side*.92-y)/scale
            e, north = right*math.cos(heading)+ahead*math.sin(heading), ahead*math.cos(heading)-right*math.sin(heading)
            return here[0]+north/M, here[1]+e/kx
        cell = image.new("RGB", (side, side), "#e8e6e0")
        if a.template:
            try:
                cell = picture(np, image, a, back, side, here[0], scale)
            except ValueError as exc:
                failed.append({"rank": r["rank"], "error": str(exc)})
        pen = draw.Draw(cell)
        close = buildings[(abs(buildings[:, 0]-here[0]) < 2*deep/M) & (abs(buildings[:, 1]-here[1]) < 2*deep/kx)]
        for lat, lon, length, width, axis, *_ in close:
            t = math.radians(axis)
            corners = []
            for u, v in ((1, 1), (1, -1), (-1, -1), (-1, 1)):
                e = u*length/2*math.sin(t)+v*width/2*math.cos(t)
                north = u*length/2*math.cos(t)-v*width/2*math.sin(t)
                corners.append(px(lat+north/M, lon+e/kx))
            pen.polygon(corners, outline="#30c8ff" if a.template else "#667", fill=None if a.template else "#b9bcc4")
        for i in r["items"]:
            if i.get("found", True):
                x, y = px(i["lat"], i["lon"])
                pen.ellipse((x-4, y-4, x+4, y+4), outline="black", fill="#ffd21f")
                pen.text((x+6, y-6), "".join(c for c in i["name"] if ord(c) < 128), fill="#ffd21f" if a.template else "black")
        x, y = px(*here)
        pen.polygon(((x, y-9), (x-6, y+6), (x+6, y+6)), fill="#ff3b30", outline="white")
        spot = n % columns*side, n//columns*(side+18)
        page.paste(cell, (spot[0], spot[1]+18))
        draw.Draw(page).text((spot[0]+4, spot[1]+3), f"#{r['rank']}  {r['score']}  {here[0]:.5f},{here[1]:.5f}  {r['heading']:.0f} deg",
                             fill="black")
    kind = {".png": "PNG", ".jpg": "JPEG", ".jpeg": "JPEG"}.get(a.out.suffix.lower())
    if not kind:
        raise ValueError("--out 请用 .png 或 .jpg")
    save(a.out, lambda f: page.save(f, kind))
    return {"out": str(a.out), "ranks": [r["rank"] for r in rows], "failed": failed,
            "note": "每格上方是镜头朝向，红三角是机位，黄点是对上的楼角。"}


def picture(np, image, a, back, side, lat, scale):
    """Map tiles resampled into the turned view."""
    zoom = a.zoom or max(1, min(19, math.ceil(math.log2(2*math.pi*geo.R*math.cos(math.radians(lat))*scale/256))))
    ends = [back(x, y) for x in (0, side) for y in (0, side)]
    lats, lons = zip(*ends)
    meta = maptiles.layout((min(lats), min(lons), max(lats), max(lons)), zoom, a.layer_crs)
    if meta["tiles"] > 64:
        raise ValueError("单格需要的瓦片过多，请降低 --zoom")
    big = image.new("RGB", (meta["width"], meta["height"]))
    root = a.cache/hashlib.sha256(a.template.encode()).hexdigest()[:20]
    spots = [(x, y) for x in range(meta["width"]//256) for y in range(meta["height"]//256)]

    def pull(spot):
        z, x, y = str(zoom), str(meta["x0"]+spot[0]), str(meta["y0"]+spot[1])
        url = a.template.replace("{z}", z).replace("{x}", x).replace("{y}", y)
        return maptiles.load_tile(url, root/z/x/y, a.offline, a.timeout)[0]
    with ThreadPoolExecutor(4) as pool:
        for spot, data in zip(spots, pool.map(pull, spots)):
            big.paste(image.open(io.BytesIO(data)).convert("RGB"), (spot[0]*256, spot[1]*256))

    def at(x, y):
        p = back(x, y)
        u, v = maptiles.world(*(maptiles.gcj(*p) if a.layer_crs == "gcj02" else p), zoom)
        return u-meta["x0"]*256, v-meta["y0"]*256
    o, r, d = at(0, 0), at(side, 0), at(0, side)
    return big.transform((side, side), image.Transform.AFFINE,
                         ((r[0]-o[0])/side, (d[0]-o[0])/side, o[0], (r[1]-o[1])/side, (d[1]-o[1])/side, o[1]),
                         image.Resampling.BILINEAR)


def kml(a):
    data = json.loads(a.results.read_text(encoding="utf-8"))
    features = [overpass.feature("Point", [r["lon"], r["lat"]], {
        "name": f"{r['rank']} {r.get('place', '')}".strip(), "score": r["score"], "heading": r["heading"]})
        for r in data["results"][:a.top]]
    save(a.out, lambda f: f.write(overpass.as_kml(features, "楼群布局候选", CREDIT).encode()))
    return {"out": str(a.out), "points": len(features)}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="command", required=True)
    q = sub.add_parser("fetch", help="从公开的 GlobalBuildingAtlas 只取选定范围的建筑，需 PyArrow")
    where = q.add_mutually_exclusive_group(required=True)
    where.add_argument("--places", type=Path, help="带 lat,lon 表头的 CSV，可另有 name，一次取多座城镇")
    where.add_argument("--bbox", type=float, nargs=4, metavar=("S", "W", "N", "E"))
    q.add_argument("--km", type=float, default=6, help="--places 每处向四周取多远，默认 6")
    q.add_argument("--dry-run", action="store_true", help="只算要下载多少，不取数据")
    q.add_argument("--max-mb", type=float, default=300, help="下载上限，默认 300")
    q.add_argument("--timeout", type=float, default=60)
    q.add_argument("--cache", type=Path, default=Path(tempfile.gettempdir())/"geolocate-buildings",
                   help="已取过的数据块存在这里，同一城市不重复下载")
    q.add_argument("--offline", action="store_true", help="只用缓存")
    q.add_argument("--source", default=ATLAS, help=argparse.SUPPRESS)
    q.add_argument("-o", "--out", type=Path, default=Path("buildings.npz"), help="新 .npz 文件")
    q.set_defaults(run=fetch)
    q = sub.add_parser("plan", help="把照片上量的楼角换算成以相机为原点的俯视位置，离线")
    q.add_argument("marks", type=Path, help="CSV，表头 x,bottom，可选 name,top,size,side,radius。同一楼角处量同样几层的上下沿")
    q.add_argument("--width", type=float, required=True, help="原图宽度，像素")
    lens = q.add_mutually_exclusive_group(required=True)
    lens.add_argument("--fov", type=float, help="水平视场角，度")
    lens.add_argument("--focal", type=float, help="焦距，像素")
    q.add_argument("--cx", type=float, help="光心横坐标，默认图宽一半")
    q.add_argument("--size", type=float, help="top 到 bottom 的实际高度，米。住宅每层约 2.8–3")
    q.add_argument("--camera-height", type=float, help="只有 bottom 的地面点用，镜头离地高度，米")
    q.add_argument("--horizon-y", type=float, help="只有 bottom 的地面点用，水平线纵坐标")
    q.add_argument("-o", "--out", type=Path, help="另存为 search 用的 CSV")
    q.set_defaults(run=plan)
    q = sub.add_parser("search", help="在建筑数据里找同样的布局，离线")
    q.add_argument("template", type=Path, help="CSV，表头 x,y，可选 name,side,radius。相机为原点，x 向右，y 向前，米。"
                   "side：left 楼体向左延伸，量右侧近角；right 相反；山墙朝镜头用 left-end、right-end；"
                   "center 楼中心；open 必须空旷的圆")
    q.add_argument("--buildings", type=Path, nargs="+", required=True, help="fetch 的 .npz 或 GeoJSON，可多个")
    q.add_argument("--places", type=Path, help="同 fetch，用来给结果标最近的地名")
    q.add_argument("--missing", type=int, default=1, help="允许几栋楼在数据里找不到，默认 1")
    q.add_argument("--tolerance", type=float, default=4, help="位置误差的固定部分，米，默认 4")
    q.add_argument("--relative", type=float, default=.05, help="随距离增加的误差比例，默认 0.05")
    q.add_argument("--scale", type=float, default=.2, help="整体尺寸可以差多少，默认 0.2")
    q.add_argument("--stretch", type=float, nargs="+", default=[.85, 1, 1.18],
                   help="前后距离的倍数，焦距没把握时多试几个，默认 0.85 1 1.18")
    q.add_argument("--skew", type=float, default=35, help="楼朝镜头那一面与画面最多偏多少度，默认 35，最大 45")
    q.add_argument("--heading", type=float, nargs=2, metavar=("LO", "HI"), help="镜头真方位的范围，从 LO 顺时针到 HI，如 300 60")
    q.add_argument("--parallel", type=float, default=6, help="各楼彼此平行的误差，度，默认 6。朝向各异时调大")
    q.add_argument("--length", type=float, nargs=2, default=[15, 200], metavar=("LO", "HI"), help="楼长，米")
    q.add_argument("--depth", type=float, nargs=2, default=[5, 40], metavar=("LO", "HI"), help="楼的进深，米")
    q.add_argument("--height", type=float, nargs=2, default=[0, 500], metavar=("LO", "HI"),
                   help="楼高，米。数据里的高度是估计值，未知的不会被筛掉")
    q.add_argument("--camera-height", type=float, default=5, help="低于它的楼不算遮挡，默认 5")
    q.add_argument("--window", action="store_true", help="照片是从楼里拍的，机位旁应有楼")
    q.add_argument("--top", type=int, default=60)
    q.add_argument("--per-site", type=int, default=2, help="400 米内最多留几个机位，默认 2，免得一个小区占满名单")
    q.add_argument("-o", "--out", type=Path, help="另存 JSON，屏幕只显示前 10")
    q.set_defaults(run=search)
    q = sub.add_parser("sheet", help="把候选拼成一张图，每格上方为镜头朝向，需 Pillow")
    q.add_argument("results", type=Path, help="search 的 JSON")
    q.add_argument("--buildings", type=Path, nargs="+", help="叠加楼的轮廓")
    q.add_argument("--template", help="获准使用的 256 像素 HTTPS XYZ 影像模板，不给时只画轮廓")
    q.add_argument("--layer-crs", choices=("wgs84", "gcj02"), default="wgs84")
    q.add_argument("--top", type=int, default=12)
    q.add_argument("--ranks", type=int, nargs="+", help="只画这些名次")
    q.add_argument("--size", type=int, default=360, help="每格像素，默认 360")
    q.add_argument("--columns", type=int, default=4)
    q.add_argument("--zoom", type=int, help="默认按每格大小自动选")
    q.add_argument("--cache", type=Path, default=Path(tempfile.gettempdir())/"geolocate-tiles")
    q.add_argument("--offline", action="store_true")
    q.add_argument("--timeout", type=float, default=20)
    q.add_argument("-o", "--out", type=Path, required=True)
    q.set_defaults(run=sheet)
    q = sub.add_parser("kml", help="把候选导出成 Google Earth 点位")
    q.add_argument("results", type=Path)
    q.add_argument("--top", type=int, default=60)
    q.add_argument("-o", "--out", type=Path, required=True)
    q.set_defaults(run=kml)
    a = p.parse_args()
    try:
        print(json.dumps(a.run(a), ensure_ascii=False, indent=1))
    except (ValueError, OSError, KeyError, TypeError) as exc:
        p.error(str(exc))


if __name__ == "__main__":
    main()
