"""取格子的俯视图。内置来源只收条款允许下载和分析的影像，也可用自己存下的图片。"""
import csv
import hashlib
import json
import math
import threading
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor, as_completed
from http.client import HTTPException
from pathlib import Path

import geo
import maptiles
from satview.cells import M, wrap
from sites import inside
from terrain import optional

MERC = math.pi*6378137  # Half the width of the Web Mercator square, metres.
EARTHVIEW = "https://satellogic-earthview.s3.us-west-2.amazonaws.com/"
PICTURES = (".png", ".jpg", ".jpeg", ".webp", ".tif", ".tiff")

# kb is a typical size of one 256-pixel tile, only for estimates before downloading.
SOURCES = {
    "usgs": dict(
        title="美国本土航片，USGS 预切片底图，约 1.8 米，比 naip 稳", credit="USGS The National Map: Orthoimagery, USDA",
        terms="公有领域，服务说明允许导出瓦片 https://basemap.nationalmap.gov/arcgis/rest/services/USGSImageryOnly/MapServer",
        template="https://basemap.nationalmap.gov/arcgis/rest/services/USGSImageryOnly/MapServer/tile/{z}/{y}/{x}",
        zooms=(12, 16), kb=30, pause=.1, boxes=[(24.4, -125, 49.5, -66.8)]),
    "naip": dict(
        title="美国本土航片 NAIP Plus，约 0.3–1 米，逐张现算，有时很慢或报错", credit="USGS, USDA, The National Map",
        terms="公有领域 https://www.usgs.gov/faqs/what-are-terms-uselicensing-map-services-and-data-national-map",
        template="https://imagery.nationalmap.gov/arcgis/rest/services/USGSNAIPPlus/ImageServer/exportImage"
                 "?bbox={bbox}&bboxSR=3857&imageSR=3857&size=256,256&format=jpg&compressionQuality=60&f=image",
        zooms=(12, 18), kb=17, pause=.1, boxes=[(24.4, -125, 49.5, -66.8)]),
    "hk": dict(
        title="香港地政总署影像，约 0.2–0.6 米", credit="Aerial Photograph from Lands Department, HKSAR Government",
        terms="须署名，地图应用还要放地政总署标志，不得短时间大量请求 https://portal.csdi.gov.hk/csdi-webpage/apidoc/ImageryMapAPI",
        template="https://mapapi.hkmapservice.gov.hk/gs/api/v1.0.0/xyz/imagery/WGS84/{z}/{x}/{y}.png",
        zooms=(12, 19), kb=185, pause=.25, boxes=[(22.13, 113.81, 22.58, 114.46)]),
    "nl": dict(
        title="荷兰航片 PDOK，约 0.25 米", credit="Beeldmateriaal Nederland / PDOK, CC BY 4.0",
        terms="CC BY https://www.pdok.nl/introductie/-/article/pdok-luchtfoto-rgb-open-",
        template="https://service.pdok.nl/hwh/luchtfotorgb/wmts/v1_0/Actueel_orthoHR/EPSG:3857/{z}/{x}/{y}.jpeg",
        zooms=(12, 19), kb=28, pause=.1, boxes=[(50.7, 3.2, 53.7, 7.3)]),
    "gsi": dict(
        title="日本国土地理院写真，约 0.6 米", credit="GSI Japan, seamlessphoto",
        terms="注明出处，没有写明能否批量取，宜小范围 https://maps.gsi.go.jp/development/ichiran.html",
        template=maptiles.GSI, zooms=(14, 18), kb=20, pause=.5, tiles=300, boxes=[(20, 122, 46, 154)]),
    "earthview": dict(
        title="Satellogic EarthView，1 米，2022 年下半年的零散小片", credit="Satellogic EarthView 2022, CC BY 4.0",
        terms="CC BY 4.0 https://registry.opendata.aws/satellogic-earthview/", kb=350, pause=.05),
}


class Stop(ValueError):
    """The server refuses or limits us. Never retried."""


class Pace:
    """At most one new request per interval, shared by all threads."""

    def __init__(self, interval):
        self.interval, self.next, self.lock = interval, 0., threading.Lock()

    def wait(self):
        with self.lock:
            now = time.monotonic()
            at = max(now, self.next)
            self.next = at+self.interval
        time.sleep(at-now)


def blank(np, pixels):
    """A single flat colour is what servers send where they have no picture."""
    return float(pixels.reshape(-1, pixels.shape[-1]).std(axis=0).max()) < 1.5


class Canvas:
    """Pieces of imagery pasted onto one square cell, north up."""

    def __init__(self, cell, side):
        self.np, self.image = optional("numpy"), optional("PIL.Image")
        self.side = side
        dy, dx = cell.half()
        self.corners = [(cell.lat+dy, cell.lon-dx), (cell.lat+dy, cell.lon+dx), (cell.lat-dy, cell.lon-dx)]
        self.page = self.image.new("RGB", (side, side))
        self.mask = self.image.new("L", (side, side))

    def paste(self, picture, to_px):
        """to_px turns latitude and unwrapped longitude into picture pixels."""
        o, r, d = (to_px(*p) for p in self.corners)
        n = self.side
        coeffs = (r[0]-o[0])/n, (d[0]-o[0])/n, o[0], (r[1]-o[1])/n, (d[1]-o[1])/n, o[1]
        kind = self.image.Transform.AFFINE
        # Shrink first when the picture is much finer than the cell, or fine detail aliases.
        ratio = math.hypot(coeffs[0], coeffs[3])
        shrink = max(1, int(ratio/1.5))
        if shrink > 1:
            x0, x1 = sorted((o[0], r[0]+d[0]-o[0]))
            y0, y1 = sorted((o[1], r[1]+d[1]-o[1]))
            box = (max(0, math.floor(x0)-2*shrink), max(0, math.floor(y0)-2*shrink),
                   min(picture.width, math.ceil(x1)+2*shrink), min(picture.height, math.ceil(y1)+2*shrink))
            if box[2]-box[0] < shrink or box[3]-box[1] < shrink:
                return
            picture = picture.crop(box).reduce(shrink)
            coeffs = (coeffs[0]/shrink, coeffs[1]/shrink, (coeffs[2]-box[0])/shrink,
                      coeffs[3]/shrink, coeffs[4]/shrink, (coeffs[5]-box[1])/shrink)
        # Both filters fill exactly the same pixels, so neighbouring pieces meet without a gap.
        solid = picture.getchannel("A") if picture.mode == "RGBA" else self.image.new("L", picture.size, 255)
        mask = solid.transform((n, n), kind, coeffs, self.image.Resampling.NEAREST).point(lambda v: 255 if v > 127 else 0)
        part = picture.convert("RGB").transform((n, n), kind, coeffs, self.image.Resampling.BILINEAR)
        self.page.paste(part, (0, 0), mask)
        self.mask.paste(255, (0, 0), mask)

    def result(self):
        share = float((self.np.asarray(self.mask) > 0).mean())
        if share and blank(self.np, self.np.asarray(self.page)[self.np.asarray(self.mask) > 0][:, None]):
            share = 0.
        return self.page, share


class Source:
    """What every kind of imagery offers the ranker."""
    credit = terms = ""
    downloaded = bytes = 0
    tile_limit = None

    def plan(self, cells):
        """Pieces still to download, megabytes and pieces already on disk."""
        return {"tiles": 0, "tiles_cached": 0, "download_mb": 0.}

    def prepare(self, cells):
        """Fetch what these cells need. Return the keys of cells that failed."""
        return {}

    def side(self, cell, finest=None):
        """Pixels across a cell at the detail the source offers."""
        return min(640, max(8, round(cell.size/max(self.metres(cell), finest or 0))))


class Tiles(Source):
    def __init__(self, a, cell):
        spec = SOURCES.get(a.source) or {}
        self.template = spec.get("template") or a.template
        self.credit = spec.get("credit") or a.credit or ""
        self.terms, self.pause = spec.get("terms", "用户自称获准使用"), spec.get("pause", .1)
        self.kb, self.tile_limit = spec.get("kb", 25), spec.get("tiles")
        self.crs, self.cache, self.offline, self.timeout = a.layer_crs, a.cache, a.offline, a.timeout
        if not spec:
            parts = urllib.parse.urlsplit(self.template)
            if parts.scheme != "https" or not parts.hostname or not all(k in self.template for k in ("{x}", "{y}", "{z}")):
                raise ValueError("--template 为获准使用的 HTTPS XYZ 瓦片地址，需含 {z}、{x}、{y}")
            if refuses(parts.hostname):
                raise ValueError(f"{parts.hostname} 的条款不允许批量取图或缓存，不能用在这里。可改用内置来源或 --images 自己存下的图")
            self.credit = self.credit or parts.hostname
        elif not any(inside(cell.lat, cell.lon, box) for box in spec["boxes"]):
            raise ValueError(f"--source {a.source} 不覆盖 {cell.lat:.3f},{cell.lon:.3f}。{spec['title']}")
        low, high = spec.get("zooms", (1, 20))
        if abs(cell.lat) > 85:
            raise ValueError("网络瓦片只到南北纬约 85°，更高纬度请用 --images 自己的影像")
        # At least about 150 pixels across a cell. One level more costs four times the traffic, and the models see 224.
        best = math.ceil(math.log2(2*MERC*math.cos(math.radians(cell.lat))/cell.size)-.75)
        self.zoom = a.zoom if a.zoom is not None else min(high, max(low, best))
        if not low <= self.zoom <= high:
            raise ValueError(f"--zoom 对这个来源须为 {low}–{high}")
        self.root = a.cache/"xyz"/hashlib.sha256(self.template.encode()).hexdigest()[:20]/str(self.zoom)
        self.id = f"xyz/{hashlib.sha256(self.template.encode()).hexdigest()[:20]}/{self.zoom}/{self.crs}"
        self.open, self.lock, self.gone = OrderedDict(), threading.Lock(), set()

    def metres(self, cell):
        return 2*MERC*math.cos(math.radians(cell.lat))/(256 << self.zoom)

    def shifted(self, cell):
        return maptiles.gcj(cell.lat, cell.lon) if self.crs == "gcj02" else (cell.lat, cell.lon)

    def pixel(self, cell):
        """Tile-pixel position for points near the cell, continuous across 180°."""
        lat, lon = self.shifted(cell)
        x0, _ = maptiles.world(lat, lon, self.zoom)
        size = 256 << self.zoom

        def to_px(y, x):
            return x0+(x-cell.lon)*size/360, maptiles.world(max(-85.05, min(85.05, y+lat-cell.lat)), 0, self.zoom)[1]
        return to_px

    def needs(self, cell):
        to_px, (dy, dx) = self.pixel(cell), cell.half()
        x0, y0 = to_px(cell.lat+dy, cell.lon-dx)
        x1, y1 = to_px(cell.lat-dy, cell.lon+dx)
        top = 1 << self.zoom
        return [(x, y) for y in range(max(0, math.floor(y0/256)), min(top, math.ceil(y1/256)))
                for x in range(math.floor(x0/256), math.ceil(x1/256))]

    def path(self, x, y):
        return self.root/str(x)/str(y)

    def url(self, x, y):
        side = 2*MERC/(1 << self.zoom)
        box = f"{x*side-MERC:.4f},{MERC-(y+1)*side:.4f},{(x+1)*side-MERC:.4f},{MERC-y*side:.4f}"
        return (self.template.replace("{z}", str(self.zoom)).replace("{x}", str(x)).replace("{y}", str(y))
                .replace("{bbox}", box))

    def wanted(self, cells):
        top = 1 << self.zoom
        return sorted({(x % top, y) for c in cells for x, y in self.needs(c)})

    def plan(self, cells):
        spots = self.wanted(cells)
        new = sum(not self.path(*s).is_file() for s in spots)
        return {"tiles": len(spots), "tiles_cached": len(spots)-new, "download_mb": round(new*self.kb/1000, 2)}

    def prepare(self, cells):
        spots = [s for s in self.wanted(cells) if not self.path(*s).is_file()]
        if spots and self.offline:
            raise ValueError(f"--offline 缺少 {len(spots)} 张瓦片")
        failed = {}
        for spot, problem in pull(spots, lambda s, pace: self.fetch(s, pace), Pace(self.pause)):
            failed[spot] = problem
        top = 1 << self.zoom
        self.gone = {s for s, why in failed.items() if why is None}
        bad = {s: why for s, why in failed.items() if why}
        return {c.key: next(bad[s] for s in spot if s in bad) for c in cells
                for spot in [[(x % top, y) for x, y in self.needs(c)]] if bad and any(s in bad for s in spot)}

    def fetch(self, spot, pace):
        pace.wait()
        data, _, new = maptiles.load_tile(self.url(*spot), self.path(*spot), False, self.timeout)
        with self.lock:
            self.downloaded += new
            self.bytes += len(data) if new else 0

    def tile(self, x, y):
        key = x % (1 << self.zoom), y
        if key in self.open:
            self.open.move_to_end(key)
            return self.open[key]
        image = optional("PIL.Image")
        path = self.path(*key)
        picture = None
        if path.is_file():
            with image.open(path) as f:
                picture = f.convert("RGBA" if f.mode in ("RGBA", "LA", "P") else "RGB")
        self.open[key] = picture
        if len(self.open) > 400:
            self.open.popitem(last=False)
        return picture

    def view(self, cell, side):
        spots, to_px = self.needs(cell), self.pixel(cell)
        canvas = Canvas(cell, side)
        x0, y0 = min(x for x, _ in spots), min(y for _, y in spots)
        w, h = max(x for x, _ in spots)-x0+1, max(y for _, y in spots)-y0+1
        whole = canvas.image.new("RGBA", (w*256, h*256))
        for x, y in spots:
            picture = self.tile(x, y)
            if picture is not None:
                whole.paste(picture, ((x-x0)*256, (y-y0)*256))
        if whole.getchannel("A").getextrema() == (255, 255):
            whole = whole.convert("RGB")
        canvas.paste(whole, lambda *p: tuple(v-256*o for v, o in zip(to_px(*p), (x0, y0))))
        return canvas.result()


def refuses(host):
    """Providers whose published terms forbid bulk tiles, caching or automated reading."""
    names = ("google.com", "googleapis.com", "google.cn", "gstatic.com", "autonavi.com", "amap.com", "bdimg.com",
             "baidu.com", "map.bdstatic.com", "arcgisonline.com", "virtualearth.net", "openstreetmap.org")
    return any(host == n or host.endswith("."+n) for n in names)


def pull(items, fetch, pace, workers=4, waits=(2, 8)):
    """Yield (item, None) where the server has nothing, (item, reason) for failures. Stops on refusals."""
    lock, streak, halt = threading.Lock(), [0], threading.Event()

    def one(item):
        for attempt in range(len(waits)+1):
            if halt.is_set():
                return None
            try:
                fetch(item, pace)
                streak[0] = 0
                return None
            except (ValueError, OSError, HTTPException) as exc:
                code = getattr(exc.__cause__, "code", None) or getattr(exc, "code", None)
                if code in (204, 404, 410):
                    return item, None
                if code in (401, 403, 429):
                    halt.set()
                    raise Stop(f"影像服务器拒绝或限流（HTTP {code}）。已下载的都在缓存里，请过一阵再运行同一条命令，"
                               "不要加快或绕过") from exc
                if attempt < len(waits):
                    time.sleep(waits[attempt])
                    continue
                with lock:
                    streak[0] += 1
                    if streak[0] >= 8:
                        halt.set()
                        raise Stop(f"连续 {streak[0]} 张取图失败，先停下。已下载的都在缓存里，可过一阵再试或换来源。{exc}") from exc
                return item, str(exc)
    with ThreadPoolExecutor(workers) as pool:
        jobs = [pool.submit(one, item) for item in items]
        try:
            for job in as_completed(jobs):
                if job.result():
                    yield job.result()
        finally:
            halt.set()
            for job in jobs:
                job.cancel()


# Universal Transverse Mercator, for EarthView pieces.

def utm(lat, lon, zone):
    """Easting and northing on WGS84. Fourth-order series in the third flattening (Krueger)."""
    a, f = 6378137., 1/298.257223563
    n = f/(2-f)
    radius = a/(1+n)*(1+n*n/4+n**4/64)
    alpha = (n/2-2*n*n/3+5*n**3/16+41*n**4/180, 13*n*n/48-3*n**3/5+557*n**4/1440,
             61*n**3/240-103*n**4/140, 49561*n**4/161280)
    e = 2*math.sqrt(n)/(1+n)
    p, d = math.radians(lat), math.radians(wrap(lon-(zone*6-183)))
    t = math.sinh(math.atanh(math.sin(p))-e*math.atanh(e*math.sin(p)))
    xi, eta = math.atan2(t, math.cos(d)), math.atanh(math.sin(d)/math.hypot(1, t))
    east = eta+sum(v*math.cos(2*k*xi)*math.sinh(2*k*eta) for k, v in enumerate(alpha, 1))
    north = xi+sum(v*math.sin(2*k*xi)*math.cosh(2*k*eta) for k, v in enumerate(alpha, 1))
    return 500000+.9996*radius*east, .9996*radius*north+(0 if lat >= 0 else 1.e7)


class EarthView(Source):
    """One-metre squares of 384 m named after the UTM position of their north-west corner."""
    SIDE = 384

    def __init__(self, a, cell):
        spec = SOURCES["earthview"]
        self.credit, self.terms, self.kb, self.pause = (spec[k] for k in ("credit", "terms", "kb", "pause"))
        self.offline, self.timeout = a.offline, a.timeout
        self.root = a.cache/"earthview"
        self.id = "earthview/visual"
        self.lists, self.open, self.lock = {}, OrderedDict(), threading.Lock()
        self.pace = Pace(self.pause)

    def metres(self, cell):
        return 1.

    @staticmethod
    def zone(cell):
        return min(60, int((cell.lon+180)//6)+1), "N" if cell.lat >= 0 else "S"

    def request(self, url, limit, waits=()):
        for wait in (*waits, None):
            self.pace.wait()
            try:
                with urllib.request.urlopen(url, timeout=self.timeout) as f:
                    data = f.read(limit+1)
                break
            except (OSError, HTTPException) as exc:
                code = getattr(exc, "code", None)
                if wait is None or code and code < 500:
                    raise ValueError(f"EarthView 请求失败（{type(exc).__name__} {code or ''}）") from exc
                time.sleep(wait)
        if len(data) > limit:
            raise ValueError("EarthView 响应过大")
        with self.lock:
            self.bytes += len(data)
        return data

    def listing(self, zone, prefix):
        """Every piece whose easting starts with these digits. Kept on disk."""
        path = self.root/"index"/f"{zone}-{prefix}.json"
        if path.is_file():
            return json.loads(path.read_text("utf-8"))
        if self.offline:
            raise ValueError(f"--offline 缺少 EarthView 目录 {zone} {prefix}")
        found, token = {}, None
        for _ in range(50):
            query = {"list-type": 2, "prefix": f"data/tif/zone={zone}/region={prefix}"}
            if token:
                query["continuation-token"] = token
            root = ET.fromstring(self.request(EARTHVIEW+"?"+urllib.parse.urlencode(query), 4 << 20, (2, 8)))
            ns = {"s": root.tag.split("}")[0].strip("{")}
            for item in root.findall("s:Contents", ns):
                key = item.findtext("s:Key", "", ns)
                if key.endswith("_VISUAL.tif"):
                    region = key.split("region=")[1].split("/")[0]
                    # Dates sort as text, so the newest visit wins.
                    if key > found.get(region, ("",))[0]:
                        found[region] = key, int(item.findtext("s:Size", "0", ns))
            token = root.findtext("s:NextContinuationToken", None, ns)
            if not token:
                break
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(found), "utf-8")
        return found

    def needs(self, cell):
        zone, half = self.zone(cell), cell.size/2+8
        label = f"{zone[0]:02}{zone[1]}"
        east, north = utm(cell.lat, cell.lon, zone[0])
        found = []
        for prefix in range(int((east-half-self.SIDE)//1000), int((east+half)//1000)+1):
            key = label, f"{prefix:03}"
            if key not in self.lists:
                self.lists[key] = [(int(r.split("_")[0]), int(r.split("_")[1]), *v) for r, v in self.listing(*key).items()]
            found += [(label, *p) for p in self.lists[key] if p[0] < east+half and p[0]+self.SIDE > east-half
                      and p[1] > north-half and p[1]-self.SIDE < north+half]
        return found

    def path(self, piece):
        return self.root/"tif"/piece[3].rsplit("/", 1)[1]

    def plan(self, cells):
        pieces = {p for c in cells for p in self.needs(c)}
        new = [p for p in pieces if not self.path(p).is_file()]
        return {"tiles": len(pieces), "tiles_cached": len(pieces)-len(new),
                "download_mb": round(sum(p[4] for p in new)/1.e6, 2)}

    def prepare(self, cells):
        pieces = sorted({p for c in cells for p in self.needs(c) if not self.path(p).is_file()})
        if pieces and self.offline:
            raise ValueError(f"--offline 缺少 {len(pieces)} 片 EarthView 影像")
        bad = dict(pull(pieces, self.fetch, self.pace))
        return {c.key: bad[p] for c in cells for p in self.needs(c) if bad.get(p)}

    def fetch(self, piece, pace):
        data = self.request(EARTHVIEW+urllib.parse.quote(piece[3], safe="/="), 4 << 20)
        if len(data) != piece[4]:
            raise ValueError("EarthView 影像不完整")
        path = self.path(piece)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(f".{threading.get_ident()}")
        tmp.write_bytes(data)
        tmp.replace(path)
        with self.lock:
            self.downloaded += 1

    def view(self, cell, side):
        canvas, image = Canvas(cell, side), optional("PIL.Image")
        zone = self.zone(cell)[0]
        for piece in self.needs(cell):
            path = self.path(piece)
            if path not in self.open and path.is_file():
                with image.open(path) as f:
                    self.open[path] = f.convert("RGB")
                if len(self.open) > 60:
                    self.open.popitem(last=False)
            picture = self.open.get(path)
            if picture is None:
                continue

            def to_px(lat, lon, piece=piece):
                x, y = utm(lat, lon, zone)
                return x-piece[1], piece[2]-y
            canvas.paste(picture, to_px)
        return canvas.result()


class Folder(Source):
    """Pictures the user already has. Positions come from maptiles.py, GeoTIFF tags or images.csv."""

    def __init__(self, a, cell=None):
        image = optional("PIL.Image")
        image.MAX_IMAGE_PIXELS = 400_000_000
        if not a.images.is_dir():
            raise ValueError("--images 需要一个放图片的文件夹")
        self.credit, self.terms = a.credit or "", "用户自备"
        table = a.images/"images.csv"
        boxes = {}
        if table.is_file():
            with table.open(encoding="utf-8-sig", newline="") as f:
                reader = csv.DictReader(f)
                if not {"file", "south", "west", "north", "east"} <= set(reader.fieldnames or ()):
                    raise ValueError("images.csv 的表头为 file,south,west,north,east")
                for row in reader:
                    try:
                        s, w, n, e = (float(row[k]) for k in ("south", "west", "north", "east"))
                    except (TypeError, ValueError) as exc:
                        raise ValueError(f"images.csv 第 {reader.line_num} 行的范围无效") from exc
                    if not (-90 <= s < n <= 90 and -180 <= w <= 180 and -180 <= e <= 180 and w != e):
                        raise ValueError(f"images.csv 第 {reader.line_num} 行应为南 西 北 东")
                    boxes[row["file"]] = s, w, n, e if e > w else e+360
        self.items, self.loose = [], []
        mark = hashlib.sha256()
        for path in sorted(p for p in a.images.iterdir() if p.suffix.lower() in PICTURES and not p.name.startswith(".")):
            info = path.stat()
            mark.update(f"{path.name}/{info.st_size}/{info.st_mtime_ns}/{boxes.get(path.name)}\n".encode())
            placed = self.place(image, path, boxes.get(path.name))
            (self.items if placed else self.loose).append(placed or path)
        if not self.items and not self.loose:
            raise ValueError("--images 文件夹里没有 PNG、JPEG、WebP 或 TIFF 图片")
        self.id = "folder/"+mark.hexdigest()[:20]
        self.open = OrderedDict()

    @staticmethod
    def place(image, path, box):
        """(path, box, pixel function, metres per pixel), or None without a position."""
        with image.open(path) as f:
            w, h = f.size
        side = path.with_name(path.name+".json")
        if box is None and side.is_file():
            meta = json.loads(side.read_text("utf-8"))
            z = meta["zoom"]
            if (w, h) != (meta["width"], meta["height"]):
                raise ValueError(f"{path.name} 的尺寸和同名 .json 对不上，缩放或裁剪过的图请改用 images.csv")
            size = 256 << z
            shift = meta["layer_crs"] == "gcj02"

            def to_px(lat, lon):
                lon0 = wrap(lon)
                p = maptiles.gcj(lat, lon0) if shift else (lat, lon0)
                x, y = maptiles.world(*p, z)
                x -= meta["x0"]*256
                return x+size*round((w/2-x)/size), y-meta["y0"]*256
            nw, se = (maptiles.locate(meta, xy=xy)["wgs84"] for xy in ((0, 0), (w, h)))
            box = se["lat"], nw["lon"], nw["lat"], se["lon"] if se["lon"] > nw["lon"] else se["lon"]+360
        elif box is not None:
            s, west, n, e = box

            def to_px(lat, lon):
                mid = (west+e)/2
                return (mid+wrap(lon-mid)-west)/(e-west)*w, (n-lat)/(n-s)*h
        elif path.suffix.lower() in (".tif", ".tiff"):
            return Folder.geotiff(path)
        else:
            return None
        middle = (box[0]+box[2])/2
        return path, box, to_px, (box[2]-box[0])*M/h, middle

    @staticmethod
    def geotiff(path):
        rio = optional("rasterio")
        from rasterio.warp import transform, transform_bounds
        with rio.open(path) as ds:
            if not ds.crs:
                return None
            if ds.count < 3 or ds.dtypes[0] != "uint8":
                raise ValueError(f"{path.name} 须为 8 位真彩色 GeoTIFF，如 imagery.py clip --asset visual 的输出")
            crs, back = ds.crs, ~ds.transform
            w, s, e, n = transform_bounds(crs, "EPSG:4326", *ds.bounds)
            height = ds.height

        def to_px(lat, lon):
            (x,), (y,) = transform("EPSG:4326", crs, [wrap(lon)], [lat])
            return back.a*x+back.b*y+back.c, back.d*x+back.e*y+back.f
        return path, (s, w, n, e), to_px, (n-s)*M/height, (s+n)/2

    def metres(self, cell):
        return min((i[3] for i in self.touching(cell)), default=1.)

    def boxes(self):
        return [i[1] for i in self.items]

    def touching(self, cell):
        dy, dx = cell.half()
        found = []
        for item in self.items:
            s, w, n, e = item[1]
            mid = (w+e)/2
            if cell.lat+dy > s and cell.lat-dy < n and abs(wrap(cell.lon-mid)) < dx+(e-w)/2:
                found.append(item)
        return found

    def load(self, path):
        if path not in self.open:
            image = optional("PIL.Image")
            if path.suffix.lower() in (".tif", ".tiff"):
                rio = optional("rasterio")
                np = optional("numpy")
                with rio.open(path) as ds:
                    rgb = np.moveaxis(ds.read((1, 2, 3)), 0, -1)
                    alpha = ds.dataset_mask()
                self.open[path] = image.fromarray(np.dstack((rgb, alpha)), "RGBA")
            else:
                with image.open(path) as f:
                    self.open[path] = f.convert("RGBA" if f.mode in ("RGBA", "LA", "P") else "RGB")
            while len(self.open) > 4:
                self.open.popitem(last=False)
        return self.open[path]

    def view(self, cell, side):
        if cell.key.startswith("file:"):
            picture = self.load(self.loose[int(cell.key[5:])]).convert("RGB")
            return square(picture, side), 1.
        canvas = Canvas(cell, side)
        for path, _, to_px, *_ in self.touching(cell):
            canvas.paste(self.load(path), to_px)
        return canvas.result()


def square(picture, side):
    """Centre square of a picture without a known scale."""
    n = min(picture.size)
    x, y = (picture.width-n)//2, (picture.height-n)//2
    return picture.crop((x, y, x+n, y+n)).resize((side, side), optional("PIL.Image").Resampling.BICUBIC)


def open_source(a, cell):
    if a.images:
        return Folder(a, cell)
    if a.source == "earthview":
        return EarthView(a, cell)
    if not a.source and not a.template:
        raise ValueError("影像来源用 --source、--template 或 --images，内置来源见 satrank.py sources")
    return Tiles(a, cell)
