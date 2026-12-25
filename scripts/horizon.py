#!/usr/bin/env python3
"""提取剪影，用 Terrarium、Copernicus 或本地 DEM 比较山脊。区域、沿线和岸边批量搜索见 scan.py。"""
import argparse
import csv
import io
import json
import math as m
import os
import struct
import sys
import tempfile
import urllib.request
import zlib
from array import array
from collections import OrderedDict
from http.client import HTTPException
from pathlib import Path

import geo

SOURCE = "https://s3.amazonaws.com/elevation-tiles-prod/terrarium"
CREDIT = "https://registry.opendata.aws/terrain-tiles/"
CACHE = Path(os.getenv("XDG_CACHE_HOME") or Path.home()/".cache")/"geolocate-photos"/"terrarium"
MERCATOR_LIMIT = 85.0511287798
# Above both, a right place is rare. Tuned by simulate_absent.py.
ABSENT_PX, ABSENT_DEG = 20., .5


class Parser(argparse.ArgumentParser):
    """Offer an executable parameter shape even on argparse type/arity errors."""

    def error(self, message):
        for key, example in (("--heading", "--heading 180 或 --heading 350 10 1"),
                             ("--fov", "--fov 50 或 --fov 40 70 2"),
                             ("--agl", "--agl 2（多高度比对可用 --agl 2 10 20）"),
                             ("--elevation", "--elevation 800"),
                             ("--azimuth", "--azimuth 170 190")):
            if key in message and example not in message and "如 " not in message:
                message += f"。示例 {example}"
                break
        super().error(message)


def read_limited(stream, limit):
    data = stream.read(limit+1)
    if len(data) > limit:
        raise ValueError("PNG 文件过大，请缩小图片或检查瓦片内容")
    return data


def png_chunks(data):
    """Check framing and CRCs without assuming a pixel format."""
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("未收到 PNG。照片可先用 prepare.py 转为 PNG")
    pos = 8
    payload = bytearray()
    header = None
    while pos+12 <= len(data):
        n, kind = struct.unpack_from(">I4s", data, pos)
        end = pos+8+n
        if end+4 > len(data) or zlib.crc32(data[pos+4:end]) != int.from_bytes(data[end:end+4], "big"):
            raise ValueError("PNG 数据损坏或截断")
        if kind == b"IHDR" and n == 13 and pos == 8:
            header = struct.unpack_from(">2I5B", data, pos+8)
        elif kind == b"IDAT":
            payload.extend(data[pos+8:end])
        elif kind == b"IEND" and n == 0:
            break
        pos = end+4
    else:
        raise ValueError("PNG 缺少结束块")
    if not header or not payload:
        raise ValueError("PNG 缺少图像头或像素数据")
    return header, payload


def png(data, tile=False):
    """Decode non-interlaced 8-bit PNGs. Check dimensions before inflating."""
    header, payload = png_chunks(data)
    w, h, depth, color, compression, filt, interlace = header
    channels = {0: 1, 2: 3, 4: 2, 6: 4}.get(color)
    if depth != 8 or not channels or compression or filt or interlace:
        raise ValueError("仅支持非交错 8 位灰度、RGB 或带透明通道的 PNG，可用 prepare.py 转换")
    if tile and (w != 256 or h != 256 or channels < 3):
        raise ValueError("Terrarium 瓦片应为 256×256 RGB 或 RGBA")
    if min(w, h) < 1 or w*h > 24_000_000:
        raise ValueError("PNG 图片尺寸无效或超过 2400 万像素")
    stride = w*channels
    size = h*(stride+1)
    decoder = zlib.decompressobj()
    try:
        raw = decoder.decompress(payload, size+1)
    except zlib.error as exc:
        raise ValueError("PNG 压缩数据损坏") from exc
    if len(raw) != size or not decoder.eof or decoder.unused_data:
        raise ValueError("PNG 解压长度与尺寸不符")

    def rows():
        previous = bytearray(stride)
        for i in range(0, size, stride+1):
            mode = raw[i]
            row = bytearray(raw[i+1:i+1+stride])
            if mode > 4:
                raise ValueError("PNG 行过滤器无效")
            if mode:
                for j, value in enumerate(row):
                    left = row[j-channels] if j >= channels else 0
                    up = previous[j]
                    if mode == 1:
                        prediction = left
                    elif mode == 2:
                        prediction = up
                    elif mode == 3:
                        prediction = (left+up)//2
                    else:  # Paeth
                        corner = previous[j-channels] if j >= channels else 0
                        a, b = abs(up-corner), abs(left-corner)
                        c = abs(left+up-2*corner)
                        prediction = left if a <= b and a <= c else (up if b <= c else corner)
                    row[j] = (value+prediction) & 255
            previous = row
            yield row
    return w, h, channels, rows()


def elevations(data):
    _, _, channels, rows = png(data, tile=True)
    heights = array("f")
    for row in rows:
        if channels == 4 and min(row[3::4]) != 255:
            raise ValueError("瓦片包含透明区域，无法确定高程")
        heights.extend(r*256+g+b/256-32768 for r, g, b in
                       zip(row[::channels], row[1::channels], row[2::channels]))
    return heights


class Terrain:
    def __init__(self, zoom=11, cache=CACHE, offline=False, timeout=15, max_tiles=128):
        if not (0 <= zoom <= 15 and 0 < timeout <= 300 and max_tiles > 0):
            raise ValueError("缩放级别须为 0–15，超时须为 0–300 秒，瓦片上限须为正")
        self.zoom, self.cache, self.offline = zoom, cache, offline
        self.timeout, self.max_tiles = timeout, max_tiles
        self.tiles = OrderedDict()
        self.seen = set()
        self.downloads = 0

    def tile(self, x, y):
        key = x % (1 << self.zoom), y
        if key in self.tiles:
            self.tiles.move_to_end(key)
            return self.tiles[key]
        if key not in self.seen and len(self.seen) >= self.max_tiles:
            raise ValueError("超过 --max-tiles 上限，请缩小范围、降低 --zoom 或按需调高上限")
        name = f"{self.zoom}/{key[0]}/{y}.png"
        path = self.cache/name
        if not path.is_file() and not self.offline:
            import terrain
            with terrain.LOCK:  # Another worker may be fetching the same tile.
                if not path.is_file():
                    self.download(name, path)
        if path.is_file():
            try:
                with path.open("rb") as stream:
                    heights = elevations(read_limited(stream, 1 << 20))
            except (OSError, ValueError) as exc:
                raise ValueError(f"缓存瓦片 {path} 读取失败，请检查文件或更换 --cache。{exc}") from exc
        else:
            raise ValueError(f"--offline 缺少瓦片 {path}，请补齐缓存或允许联网后重试")
        self.seen.add(key)
        # At most 32 MiB of decoded tiles, independent of the network budget.
        if len(self.tiles) >= 128:
            self.tiles.popitem(last=False)
        self.tiles[key] = heights
        return heights

    def download(self, name, path):
        url = f"{SOURCE}/{name}"
        try:
            with urllib.request.urlopen(url, timeout=self.timeout) as stream:
                data = read_limited(stream, 1 << 20)
            elevations(data)
        except (OSError, ValueError, HTTPException) as exc:
            raise ValueError(f"无法取得地形瓦片 {url}。{exc}。可重试或用 --offline 和已有缓存") from exc
        path.parent.mkdir(parents=True, exist_ok=True)
        # Never expose a partial download as a valid cache entry.
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
            temporary = Path(tmp.name)
            try:
                tmp.write(data)
                tmp.close()
                temporary.replace(path)
            finally:
                temporary.unlink(missing_ok=True)
        self.downloads += 1

    def sample(self, lat, lon):
        if not -MERCATOR_LIMIT <= lat <= MERCATOR_LIMIT:
            raise ValueError("采样点超出 Web Mercator 瓦片纬度范围（约 ±85.05°）")
        size = 256 << self.zoom
        # Coordinates describe pixel centres. Interpolate across tile edges,
        # including the antimeridian, without wrapping at the poles.
        x = size*((lon+180)/360) - .5
        y = size*(1-m.asinh(m.tan(m.radians(lat)))/m.pi)/2 - .5
        y = max(0, min(size-1, y))
        ix, iy = m.floor(x), m.floor(y)
        tx, col = divmod(ix, 256)
        ty, row = divmod(iy, 256)
        fx, fy = x-ix, y-iy
        data = self.tile(tx, ty)
        i = row*256+col
        if col < 255 and row < 255:
            a, b, c, d = data[i], data[i+1], data[i+256], data[i+257]
        else:
            tx2, col2 = divmod(ix+1, 256)
            ty2, row2 = divmod(min(size-1, iy+1), 256)
            a, b = data[i], self.tile(tx2, ty)[row*256+col2]
            c = self.tile(tx, ty2)[row2*256+col]
            d = self.tile(tx2, ty2)[row2*256+col2]
        return (a+(b-a)*fx)*(1-fy) + (c+(d-c)*fx)*fy


def extract(path, stride, band, contrast, dark_sky, columns=None):
    """Strongest signed change of two-row mean luminance per sampled column."""
    with path.open("rb") as stream:
        width, height, channels, rows = png(read_limited(stream, 96 << 20))
    top, bottom = band or (0, height)
    if not (stride > 0 and 0 < contrast <= 255 and 0 <= top < bottom <= height and bottom-top >= 4):
        raise ValueError("步长应为正，亮度差为 1–255，--band 至少含图内 4 行")
    left, right = columns or (0, width)
    if not 0 <= left < right <= width:
        raise ValueError("--columns 需要图内递增的起止列")
    columns = range(left, right, stride)
    best = [(0, None) for _ in columns]
    window = []
    for y, row in enumerate(rows):
        if y < top or y >= bottom:
            continue
        if channels < 3:
            values = [row[x*channels] for x in columns]
        else:
            values = [(299*row[i]+587*row[i+1]+114*row[i+2])/1000
                      for i in range(left*channels, right*channels, channels*stride)]
        window.append(values)
        if len(window) < 4:
            continue
        for i, (a, b, c, d) in enumerate(zip(*window)):
            strength = (a+b-c-d)/(-2 if dark_sky else 2)
            if strength > best[i][0]:
                best[i] = strength, y-1
        window.pop(0)
    points = [(x, y) for x, (strength, y) in zip(columns, best) if strength >= contrast]
    if not points:
        raise ValueError("未检测到明暗边界，可检查 --band、--dark-sky、--contrast 或手工给点")
    return width, height, points


def grid(start, end, step, circular=False):
    if not all(map(m.isfinite, (start, end, step))) or step <= 0:
        raise ValueError("范围须为有限数且步长为正")
    if circular:
        if abs(end-start) > 360:
            raise ValueError("方位范围不可超过一圈")
        if end < start:
            end += 360
    if end < start or (end-start)/step > 100000:
        raise ValueError("范围应递增，单个维度请控制在十万个步长以内")
    n = m.floor((end-start)/step + 1.e-9)
    if circular and n*step >= 360-1.e-9:
        n -= 1
    return [start+i*step for i in range(n+1)]


def trace(terrain, site, eyes, angles, distances, refraction):
    """Sample great-circle rays. Each result is (maximum slope, range, height)."""
    if not 0 <= refraction < 1:
        raise ValueError("折射系数须在 [0, 1) 内，设为 0 仅计算地球曲率")
    if hasattr(terrain, "sample_array"):
        from terrain import Rays
        return Rays(angles, distances, refraction).trace(terrain, site, eyes)
    effective = geo.R/(1-refraction)
    # Effective Earth model: vertical and horizontal components relative to
    # the observer's tangent plane. The half-angle form avoids cancellation.
    steps = [(d, 2*m.sin(d/(2*effective))**2, m.sin(d/effective)) for d in distances]
    profiles = [[] for _ in eyes]
    for az in angles:
        peaks = [(-m.inf, 0, 0)]*len(eyes)
        for d, drop, sine in steps:
            z = terrain.sample(*geo.project(site, az, d))
            vertical = z-(effective+z)*drop
            horizontal = (effective+z)*sine
            for i, eye in enumerate(eyes):
                slope = (vertical-eye)/horizontal
                if slope > peaks[i][0]:
                    peaks[i] = slope, d, z
        for profile, peak in zip(profiles, peaks):
            profile.append(peak)
    return profiles


def parse_points(stream):
    points = []
    for line, fields in enumerate(csv.reader(stream), start=1):
        if not fields or (not points and [f.strip().lower() for f in fields] == ["x", "y"]):
            continue
        try:
            x, y = map(float, fields)
        except ValueError as exc:
            raise ValueError(f"第 {line} 行需要两个逗号分隔的像素坐标 x,y") from exc
        points.append((x, y))
    return points


def observation(args):
    if args.point:
        points = args.point
    elif args.points == "-":
        points = parse_points(sys.stdin)
    else:
        with Path(args.points).open(encoding="utf-8-sig", newline="") as stream:
            points = parse_points(stream)
    if len(points) < 3 or len({x for x, _ in points}) != len(points):
        raise ValueError("请提供至少 3 个不同横坐标的山脊点，每列取一个点")
    if not (0 < args.width and all(0 <= x <= args.width and 0 <= y < m.inf for x, y in points)):
        raise ValueError("图宽须为正，x 在 0 和图宽之间，y 为非负有限数")
    return sorted(points)


def search_grid(values, circular):
    flag, example = ("--heading", "350 10 1") if circular else ("--fov", "40 70 2")
    hint = f"{flag} 可填单值、起止（默认步长 1°）或起止步长，如 {flag} {example}"
    if len(values) == 1:
        values = [values[0], values[0], 1]
    elif len(values) == 2:
        values = [*values, 1]
    if len(values) != 3 or not all(map(m.isfinite, values)) or values[-1] <= 0:
        raise ValueError(hint+"，步长须为正")
    if not circular and not 0 < values[0] <= values[1] < 180:
        raise ValueError("水平视场角须递增且在 0 和 180 度之间。"+hint)
    try:
        return grid(*values, circular=circular)
    except ValueError as exc:
        raise ValueError(f"{exc}。{hint}") from exc


def angular_grid(headings, fovs, step):
    # Compute the union of all fields once. Use an integral number of steps
    # per turn so interpolation at true north agrees from either side.
    start = min(headings) - max(fovs)/2
    span = max(headings) - min(headings) + max(fovs)
    n = m.ceil(360/step)
    step = 360/n
    return [start+i*step for i in range(min(n, m.ceil(span/step))+1)]


def interpolator(angles, profile):
    start, step = angles[0], angles[1]-angles[0]
    slopes = [s for s, _, _ in profile]

    def slope(az):
        pos = (max(0, az-start) % 360)/step
        i = min(int(pos), len(slopes)-2)
        return slopes[i] + (pos-i)*(slopes[i+1]-slopes[i])
    return slope


def match_profile(points, width, headings, fovs, slope, max_tilt):
    """Fit a horizontal line's row and small tilt, not an arbitrary vertical scale."""
    centered = [x-width/2 for x, _ in points]
    mean = sum(centered)/len(points)
    centered_mean = [u-mean for u in centered]
    spread = geo.dot(centered_mean, centered_mean)
    limit = m.tan(m.radians(max_tilt))
    best = None
    for fov in fovs:
        focal = geo.focal_px(width, fov)
        rays = [(geo.pixel_offset(x, width, focal), m.hypot(u, focal), y)
                for (x, y), u in zip(points, centered)]
        for heading in headings:
            # y grows down. In a level rectilinear view, an elevation of e
            # rises f*tan(e)/cos(az-heading) pixels above the horizontal.
            rows = [y+scale*slope(heading+offset) for offset, scale, y in rays]
            tilt = max(-limit, min(limit, geo.dot(rows, centered_mean)/spread))
            center_y = sum(rows)/len(rows)-tilt*mean
            score = m.sqrt(sum((y-center_y-tilt*u)**2 for y, u in zip(rows, centered))/len(rows))
            if best is None or score < best["rmse_px"]:
                best = {"rmse_px": score, "heading_deg": heading, "fov_deg": fov, "focal_px": focal,
                        "horizon_y": center_y, "horizon_slope": tilt, "tilt_deg": m.degrees(m.atan(tilt))}
    return best


def relief(points, width, max_tilt):
    """RMS pixels left by a level line, which is what a shapeless outline would score."""
    return match_profile(points, width, [0], [90], lambda az: 0., max_tilt)["rmse_px"]


def level_like(error_px, relief_px, width):
    """Few points let terrain follow mere reading noise, so tiny relief counts too."""
    return error_px > .6*relief_px or relief_px < .002*width


def predicted(x, width, fit, slope):
    focal = fit["focal_px"]
    u = x-width/2
    az = fit["heading_deg"] + geo.pixel_offset(x, width, focal)
    y = fit["horizon_y"] + fit["horizon_slope"]*u - m.hypot(focal, u)*slope(az)
    return az % 360, y


def overlay(path, width, fit, points, slope, label="AWS Terrain Tiles"):
    curve = [(width*i/800, predicted(width*i/800, width, fit, slope)[1]) for i in range(801)]
    low = m.floor(min(y for _, y in curve+points))-2
    high = m.ceil(max(y for _, y in curve+points))+2

    def sx(x):
        return 66+920*x/width

    def sy(y):
        return 60+300*(y-low)/(high-low)

    coords = " ".join(f"{sx(x):.2f},{sy(y):.2f}" for x, y in curve)
    with path.open("x", encoding="utf-8") as out:
        def write(line):
            print(line, file=out)
        write('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1020 412" width="1020" height="412">')
        write('<title>山脊拟合，蓝线为地形预测，橙点为照片采样。横纵轴单位为原图像素，纵轴单独缩放。</title>')
        write('<rect width="1020" height="412" fill="white"/>')
        write('<g font-family="sans-serif" fill="#243447" font-size="14">')
        write(f'<text x="66" y="29">DEM / {label}  ·  {fit["heading_deg"] % 360:.2f}°'
              f'  ·  FOV {fit["fov_deg"]:.2f}°  ·  RMSE {fit["rmse_px"]:.2f} px</text>')
        write('<path d="M714 24h30" stroke="#146298" stroke-width="2"/><text x="752" y="29">DEM</text>')
        write('<circle cx="840" cy="24" r="4" fill="#d24919"/><text x="852" y="29">Photo (x, y)</text>')
        for i in range(5):
            x, y = width*i/4, low+(high-low)*i/4
            write(f'<path d="M66 {sy(y)}H986M{sx(x)} 60V360" stroke="#d8e1ec"/>')
            write(f'<text x="57" y="{sy(y)+5}" text-anchor="end">{y:g}</text>')
            write(f'<text x="{sx(x)}" y="386" text-anchor="middle">{x:g}</text>')
        write(f'<polyline points="{coords}" fill="none" stroke="#146298" stroke-width="2"/>')
        for x, y in points:
            write(f'<circle cx="{sx(x):.2f}" cy="{sy(y):.2f}" r="3.5" fill="#d24919" stroke="white"/>')
        write('</g></svg>')


def visible_ridges(np, dem, row, width, height, min_km, max_km, refraction):
    """Photo x, y and distance in metres of every terrain edge in sight, for one row of the ranking."""
    from terrain import Rays
    focal, pitch = row["focal_px"], m.radians(row.get("pitch_deg", 0))
    level = row["horizon_y"]-focal*m.tan(pitch)
    u = np.arange(width)+.5-width/2
    if pitch:
        # Fits with a pitch refer to a level camera. Cover the photo's corners there, one ray per photo column or more.
        ahead = focal*m.cos(pitch)-height/2*abs(m.sin(pitch))
        if ahead <= 0:
            raise ValueError("俯仰太大，画不了叠图")
        edge = width/2*focal/ahead
        u = np.linspace(-edge, edge, m.ceil(2*edge*(focal*m.cos(pitch)+height/2*abs(m.sin(pitch)))/focal))
    # Finer than the search, since a single camera is cheap and a missed crest shifts the line.
    distances = [min_km*1000]
    while distances[-1] < max_km*1000:
        distances.append(min(max_km*1000, distances[-1]+max(10, .002*distances[-1])))
    rays = Rays(row["heading_deg"]+np.degrees(np.arctan(u/focal)), distances, refraction)
    d, scale, start, parts = rays.d, np.hypot(focal, u), 0, []
    for vertical, horizontal, _ in rays.heights(dem, (row["lat"], row["lon"])):
        slopes = (vertical-row["elevation_m"])/horizontal
        k = np.arange(start, start+len(slopes))
        start += len(slopes)
        below = (np.maximum.accumulate(slopes, axis=1)-slopes)*scale[k, None]
        seen = np.flatnonzero(below.ravel() == 0)
        i, j = seen//len(d), seen % len(d)
        # An edge has enough hidden ground right behind it. The last ground in sight is the skyline.
        hidden = np.maximum.reduceat(below.ravel(), seen)
        last = np.append(i[1:] != i[:-1], True)
        keep = (j > 0) & ((hidden > .0015*width) | last)
        i, j = i[keep], j[keep]
        parts.append((u[k[i]], level+row["horizon_slope"]*u[k[i]]-scale[k[i]]*slopes[i, j], d[j]))
    x, y, d = (np.concatenate(v) for v in zip(*parts))
    if pitch:
        v = y-height/2
        depth = focal*m.cos(pitch)-v*m.sin(pitch)
        y = height/2+focal*(focal*m.sin(pitch)+v*m.cos(pitch))/depth
        x = x*(focal*m.cos(pitch)+(y-height/2)*m.sin(pitch))/focal
    x = x+width/2
    keep = (x >= 0) & (x < width) & (y >= 0) & (y < height)
    return x[keep], y[keep], d[keep]


def overlay_photo(args, points):
    """The upright photo and its scale relative to --width, checked before any long computation."""
    from proof import opened
    from terrain import optional
    optional("numpy")
    source, target = map(Path, args.overlay)
    if target.suffix.lower() not in (".jpg", ".jpeg"):
        raise ValueError("--overlay 第二项是要新建的 JPG，文件名以 .jpg 结尾")
    if target.exists() or target.is_symlink():
        raise ValueError("--overlay 的输出已存在，请另选文件名")
    if args.overlay_rank < 1:
        raise ValueError("--overlay-rank 从 1 开始")
    photo = opened(optional("PIL.Image"), source)
    scale, height = photo.width/args.width, getattr(args, "height", None)
    size = f"--overlay 的照片转正后是 {photo.width}×{photo.height}"
    if height and abs(photo.height-height*scale) > max(2, .01*photo.height):
        raise ValueError(f"{size}，和 --width {args.width} --height {height} 比例不同，可能裁切或旋转过")
    if max(y for _, y in points)*scale > photo.height:
        raise ValueError(f"{size}，按 --width {args.width} 换算后有山脊点落在图外，请用量点时的那张照片")
    return photo, scale


def draw_overlay(args, dem, row, points=((0, 0),)):
    """Ridges of one ranked camera over a copy of the photo, warm for near and cool for far."""
    from terrain import optional
    np, image, draw, font = (optional(n) for n in ("numpy", "PIL.Image", "PIL.ImageDraw", "PIL.ImageFont"))
    photo, scale = overlay_photo(args, points)
    width, height = photo.size
    row = dict(row, focal_px=row["focal_px"]*scale, horizon_y=row["horizon_y"]*scale)
    x, y, d = visible_ridges(np, dem, row, width, height, args.min_km, args.max_km, args.refraction)
    if not len(x):
        raise ValueError("这个机位和朝向下，画面里没有地形棱线")
    colors = np.array([(255, 50, 40), (255, 165, 0), (70, 225, 60), (0, 225, 225), (80, 120, 255), (215, 70, 255)], dtype=np.uint8)
    limits = np.geomspace(d.min(), d.max()*1.0001, len(colors)+1)
    band = np.clip(np.searchsorted(limits, d, side="right")-1, 0, len(colors)-1)
    pixels, reach = np.array(photo), max(1, round(width/2500))
    for a in range(-reach, reach+1):
        for b in range(-reach, reach+1):
            r, c = y.astype(int)+a, x.astype(int)+b
            inside = (r >= 0) & (r < height) & (c >= 0) & (c < width)
            pixels[r[inside], c[inside]] = colors[band[inside]]
    # The legend goes under the photo, which keeps its own pixel coordinates.
    foot = max(16, width//45)
    page = image.new("RGB", (width, height+foot), "white")
    page.paste(image.fromarray(pixels), (0, 0))
    pen = draw.Draw(page)
    try:
        letters = font.load_default(foot*.6)
    except TypeError:  # Pillow before 10.1 has one size.
        letters = font.load_default()
    labels = [f"#{args.overlay_rank}  {row['heading_deg'] % 360:.1f} deg", *(f"{a/1000:.3g}-{b/1000:.3g} km" for a, b in zip(limits, limits[1:]))]
    for n, text in enumerate(labels):
        left = width*n/len(labels)
        if n:
            pen.rectangle((left, height+foot*.25, left+foot*.5, height+foot*.75), fill=tuple(map(int, colors[n-1])))
        pen.text((left+foot*.7, height+foot*.15), text, fill="black", font=letters)
    # Nothing of the source file but its pixels is written.
    data = io.BytesIO()
    page.save(data, "JPEG", quality=92, subsampling=0)
    with Path(args.overlay[1]).open("xb") as out:
        out.write(data.getvalue())


def fit_inputs(args):
    points = observation(args)
    headings, fovs = search_grid(args.heading, True), search_grid(args.fov, False)
    if not 0 <= args.max_tilt <= 15:
        raise ValueError("--max-tilt 须在 0–15 度之间")
    if args.svg and (args.svg.exists() or args.svg.is_symlink()):
        raise ValueError("SVG 已存在，请另选文件名")
    if args.overlay:
        overlay_photo(args, points)
    angles = angular_grid(headings, fovs, args.step)
    return points, headings, fovs, angles


def match(args, terrain, distances):
    points, headings, fovs, angles = fit_inputs(args)
    sites = [geo.point(*site) for site in args.candidate]
    count = len(sites)*len(args.heights)
    if args.overlay and args.overlay_rank > count:
        raise ValueError(f"--overlay-rank 超出名次，这次只比 {count} 项")
    if len(points)*len(headings)*len(fovs)*count > 100_000_000:
        raise ValueError("匹配网格过大，请增大搜索步长或缩小范围")
    if len(angles)*len(distances)*count > 50_000_000:
        raise ValueError("地形采样过密，请增大 --step 或 --step-m，或缩小范围")
    ranking = []
    winner = None
    for site in sites:
        ground = None if args.elevation else terrain.sample(*site)
        eyes = args.heights if ground is None else [ground+h for h in args.heights]
        profiles = trace(terrain, site, eyes, angles, distances, args.refraction)
        for eye, profile in zip(eyes, profiles):
            slope = interpolator(angles, profile)
            fit = match_profile(points, args.width, headings, fovs, slope, args.max_tilt)
            if winner is None or fit["rmse_px"] < winner[0]["rmse_px"]:
                winner = fit, slope, profile
            row = dict(geo.coords(site), elevation_m=round(eye, 3),
                       agl_m=None if ground is None else round(eye-ground, 3))
            row.update(fit)
            ranking.append(row)
    best, slope, profile = winner
    ranking.sort(key=lambda r: r["rmse_px"])
    for row in ranking:
        row.update({key: round(row[key], 8) for key in best})
        row["heading_deg"] %= 360
    if args.overlay:
        draw_overlay(args, terrain, ranking[args.overlay_rank-1], points)
    report = fit_report(args, best, slope, ranking, points, fovs, angles, profile)
    reach = max(geo.distance(sites[0], p) for p in sites)
    if reach < 5000:
        report["warnings"].append("候选只有一处，或都在几公里内。误差小只说明此处说得通，没有排除别处相似的山形，"
                                  "可加入其他地区的候选，或用 scan.py 扫描更大范围")
    return report


def coarse_dem(args, ranking):
    """Metres per DEM cell when too coarse to separate the leading sites."""
    top = ranking[0]
    if args.dem == "terrarium":
        cell = 156543*m.cos(m.radians(top["lat"]))/2**args.zoom
    else:
        cell = 90 if args.dem == "cop90" else 0
    rivals = [r["rmse_px"] for r in ranking if (r["lat"], r["lon"]) != (top["lat"], top["lon"])]
    return cell if cell > 40 and rivals and min(rivals) < 1.5*top["rmse_px"]+.5 else None


def fit_report(args, best, slope, ranking, points, fovs, angles, profile):
    projected = []
    for x, y in points:
        az, prediction = predicted(x, args.width, best, slope)
        # Occluder identity can change discontinuously. Give the nearest
        # sampled ray rather than interpolating a fictitious ridge distance.
        j = min(len(angles)-1, round(((az-angles[0]) % 360)/(angles[1]-angles[0])))
        if abs(geo.delta(az, angles[0])) < abs(geo.delta(az, angles[j])):
            j = 0
        _, distance, z = profile[j]
        projected.append({"x": x, "y": y, "azimuth_deg": round(az, 6) % 360,
                          "predicted_y": round(prediction, 4), "residual_px": round(prediction-y, 4),
                          "ray_deg": round(angles[j], 6) % 360, "distance_m": round(distance, 3),
                          "terrain_m": round(z, 3)})
    if args.svg:
        label = {"terrarium": "AWS Terrain Tiles", "cop90": "Copernicus GLO-90",
                 "cop30": "Copernicus GLO-30"}.get(args.dem, "GeoTIFF")
        overlay(args.svg, args.width, best, points, slope, label)
    warnings = []
    error, relief_px = best["rmse_px"], relief(points, args.width, args.max_tilt)
    if len(points) < 6 or points[-1][0]-points[0][0] < args.width/4:
        warnings.append("点数少或横向覆盖窄，难以约束视场角和机位")
    x0, y0 = points[0]
    x1, y1 = points[-1]
    if max(abs(y-y0-(x-x0)*(y1-y0)/(x1-x0)) for x, y in points) < 1:
        warnings.append("采样轮廓接近直线，难以辨别朝向")
    elif level_like(error, relief_px, args.width):
        warnings.append(f"轮廓自身起伏 {relief_px:.1f} 像素，首位误差 {error:.1f} 像素，拟合和一条平线差不多，"
                        "不能靠它认地点。可换起伏明显的一段山脊，或换一批候选")
    # A few badly read points cannot explain an error this large.
    error_deg = m.degrees(error/best["focal_px"])
    if error > max(ABSENT_PX, 5*getattr(args, "pixel_error", 0)) and error_deg > ABSENT_DEG:
        warnings.append(f"首位误差 {error:.0f} 像素（约 {error_deg:.1f}°），远大于平常的量点误差，名单里可能没有正确地点。"
                        "网格或步长太粗、近坡和树木、认错山脊也会这样。可先减小步长复算，再加入别处的候选")
    key = "score" if "score" in ranking[0] else "rmse_px"
    if len(ranking) > 1 and ranking[1][key]-ranking[0][key] < .5:
        warnings.append("前两名误差相差不足半个像素，可缩小朝向步长复算，并用独立地标核验")
    cell = coarse_dem(args, ranking)
    if cell:
        warnings.append(f"当前高程约 {cell:.0f} 米一格，前几处误差相近，粗地形可能分不出高下。"
                        "可只对靠前的候选换 --dem cop30，并减小朝向、--step 和 --step-m 的步长复算")
    # A ridge a few samples away can fall between them and hide the true site.
    near = sorted(row["distance_m"] for row in projected)[len(projected)//4]
    if near < 10*args.step_m:
        warnings.append(f"有不少山脊近在 {near:.0f} 米左右，--step-m {args.step_m:g} 偏粗，可能漏掉正确机位。"
                        f"可改用 --step-m {max(10, near/10):.0f} 左右重算")
    # Crags and trees that the terrain model lacks weigh more the closer the ridge is.
    middle = sorted(row["distance_m"] for row in projected)[len(projected)//2]
    slack = best["focal_px"]*getattr(args, "dem_error_m", 8)/middle
    if slack > .003*args.width:
        warnings.append(f"山脊多半只有 {middle/1000:.1f} 公里远，高程画不出的石峰和树就能让正确机位也差 {slack:.0f} 像素左右。"
                        "不能因为误差大或名次靠后就排除一处，要靠岩石、建筑等细节来认")
    if len(fovs) > 1 and best["fov_deg"] in (fovs[0], fovs[-1]):
        warnings.append("最佳视场角位于网格边缘，可检查搜索范围")
    return {"width": args.width, "relief_px": round(relief_px, 4), "ranking": ranking, "best_points": projected,
            "warnings": warnings}


def profile(args, terrain, distances):
    site = geo.point(args.lat, args.lon)
    angles = grid(*args.azimuth, args.step, circular=True)
    if len(angles)*len(distances) > 50_000_000:
        raise ValueError("地形采样过密，请增大 --step 或 --step-m，或缩小范围")
    ground = None if args.elevation else terrain.sample(*site)
    eye = args.heights[0] + (ground or 0)
    peaks, = trace(terrain, site, [eye], angles, distances, args.refraction)
    rows = []
    for az, (slope, distance, z) in zip(angles, peaks):
        lat, lon = geo.project(site, az, distance)
        rows.append({"azimuth_deg": round(az, 7) % 360, "elevation_deg": round(m.degrees(m.atan(slope)), 7),
                     "distance_m": round(distance, 3), "terrain_m": round(z, 3),
                     "ridge_lat": round(lat, 7), "ridge_lon": round(lon, 7)})
    observer = dict(geo.coords(site), elevation_m=round(eye, 3),
                    ground_m=None if ground is None else round(ground, 3))
    return {"observer": observer, "profile": rows}


def setup(args):
    args.heights = args.elevation or args.agl or [1.7]
    if not all(m.isfinite(h) and (args.elevation is not None or h >= -100) for h in args.heights):
        raise ValueError("高度须为有限数，离地高度不低于 -100，如 --agl 2 或 --elevation 800")
    if args.cmd == "profile" and len(args.heights) != 1:
        raise ValueError("profile 每次计算一个高度，如 --agl 2。多高度比对可用 match --agl 2 10 20")
    if not 0 < args.min_km <= args.max_km <= 500:
        raise ValueError("需要 0 < --min-km ≤ --max-km ≤ 500")
    if not 0.01 <= args.step <= 90 or not 0 <= args.refraction < 1:
        raise ValueError("--step 须为 0.01–90 度，--refraction 在 [0,1) 内")
    if not 0 <= args.step_ratio <= .5:
        raise ValueError("--step-ratio 须在 0–0.5 之间，如 0.02 表示间隔随距离放大到 2%")
    distances = grid(args.min_km*1000, args.max_km*1000, args.step_m)
    if args.step_ratio:
        d, distances = args.min_km*1000, []
        while d <= args.max_km*1000:
            distances.append(d)
            d += max(args.step_m, d*args.step_ratio)
    if distances[-1] < args.max_km*1000 - 1.e-6:
        distances.append(args.max_km*1000)
    return distances


def open_dem(args):
    if args.dem == "terrarium":
        return Terrain(args.zoom, args.cache or CACHE, args.offline, args.timeout, args.max_tiles)
    from terrain import Raster
    return Raster(args.dem, args.cache or CACHE.parent, args.offline, args.timeout, args.max_tiles)


def dem_info(args, terrain):
    meta = {"source": CREDIT, "zoom": args.zoom} if args.dem == "terrarium" else terrain.info
    return dict(meta, tiles=len(terrain.seen), downloaded=terrain.downloads,
                refraction=args.refraction, min_km=args.min_km, max_km=args.max_km,
                step_m=args.step_m, step_ratio=args.step_ratio, step_deg=args.step if args.cmd == "profile" else 360/m.ceil(360/args.step))


def run(args):
    if args.cmd == "extract":
        w, h, points = extract(args.image, args.stride, args.band, args.contrast, args.dark_sky, args.columns)
        return {"width": w, "height": h, "points": [{"x": x, "y": y} for x, y in points]}
    distances = setup(args)
    terrain = open_dem(args)
    try:
        result = (profile if args.cmd == "profile" else match)(args, terrain, distances)
        result["dem"] = dem_info(args, terrain)
        return result
    finally:
        if hasattr(terrain, "close"):
            terrain.close()


def add_fit_args(p):
    p.add_argument("--width", required=True, type=int, help="照片原宽，像素")
    data = p.add_mutually_exclusive_group(required=True)
    data.add_argument("--points", help="x,y 两列 CSV，可有表头。- 从标准输入读取")
    data.add_argument("--point", type=float, nargs=2, action="append", metavar=("X", "Y"),
                      help="照片上的山脊点，左上为原点。至少重复三次")
    p.add_argument("--heading", nargs="+", required=True, type=float, metavar="DEG",
                   help="真方位。如 180、350 10（每度）或 350 10 2（跨北每 2 度）")
    p.add_argument("--fov", nargs="+", required=True, type=float, metavar="DEG",
                   help="水平视场角。如 55、40 70（每度）或 40 70 2（每 2 度）")
    p.add_argument("--max-tilt", type=float, default=3, help="水平线倾斜限度，默认 ±3 度，0 只拟合上下平移")
    p.add_argument("--svg", type=Path, help="将最佳候选曲线和观察点叠在新的 SVG 中，不包含原图")
    p.add_argument("--overlay", nargs=2, metavar=("PHOTO", "OUT.jpg"),
                   help="把看得见的地形棱线按远近着色画在照片的副本上，另存为新 JPG，不含元数据。需 NumPy 和 Pillow")
    p.add_argument("--overlay-rank", type=int, default=1, metavar="N", help="叠图画第几名，默认 1，可画第 2 名作对照")


def add_dem_args(p, scan=False, optional=False):
    default = "默认不查高程，在线源会请求瓦片" if optional else "默认 terrarium"
    p.add_argument("--dem", "--source", default=None if optional else "terrarium", metavar="SOURCE",
                   help=f"terrarium、cop90、cop30 或本地 GeoTIFF。{default}。后三种需 NumPy 和 Rasterio")
    p.add_argument("--zoom", type=int, default=10 if scan else 11, help="仅 Terrarium 瓦片级别，默认 %(default)s")
    p.add_argument("--cache", type=Path, help="缓存目录，Terrarium 按 z/x/y.png，Copernicus 按来源分子目录")
    p.add_argument("--offline", action="store_true", help="仅用本地 DEM 或已有缓存，缺瓦片即报错")
    p.add_argument("--timeout", type=float, default=15, help="单次请求超时，默认 15 秒")
    p.add_argument("--max-tiles", type=int, default=128, help="一次最多读取的不同在线源瓦片数（含缓存），默认 128")


def add_trace_args(p, scan=False, single=False):
    heights = p.add_mutually_exclusive_group()
    options = {"action": "append"} if single else {"action": "extend", "nargs": "+"}
    suffix = "，每次一个值" if single else "，可列举或重复选项"
    heights.add_argument("--agl", type=float, **options, help="相机高于 DEM 的米数，默认 1.7。"
                         "地表模型含树冠或楼顶时可为负，如 --agl -8"+suffix)
    heights.add_argument("--elevation", type=float, **options, help="直接指定相机海拔，米"+suffix)
    p.add_argument("--step", type=float, default=1 if scan else .25, help="方位采样间隔，默认 %(default)s 度")
    p.add_argument("--min-km", type=float, default=.2, help="视线采样起点，默认 0.2 km")
    p.add_argument("--max-km", type=float, default=20, help="视线采样终点，默认 20 km")
    p.add_argument("--step-m", type=float, default=200 if scan else 80, help="沿视线的距离间隔，默认 %(default)s m")
    p.add_argument("--step-ratio", type=float, default=0,
                   help="距离间隔随距离放大，如 0.02 取 --step-m 与 2%% 距离中较大者。近处细、远处粗，默认 0 不放大")
    p.add_argument("--refraction", type=float, default=1/7, help="大气折射系数，默认 1/7，设 0 仅算曲率")
    add_dem_args(p, scan)


def main():
    parser = Parser(description=__doc__+" 经纬度用 WGS84，先纬度后经度。默认联网只请求瓦片，不上传照片。")
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name, desc in [
        ("profile", "求各真方位上地形的最大仰角和遮挡点距离"),
        ("match", "用照片山脊像素搜索镜头朝向和视场角，按纵向误差给机位和高度排序"),
        ("extract", "从高对比 PNG 估读山脊点，输出可编辑的 x,y 表，完全离线"),
    ]:
        p = sub.add_parser(name, help=desc, description=desc+"。")
        default = "csv" if name == "extract" else "json"
        p.add_argument("--format", choices=("json", "csv"), default=default, help=f"标准输出格式，默认 {default}")
        if name == "extract":
            p.add_argument("image", type=Path, help="非交错的 8 位灰度或 RGB PNG，其他格式可用 prepare.py 转换")
            p.add_argument("--stride", type=int, default=16, help="横向每隔多少像素取一列，默认 16")
            p.add_argument("--band", nargs=2, type=int, metavar=("TOP", "BOTTOM"), help="只在两行之间找边界，不含下界")
            p.add_argument("--columns", nargs=2, type=int, metavar=("LEFT", "RIGHT"), help="只看这段列区间，保留原图坐标，不含右界")
            p.add_argument("--contrast", type=float, default=30, help="上下两侧最小平均亮度差，默认 30")
            p.add_argument("--dark-sky", action="store_true", help="天空较暗、地面较亮时反转明暗关系")
            continue
        if name == "profile":
            p.add_argument("lat", type=float, help="机位纬度")
            p.add_argument("lon", type=float, help="机位经度")
            p.add_argument("--azimuth", type=float, nargs=2, required=True, metavar=("START", "END"),
                           help="真北顺时针范围。350 10 跨北，0 360 为整圈，同值只取一条视线")
        else:
            p.add_argument("--candidate", nargs=2, action="append", type=float, required=True,
                           metavar=("LAT", "LON"), help="候选机位纬度、经度，可重复")
            add_fit_args(p)
        add_trace_args(p, single=name == "profile")
    args = parser.parse_args()
    try:
        result = run(args)
        if args.format == "csv":
            rows = result[{"profile": "profile", "match": "ranking", "extract": "points"}[args.cmd]]
            writer = csv.DictWriter(sys.stdout, fieldnames=list(rows[0]), lineterminator="\n")
            writer.writeheader()
            writer.writerows(rows)
        else:
            print(json.dumps(result, ensure_ascii=False, allow_nan=False))
    except (OSError, ValueError, csv.Error, ArithmeticError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
