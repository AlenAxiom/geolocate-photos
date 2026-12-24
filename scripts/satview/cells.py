"""把区域切成互相重叠的方格。格心落在全球统一的格网上，换区域或换描述时旧结果仍能对上号。"""
import json
import math
from dataclasses import dataclass

import geo
import overpass
from sites import csv_sites, position

M = math.pi*geo.R/180  # Metres in one degree of latitude.
HARD_CAP = 2_000_000


def wrap(lon):
    return (lon+180) % 360-180


@dataclass(frozen=True)
class Cell:
    key: str
    lat: float
    lon: float
    size: float
    source_id: str = ""
    name: str = ""

    def half(self):
        """Half the side in degrees of latitude and longitude."""
        return self.size/2/M, self.size/2/(M*math.cos(math.radians(self.lat)))

    def bbox(self):
        """South, west, north, east. West is greater than east where the cell crosses 180°."""
        dy, dx = self.half()
        return self.lat-dy, wrap(self.lon-dx), self.lat+dy, wrap(self.lon+dx)

    def holds(self, lat, lon):
        dy, dx = self.half()
        return abs(lat-self.lat) <= dy and abs(wrap(lon-self.lon)) <= dx


class Lattice:
    """Rows of equal height from pole to pole, each cut into equal columns no wider than the step."""

    def __init__(self, step, size):
        if not (0 < step <= size and size < 200000):
            raise ValueError("--step-m 须为正，且不大于 --cell-m，否则格子之间会漏掉地方")
        self.step, self.size = step, size
        self.rows = math.ceil(180*M/step)
        self.dy = 180/self.rows

    def row(self, lat):
        return min(self.rows-1, max(0, math.floor((lat+90)/self.dy)))

    def lat(self, j):
        return -90+(j+.5)*self.dy

    def columns(self, j):
        # Use the edge nearer the equator, where the columns are widest.
        low = max(0, abs(self.lat(j))-self.dy/2)
        return max(1, math.ceil(360*math.cos(math.radians(low))/self.dy))

    def span(self, j, west, east):
        n = self.columns(j)
        first, last = math.floor((west+180)/360*n), math.floor((east+180)/360*n)
        return n, first, min(last, first+n-1)

    def cell(self, j, i):
        n = self.columns(j)
        return Cell(f"{j}:{i % n}", self.lat(j), wrap(-180+(i % n+.5)*360/n), self.size)

    def count(self, box):
        s, w, n, e = box
        total = 0
        for j in range(self.row(s), self.row(n)+1):
            _, first, last = self.span(j, w, e)
            total += last-first+1
        return total

    def box(self, box):
        """Every point of the box lies within half a step of some returned centre."""
        s, w, n, e = box
        for j in range(self.row(s), self.row(n)+1):
            _, first, last = self.span(j, w, e)
            for i in range(first, last+1):
                yield self.cell(j, i)


def spread(box):
    """User order S W N E. East may be smaller than west for a box across 180°."""
    s, w, n, e = box
    if not (-90 < s < n < 90 and -180 <= w <= 180 and -180 <= e <= 180 and w != e):
        raise ValueError("--bbox 顺序为南 西 北 东。西边大于东边表示跨过 180° 经线")
    return s, w, n, e if e > w else e+360


def around(lat, lon, radius):
    geo.point(lat, lon)
    dy = radius/M
    if abs(lat)+dy >= 89.9:
        raise ValueError("范围太靠近极点")
    dx = radius/(M*math.cos(math.radians(abs(lat)+dy)))
    return lat-dy, lon-dx, lat+dy, lon+min(dx, 179.9)


def unroll(ring):
    """Longitudes made continuous, so a ring drawn across 180° keeps its shape."""
    out = []
    for p in ring:
        lat, lon = position(p)
        if out:
            lon = out[-1][0]+wrap(lon-out[-1][0])
        out.append((lon, lat))
    return out


def shapes(path):
    """Rings grouped by polygon, and open lines, from one GeoJSON file."""
    if path.stat().st_size > 64 << 20:
        raise ValueError("GeoJSON 大于 64 MiB，请先裁小")
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    kind = data.get("type")
    features = data["features"] if kind == "FeatureCollection" else [data] if kind == "Feature" else [{"geometry": data}]
    areas, lines = [], []
    for f in features:
        g = f.get("geometry") or {}
        kind, xy = g.get("type"), g.get("coordinates")
        if kind == "Polygon":
            areas.append([unroll(r) for r in xy])
        elif kind == "MultiPolygon":
            areas += [[unroll(r) for r in polygon] for polygon in xy]
        elif kind in ("LineString", "MultiLineString"):
            lines += [unroll(r) for r in ([xy] if kind == "LineString" else xy)]
        elif kind not in ("Point", "MultiPoint"):
            raise ValueError("GeoJSON 里需要面或线")
    return areas, lines


def near_edge(p, edges, reach):
    """Distance test against edges already known to be close in latitude."""
    dx = reach/(M*max(1.e-6, math.cos(math.radians(p[1]))))
    return any(min(a[0], b[0])-dx <= p[0] <= max(a[0], b[0])+dx and overpass.segment_distance(p, a, b) <= reach
               for a, b in edges)


def polygon(lattice, rings):
    edges = [e for ring in rings for e in zip(ring, ring[1:]+ring[:1]) if e[0] != e[1]]
    if len(edges) < 3:
        raise ValueError("面至少要三个不同的顶点")
    lons, lats = zip(*(p for ring in rings for p in ring))
    reach = lattice.step/math.sqrt(2)*1.01
    pad = reach/M
    w, e = min(lons), max(lons)
    for j in range(lattice.row(max(-89.9, min(lats)-pad)), lattice.row(min(89.9, max(lats)+pad))+1):
        y = lattice.lat(j)
        cuts = sorted(a[0]+(y-a[1])/(b[1]-a[1])*(b[0]-a[0]) for a, b in edges if (a[1] > y) != (b[1] > y))
        close = [(a, b) for a, b in edges if min(a[1], b[1])-pad <= y <= max(a[1], b[1])+pad]
        dx = pad/math.cos(math.radians(y))
        n, first, last = lattice.span(j, w-dx, e+dx)
        for i in range(first, last+1):
            x = -180+(i+.5)*360/n
            if sum(c < x for c in cuts) % 2 or near_edge((x, y), close, reach):
                yield lattice.cell(j, i)


def corridor(lattice, line, width):
    """Cells within the given distance either side of a line."""
    reach = width+lattice.step/math.sqrt(2)*1.01
    for a, b in zip(line, line[1:]):
        length = geo.distance((a[1], wrap(a[0])), (b[1], wrap(b[0])))
        parts = max(1, math.ceil(length/max(2000, 4*reach)))
        ends = [(a[0]+(b[0]-a[0])*k/parts, a[1]+(b[1]-a[1])*k/parts) for k in range(parts+1)]
        for p, q in zip(ends, ends[1:]):
            top = max(abs(p[1]), abs(q[1]))+reach/M
            if top >= 89.9:
                raise ValueError("范围太靠近极点")
            dy, dx = reach/M, reach/(M*math.cos(math.radians(top)))
            box = min(p[1], q[1])-dy, min(p[0], q[0])-dx, max(p[1], q[1])+dy, max(p[0], q[0])+dx
            for cell in lattice.box(box):
                x = cell.lon+360*round((p[0]-cell.lon)/360)
                if overpass.segment_distance((x, cell.lat), p, q) <= reach:
                    yield cell


def capped(source):
    found = {}
    for cell in source:
        found.setdefault(cell.key, cell)
        if len(found) > HARD_CAP:
            raise ValueError(f"格子超过 {HARD_CAP} 个，请缩小区域或调大 --target-m")
    return list(found.values())


def region(a, lattice):
    """Cells for whichever region argument was given. Only counts when the box is far too large."""
    if a.bbox or a.near:
        if a.near and not (a.radius_m and 0 < a.radius_m <= 2.e6):
            raise ValueError("--near 需要 --radius-m 半径，单位米")
        box = spread(a.bbox) if a.bbox else around(*a.near, a.radius_m)
        if lattice.count(box) > HARD_CAP:
            return lattice.count(box), []
        found = lattice.box(box)
        if a.near:
            reach = a.radius_m+lattice.step/math.sqrt(2)
            found = (c for c in found if geo.distance((c.lat, c.lon), a.near) <= reach)
    elif a.area:
        areas, lines = shapes(a.area)
        # overpass.py keeps closed OSM outlines as lines.
        areas += [[line] for line in lines if len(line) > 3 and geo.distance(line[0][::-1], (line[-1][1], wrap(line[-1][0]))) < 1]
        if not areas:
            raise ValueError("--area 需要 GeoJSON 面或首尾相接的线。沿线两侧用 --line")
        found = (c for rings in areas for c in polygon(lattice, rings))
    elif a.line:
        if not (a.width_m and 0 < a.width_m <= 1.e5):
            raise ValueError("--line 需要 --width-m，即线两侧各取多少米")
        areas, lines = shapes(a.line)
        lines += [ring for rings in areas for ring in rings]
        if not lines:
            raise ValueError("--line 需要 GeoJSON 线")
        found = (c for line in lines for c in corridor(lattice, line, a.width_m))
    elif a.sites:
        places = list(csv_sites(a.sites))
        if a.radius_m:
            reach = a.radius_m+lattice.step/math.sqrt(2)
            found = (Cell(c.key, c.lat, c.lon, c.size, s.source_id, s.name) for s in places
                     for c in lattice.box(around(s.lat, s.lon, a.radius_m))
                     if geo.distance((c.lat, c.lon), (s.lat, s.lon)) <= reach)
        else:
            found = (Cell(f"@{s.lat:.6f},{s.lon:.6f}", s.lat, s.lon, lattice.size, s.source_id, s.name) for s in places)
    else:
        return 0, []
    found = capped(found)
    if not found:
        raise ValueError("区域里没有格子，请检查输入")
    return len(found), found


def merge(rows, radius):
    """Keep the best of each neighbourhood. Rows come best first, with cell and score."""
    kept, bins = [], {}
    size = max(radius, 1.)/M
    for row in rows:
        c = row["cell"]
        j = math.floor(c.lat/size)
        host = None
        if radius:
            for jj in (j-1, j, j+1):
                for other in bins.get(jj, ()):
                    if geo.distance((c.lat, c.lon), (other["cell"].lat, other["cell"].lon)) <= radius:
                        host = other
                        break
                if host:
                    break
        if host:
            host["merged"] += 1
            continue
        row["merged"] = 1
        kept.append(row)
        bins.setdefault(j, []).append(row)
    return kept
