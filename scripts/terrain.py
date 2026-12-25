#!/usr/bin/env python3
"""检查可选依赖或查询一点的 DEM 高程。NumPy、Rasterio 只在需要时加载。"""
import argparse
import contextlib
import json
import math
import shutil
import sys
import tempfile
import urllib.request
from collections import OrderedDict
from http.client import HTTPException
from importlib import import_module
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

import geo

CREDIT = "https://registry.opendata.aws/copernicus-dem/"
COP = {"cop30": 3600, "cop90": 1200}
SETUP = Path(__file__).resolve().parents[1]/"references"/"setup.md"
# What stops working without each optional piece.
NEEDS = {
    "numpy": "landmarks、layout、pose、interval、satrank、多层山脊、stars 自动认星、streetview 比图、inview 的建筑遮挡用不了，其他山形比对变慢",
    "rasterio": "读不了 Copernicus 高程、GeoTIFF、分类水体和 Sentinel-2。默认的 Terrarium 高程照常可用",
    "PIL": "proof 和 satrank 用不了，PNG 拼图、识图结果拼页、从照片找星点和柱子也不行",
    "osmium": "读不了 .osm.pbf 离线地图包，在线查询照常",
    "pyarrow": "layout fetch 取不了建筑轮廓，按楼群找小区缺数据",
    "cv2": "streetview 取图、裁全景和比对用不了，列点和给链接照常",
    "rapidocr": "readtext 读不了字，要和 onnxruntime 一起装",
    "onnxruntime": "RapidOCR 靠它运行，只装 rapidocr 时 readtext 会报错",
    "ffmpeg": "prepare 裁图放大、视频取帧和 reverse 识图用不了",
    "exiftool": "exif 改用内置解析，HEIC 和厂商数据读不出",
    "lightpanda": "靠脚本加载的网页读不了，如机队和航班时刻表",
}
LOCK = contextlib.nullcontext()  # scan.py --jobs swaps in a lock shared by its workers.


def optional(name):
    try:
        return import_module(name)
    except (ImportError, OSError) as exc:
        package = name.split(".")[0]
        package = {"PIL": "pillow", "cv2": "opencv-python-headless"}.get(package, package)
        raise ValueError(f"无法加载 {name}，当前解释器是 {sys.executable}。用 terrain.py check 看缺什么，"
                         f"在虚拟环境里运行 pip install {package}，步骤见 {SETUP}。{exc}") from exc


def check():
    import horizon
    report, missing = {"python": sys.version.split()[0], "executable": sys.executable}, {}
    env = horizon.CACHE.parent/"env"
    saved = next((p for p in (env/"bin"/"python", env/"Scripts"/"python.exe") if p.exists()), None)
    if saved and Path(sys.prefix).resolve() != env.resolve():
        report["saved_env"] = f"以前补齐过，先用 {saved} 再查一次"
    for name in ("numpy", "rasterio", "PIL", "osmium", "pyarrow", "cv2", "rapidocr", "onnxruntime"):
        try:
            module = optional(name)
            report[name] = getattr(module, "__version__", None) or version(name)
        except PackageNotFoundError:
            report[name] = "可加载，版本未知"
        except ValueError as exc:
            report[name], missing[name] = f"无法加载。{exc.__cause__}", NEEDS[name]
    for name in ("ffmpeg", "exiftool", "lightpanda", "uv"):
        report[name] = shutil.which(name)
        if not report[name] and name in NEEDS:
            missing[name] = NEEDS[name]
    if "rapidocr" in missing and sys.platform == "darwin":
        missing["rapidocr"] = "macOS 自带读字照常可用，只是竖排招牌多半读不出。要和 onnxruntime 一起装"
    return dict(report, missing=missing)


def cached_file(url, path, offline, timeout, limit_mb, validate):
    """Stream into a sibling file, validate, then publish atomically."""
    if path.is_file():
        return False
    if offline:
        raise ValueError(f"--offline 缺少缓存 {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, suffix=".tif", delete=False) as out:
        tmp = Path(out.name)
        try:
            with urllib.request.urlopen(url, timeout=timeout) as stream:
                while True:
                    buf = stream.read(1 << 20)
                    if not buf:
                        break
                    if out.tell()+len(buf) > limit_mb << 20:
                        raise ValueError(f"响应大于 {limit_mb} MiB")
                    out.write(buf)
                expected = stream.headers.get("Content-Length") if hasattr(stream, "headers") else None
                if expected and int(expected) != out.tell():
                    raise ValueError("下载不完整")
            out.close()
            validate(tmp)
            tmp.replace(path)
            return True
        except (OSError, ValueError, HTTPException) as exc:
            raise ValueError(f"无法取得或验证栅格 {url}。{exc}。可重试或用 --offline 和已有缓存") from exc
        finally:
            tmp.unlink(missing_ok=True)


def cop_tile(source, row, col):
    """COG names refer to the SW corner, excluding the south and east edges."""
    lat, lon = 89-row, col % 360-180
    code = "10" if source == "cop30" else "30"
    name = (f"Copernicus_DSM_COG_{code}_{'N' if lat >= 0 else 'S'}{abs(lat):02}_00_"
            f"{'E' if lon >= 0 else 'W'}{abs(lon):03}_00_DEM")
    return name+".tif", f"https://copernicus-dem-{source[3:]}m.s3.amazonaws.com/{name}/{name}.tif"


def cop_width(res, row):
    # Longitude interval increases at high latitudes. Row 89 spans [0, 1] N.
    lat = abs(89.5-row)
    factor = next(k for cap, k in ((50, 1), (60, 1.5), (70, 2), (80, 3), (85, 5), (90, 10)) if lat < cap)
    return int(res/factor)


def xy(transform, x, y):
    """Affine 2 and 3 support different operators for array coordinates."""
    return (transform.a*x+transform.b*y+transform.c, transform.d*x+transform.e*y+transform.f)


def _gather(np, tile, ix, iy, w, h):
    """Access only tiles intersected by actual rays, even near the date line."""
    tx, ty = int(ix.min())//w, int(iy.min())//h
    if tx == int(ix.max())//w and ty == int(iy.max())//h:
        return tile(tx, ty)[iy-ty*h, ix-tx*w]
    xs, ys = ix//w, iy//h
    ids = ys*(int(xs.max())-tx+1) + (xs-tx)
    values = np.empty(ix.shape, dtype=np.float32)
    # Counting is much faster than sorting while the block of tiles is small.
    for key in np.flatnonzero(np.bincount(ids.ravel())) if int(ids.max()) < 65536 else np.unique(ids):
        mask = ids == key
        j = int(mask.argmax())
        values[mask] = tile(int(xs.flat[j]), int(ys.flat[j]))[iy[mask] % h, ix[mask] % w]
    return values


def bilinear(np, tile, x, y, w, h):
    ix, iy = np.floor(x).astype(np.int64), np.floor(y).astype(np.int64)
    fx, fy = x-ix, y-iy
    # Zero-weight neighbours may be outside a local dataset or contain nodata.
    jx, jy = ix+(fx > 0), iy+(fy > 0)
    tx, ty = int(ix.min())//w, int(iy.min())//h
    if int(jx.max())//w == tx and int(jy.max())//h == ty:
        a = tile(tx, ty)
        ix, jx = ix-tx*w, jx-tx*w
        iy, jy = iy-ty*h, jy-ty*h
        v00, v01, v10, v11 = a[iy, ix], a[iy, jx], a[jy, ix], a[jy, jx]
    else:
        v00, v01, v10, v11 = (_gather(np, tile, i, j, w, h)
                              for j in (iy, jy) for i in (ix, jx))
    return (v00+(v01-v00)*fx)*(1-fy)+(v10+(v11-v10)*fx)*fy


class Raster:
    """Windowed local GeoTIFF or cached 1-degree Copernicus DSM tiles."""

    def __init__(self, source, cache, offline, timeout, max_tiles):
        if not (0 < timeout <= 300 and max_tiles > 0):
            raise ValueError("--timeout 须在 (0,300] 秒内，--max-tiles 须为正")
        self.np, self.rio = optional("numpy"), optional("rasterio")
        self.source, self.cache, self.offline = source, cache, offline
        self.timeout, self.max_tiles = timeout, max_tiles
        self.downloads, self.seen, self.blocks = 0, set(), OrderedDict()
        self.ds = None
        if source in COP:
            self.info = {"source": CREDIT, "dataset": source}
        else:
            path = Path(source)
            if not path.is_file():
                raise ValueError("--dem 可用 terrarium、cop30、cop90 或已有的本地 GeoTIFF 路径")
            self.ds = self.rio.open(path, driver="GTiff")
            if not self.ds.crs or self.ds.count != 1:
                self.close()
                raise ValueError("本地高程应是带坐标系的单波段 GeoTIFF，单位为米")
            self.info = {"source": "local GeoTIFF", "crs": str(self.ds.crs)}

    def close(self):
        if self.ds is not None:
            self.ds.close()

    def tile(self, col, row):
        if self.ds is None:
            col %= 360
        key = col, row
        if key in self.blocks:
            self.blocks.move_to_end(key)
            return self.blocks[key]
        if self.ds is not None:
            window = self.rio.windows.Window(col*512, row*512, 512, 512)
            data = self.ds.read(1, window=window, masked=True, out_dtype="float32").filled(self.np.nan)
            data = data*self.ds.scales[0]+self.ds.offsets[0]
        else:
            if key not in self.seen and len(self.seen) >= self.max_tiles:
                raise ValueError("超过 --max-tiles 上限，可缩小范围或调高上限")
            filename, url = cop_tile(self.source, row, col)
            path = self.cache/self.source/filename

            def read(p):
                with self.rio.open(p, driver="GTiff") as ds:
                    res = COP[self.source]
                    west, north = xy(ds.transform, .5, .5)
                    if (ds.shape != (res, cop_width(res, row)) or ds.count != 1
                            or ds.crs != self.rio.crs.CRS.from_epsg(4326)
                            or abs(west-(col-180)) > 1.e-7 or abs(north-(90-row)) > 1.e-7):
                        raise ValueError(f"Copernicus 文件位置、尺寸或坐标系异常 {p.name}")
                    return ds.read(1, masked=True, out_dtype="float32").filled(self.np.nan)

            checked = []
            if not path.is_file():
                # A second worker waiting here finds the file already cached.
                with LOCK:
                    self.downloads += cached_file(url, path, self.offline, self.timeout, 128,
                                                  lambda p: checked.append(read(p)))
            data = checked[0] if checked else read(path)
        self.seen.add(key)
        # Bound the working set independently of how many files are on disk.
        cap = 4 if self.source == "cop30" else 16
        if len(self.blocks) >= cap:
            self.blocks.popitem(last=False)
        self.blocks[key] = data
        return data

    def _cop(self, lat, lon):
        np, res = self.np, COP[self.source]
        y = (90-lat)*res
        if y.min() < 0 or y.max() > 180*res-1:
            raise ValueError("视线超出 Copernicus 纬度范围")
        first, last = int(y.min())//res, math.ceil(float(y.max()))//res
        width = cop_width(res, first)
        if width == cop_width(res, last) and last-first <= 1:
            return bilinear(np, self.tile, (lon+180)*width, y, width, res)

        # Interpolate each bracketing latitude on its own longitude grid.
        def line(iy):
            row = iy//res
            z = np.empty_like(lat)
            for band in np.unique(row):
                mask = row == band
                w = cop_width(res, int(band))
                x = (lon[mask]+180)*w
                ix = np.floor(x).astype(np.int64)
                a = _gather(np, self.tile, ix, iy[mask], w, res)
                b = _gather(np, self.tile, ix+(x > ix), iy[mask], w, res)
                z[mask] = a+(b-a)*(x-ix)
            return z
        lo = np.floor(y).astype(np.int64)
        return line(lo)*(1-(y-lo))+line(lo+(y > lo))*(y-lo)

    def sample_array(self, lat, lon):
        np, ds = self.np, self.ds
        if ds is None:
            z = self._cop(lat, lon)
        else:
            if ds.crs != self.rio.crs.CRS.from_epsg(4326):
                from rasterio.warp import transform
                px, py = transform("EPSG:4326", ds.crs, lon.ravel(), lat.ravel())
                lon, lat = np.reshape(px, lat.shape), np.reshape(py, lat.shape)
            x, y = xy(~ds.transform, lon, lat)
            if not (x.min() >= 0 and y.min() >= 0 and x.max() <= ds.width and y.max() <= ds.height):
                raise ValueError("视线超出本地 DEM 覆盖范围，可增大栅格范围或缩短 --max-km")

            def pixel(values, size):
                # An affine round trip can put a pixel centre 1e-10 pixels
                # inside the neighbouring NoData cell.
                v = np.clip(values-.5, 0, size-1)
                nearest = np.rint(v)
                return np.where(np.abs(v-nearest) < 1.e-8, nearest, v)
            z = bilinear(np, self.tile, pixel(x, ds.width), pixel(y, ds.height), 512, 512)
        if not np.isfinite(z).all():
            raise ValueError("采样碰到 DEM 的 NoData 或非有限值，无法确定地形轮廓")
        return z

    def sample(self, lat, lon):
        return float(self.sample_array(self.np.array([float(lat)]), self.np.array([float(lon)]))[0])


class Rays:
    """NumPy version of horizon.trace with the same great-circle and refraction model."""

    def __init__(self, angles, distances, refraction):
        np = self.np = optional("numpy")
        self.angles = np.radians(angles)
        self.d = d = np.asarray(distances, dtype=float)
        self.cos_d, self.sin_d = np.cos(d/geo.R), np.sin(d/geo.R)
        self.effective = r = geo.R/(1-refraction)
        self.drop, self.sine = 2*np.sin(d/(2*r))**2, np.sin(d/r)
        self.chunk = max(1, 200000//len(d))

    def heights(self, source, site, turn=0):
        """Elevation relative to the tangent plane, horizontal range and raw height, by chunk.
        All azimuths are rotated by turn degrees."""
        np = self.np
        phi = math.radians(site[0])
        sp, cp = math.sin(phi), math.cos(phi)
        for start in range(0, len(self.angles), self.chunk):
            a = self.angles[start:start+self.chunk, None]+math.radians(turn)
            sin_lat = sp*self.cos_d+cp*np.cos(a)*self.sin_d
            lat = np.degrees(np.arcsin(np.clip(sin_lat, -1, 1)))
            dl = np.arctan2(np.sin(a)*self.sin_d*cp, self.cos_d-sp*sin_lat)
            lon = (site[1]+np.degrees(dl)+180) % 360-180
            if hasattr(source, "sample_array"):
                z = source.sample_array(lat, lon)
            else:
                if np.max(np.abs(lat)) > 85.0511287798:
                    raise ValueError("采样点超出 Web Mercator 纬度范围")
                size = 256 << source.zoom
                x = size*((lon+180)/360)-.5
                y = size*(1-np.arcsinh(np.tan(np.radians(lat)))/np.pi)/2-.5

                def tile(tx, ty):
                    return np.frombuffer(source.tile(tx, ty), dtype=np.float32).reshape(256, 256)
                z = bilinear(np, tile, x, np.clip(y, 0, size-1), 256, 256)
            yield z-(self.effective+z)*self.drop, (self.effective+z)*self.sine, z

    def trace(self, source, site, eyes, turn=0):
        np = self.np
        result = [[] for _ in eyes]
        for vertical, horizontal, z in self.heights(source, site, turn):
            for i, eye in enumerate(eyes):
                slopes = (vertical-eye)/horizontal
                k = slopes.argmax(axis=1)
                indices = np.arange(len(k)), k
                result[i].extend(zip(slopes[indices].tolist(), self.d[k].tolist(), z[indices].tolist()))
        return result

    def bands(self, source, site, eyes, starts, turn=0):
        """Steepest slope and its sample index within each distance band, for every eye."""
        np = self.np
        parts = [[] for _ in eyes]
        ends = [*starts[1:], len(self.d)]
        for vertical, horizontal, z in self.heights(source, site, turn):
            rows = np.arange(len(z))
            for part, eye in zip(parts, eyes):
                slopes = (vertical-eye)/horizontal
                where = np.stack([a+slopes[:, a:b].argmax(axis=1) for a, b in zip(starts, ends)], axis=1)
                part.append((slopes[rows[:, None], where], where, z[rows[:, None], where]))
        return [tuple(np.concatenate(v) for v in zip(*part)) for part in parts]


def main():
    import horizon
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check", help="离线列出解释器、可选库及本机工具状态，missing 写明缺了影响什么，不安装")
    p = sub.add_parser("sample", help="给一处或多处 WGS84 坐标，返回 DEM 高程，米")
    p.add_argument("--point", nargs=2, action="append", required=True, type=float, metavar=("LAT", "LON"))
    horizon.add_dem_args(p)
    args = parser.parse_args()
    try:
        if args.cmd == "check":
            result = check()
        else:
            sites = [geo.point(*point) for point in args.point]
            dem = horizon.open_dem(args)
            try:
                result = {"dem": getattr(dem, "info", {"source": horizon.CREDIT, "zoom": args.zoom}),
                          "samples": [dict(geo.coords(p), elevation_m=round(dem.sample(*p), 3)) for p in sites],
                          "downloaded": dem.downloads}
            finally:
                if hasattr(dem, "close"):
                    dem.close()
        print(json.dumps(result, ensure_ascii=False, allow_nan=False))
    except (ValueError, OSError, ArithmeticError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
