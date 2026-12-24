#!/usr/bin/env python3
"""把答案画成一张图：左边地图标机位、朝向扇形、误差圈、地标和视线，右边是照片和对比图。需 Pillow。"""
import argparse
import hashlib
import io
import json
import math
import os
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import geo
import horizon
import layout
import maptiles
from sites import bbox_ok
from terrain import optional

SIDE, GAP, INK, FAINT = 1000, 24, "#1d2430", "#667085"
RED, ORANGE, BLUE = (222, 45, 38), (255, 170, 0), (20, 110, 230)
FONTS = {
    "darwin": ["/System/Library/Fonts/Hiragino Sans GB.ttc", "/System/Library/Fonts/PingFang.ttc",
               "/System/Library/Fonts/STHeiti Medium.ttc", "/System/Library/Fonts/Supplemental/Songti.ttc",
               "/System/Library/Fonts/AppleSDGothicNeo.ttc"],
    "win32": [f"{os.environ.get('WINDIR', 'C:/Windows')}/Fonts/{n}" for n in
              ("msyh.ttc", "simhei.ttf", "simsun.ttc", "meiryo.ttc", "malgun.ttf")],
    "linux": ["/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc", "/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc",
              "/usr/share/fonts/google-noto-cjk/NotoSansCJK-Regular.ttc", "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
              "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc", "/usr/share/fonts/truetype/arphic/uming.ttc"]}


# Text with fonts already on this computer.

class Type:
    """Draws each character with the first installed font that has it."""

    def __init__(self, chosen=None):
        self.lib = optional("PIL.ImageFont")
        paths = [str(chosen)] if chosen else []
        if chosen and not Path(chosen).is_file():
            raise ValueError(f"没有这个字体文件 {chosen}")
        paths += [p for p in FONTS.get(sys.platform, FONTS["linux"]) if Path(p).is_file()]
        if shutil.which("fc-list") and sys.platform not in ("darwin", "win32"):
            for lang in ("zh", "ja", "ko"):
                listed = subprocess.run(["fc-list", f":lang={lang}", "file"], capture_output=True, text=True, timeout=20).stdout
                paths += [v.strip().rstrip(":") for v in listed.splitlines()][:2]
        self.paths, self.sizes, self.known, self.missing = list(dict.fromkeys(paths)), {}, {}, set()
        if not any(self.has(i, "机") for i in range(len(self.paths))):
            raise ValueError("这台电脑上没找到中文字体。Debian 或 Ubuntu 可装 fonts-noto-cjk，"
                             "也可用 --font 指定一个已有的 .ttf、.ttc 或 .otf 文件")

    def font(self, i, size):
        if (i, size) not in self.sizes:
            self.sizes[i, size] = self.lib.truetype(self.paths[i], size)
        return self.sizes[i, size]

    def has(self, i, char):
        if (i, char) not in self.known:
            try:
                font = self.font(i, 32)
                shapes = [(bytes(m), m.size) for m in (font.getmask(c) for c in (char, "\U0010fffe"))]
                self.known[i, char] = shapes[0] != shapes[1]
            except OSError:
                self.known[i, char] = False
        return self.known[i, char]

    def runs(self, text):
        out = []
        for c in text:
            i = next((i for i in range(len(self.paths)) if c == " " or self.has(i, c)), None)
            if i is None:
                self.missing.add(c)
                i, c = 0, "?"
            if out and (out[-1][0] == i or c == " "):
                out[-1][1] += c
            else:
                out.append([i, c])
        return out

    def width(self, text, size):
        return sum(self.font(i, size).getlength(t) for i, t in self.runs(text))

    def wrap(self, text, size, room):
        """Break between any two CJK characters, but keep Latin words and numbers whole when they fit."""
        words, lines = [], [""]
        for c in str(text):
            solid = c.isascii() and c != " "
            if words and solid and words[-1][-1].isascii() and words[-1][-1] != " ":
                words[-1] += c
            else:
                words.append(c)
        for word in words:
            for piece in [word] if self.width(word, size) <= room else word:
                if self.width(lines[-1]+piece, size) > room and lines[-1]:
                    lines.append("")
                lines[-1] += piece if lines[-1] else piece.lstrip()
        return [v.rstrip() for v in lines if v.strip()] or [""]

    def write(self, pen, xy, text, size, fill=INK, halo=None):
        """Every font shares the baseline, so mixed scripts line up."""
        x, y = xy
        for i, t in self.runs(text):
            font = self.font(i, size)
            pen.text((x, y+size), t, font=font, fill=fill, anchor="ls",
                     stroke_width=max(1, size//8) if halo else 0, stroke_fill=halo)
            x += font.getlength(t)


# Map geometry in Web Mercator, measured from the camera so that 180° is nothing special.

class Frame:
    def __init__(self, camera, crs, points, span_m=None, side=SIDE):
        self.camera, self.crs, self.side = camera, crs, side
        self.u0 = self.raw(camera)[0]
        x, y = self.unit(camera)
        if span_m:
            edge = [self.unit(geo.project(camera, b, span_m/2)) for b in (90, 270)]
            self.k = side/(edge[0][0]-edge[1][0])
        else:
            xs, ys = zip(*map(self.unit, points))
            x, y = (min(xs)+max(xs))/2, (min(ys)+max(ys))/2
            self.k = .84*side/max(max(xs)-min(xs), max(ys)-min(ys))
        self.left, self.top = x-side/2/self.k, y-side/2/self.k

    def raw(self, p):
        """Fractions of the whole Mercator square."""
        if self.crs == "gcj02":
            p = maptiles.gcj(*p)
        return tuple(v/256 for v in maptiles.world(*p, 0))

    def unit(self, p):
        u, v = self.raw(p)
        return (u-self.u0+.5) % 1-.5, v

    def px(self, p):
        u, v = self.unit(p)
        return (u-self.left)*self.k, (v-self.top)*self.k

    def lat(self, y):
        return maptiles.inverse(0, (self.top+y/self.k)*256, 0)[0]

    def metres_per_px(self):
        return 2*math.pi*geo.R*math.cos(math.radians(self.lat(self.side/2)))/self.k


def zoom_for(frame, a):
    low, high = {"gsi": (14, 18), "modis": (0, 9)}.get(a.source, (0, 19))
    z = a.zoom if a.zoom is not None else min(high, max(low, round(math.log2(frame.k/256))))
    while a.zoom is None and z > low and len(tiles_for(frame, z)) > a.max_tiles:
        z -= 1
    if len(tiles_for(frame, z)) > a.max_tiles:
        raise ValueError(f"底图要 {len(tiles_for(frame, z))} 张瓦片，超过 --max-tiles {a.max_tiles}。"
                         "可用 --span-m 缩小范围，或换范围更大的图源")
    return z


def tiles_for(frame, z):
    """Column counted from the frame, wrapped column, row."""
    n, w = 2**z, frame.side/frame.k
    x0, y0 = (frame.u0+frame.left)*n, frame.top*n
    return [(i, i % n, j) for j in range(max(0, math.floor(y0)), min(n, math.ceil(y0+w*n)))
            for i in range(math.floor(x0), math.ceil(x0+w*n))]


def basemap(frame, a, image):
    """Background picture of the frame and what to say about where it came from."""
    size = frame.side
    empty = image.new("RGB", (size, size), "#e9ecef")
    if a.map:
        return local_map(frame, a, image, empty)
    if not (a.source or a.template):
        return empty, {"credit": "无底图，只画相对位置", "tiles": 0}
    z = zoom_for(frame, a)
    a.zoom = z
    template, credit = maptiles.provider(a)
    wanted = tiles_for(frame, z)
    info = {"credit": a.credit or credit+(f"，{a.date}（UTC）" if a.date else ""), "zoom": z, "tiles": len(wanted)}
    if a.dry_run:
        return empty, info
    root = a.cache/hashlib.sha256(template.encode()).hexdigest()[:20]/str(z)

    def pull(tile):
        _, x, y = tile
        url = template.replace("{z}", str(z)).replace("{x}", str(x)).replace("{y}", str(y))
        for left in (1, 0):  # One more try, since single tiles do get dropped.
            try:
                return maptiles.load_tile(url, root/str(x)/str(y), a.offline, a.timeout)
            except ValueError as exc:
                error = exc
            if a.offline or not left:
                return error
            time.sleep(1)
    with ThreadPoolExecutor(3) as pool:
        got = list(pool.map(pull, wanted))
    lost = [v for v in got if isinstance(v, ValueError)]
    if len(lost) == len(got):
        raise ValueError(f"底图一张也没取到。{lost[0]}。没有网络时可用 --map 本地图片，或不给图源")
    left, top = min(t[0] for t in wanted), min(t[2] for t in wanted)
    big = image.new("RGB", (256*(max(t[0] for t in wanted)-left+1), 256*(max(t[2] for t in wanted)-top+1)), "#e9ecef")
    for (i, _, j), v in zip(wanted, got):
        if not isinstance(v, ValueError):
            with image.open(io.BytesIO(v[0])) as tile:
                big.paste(tile.convert("RGB"), ((i-left)*256, (j-top)*256))
    n = 256*2**z
    x, y, w = (frame.u0+frame.left)*n-left*256, frame.top*n-top*256, size/frame.k*n
    info.update(downloaded=sum(not isinstance(v, ValueError) and v[2] for v in got), failed=len(lost))
    return big.transform((size, size), image.Transform.EXTENT, (x, y, x+w, y+w), image.Resampling.BICUBIC,
                         fillcolor="#e9ecef"), info


def local_map(frame, a, image, empty):
    """A picture from maptiles.py mosaic, or any north-up Mercator picture with known corners."""
    sidecar = Path(str(a.map)+".json")
    pic = opened(image, a.map)
    if a.map_bbox:
        s, w, n, e = bbox_ok(a.map_bbox)
        (x0, y0), (x1, y1) = frame.raw((n, w)), frame.raw((s, e))
        info = {"credit": a.credit or f"本地图片 {a.map.name}"}
    elif sidecar.is_file():
        meta = json.loads(sidecar.read_text(encoding="utf-8"))
        maptiles.locate(meta, xy=(0, 0))
        if meta["layer_crs"] != a.layer_crs:
            raise ValueError(f"底图坐标系是 {meta['layer_crs']}，请加 --layer-crs {meta['layer_crs']}")
        if (meta["width"], meta["height"]) != pic.size:
            raise ValueError("底图尺寸与同名 .json 不符，可能裁剪或缩放过")
        n = 256*2**meta["zoom"]
        x0, y0 = meta["x0"]*256/n, meta["y0"]*256/n
        x1, y1 = x0+meta["width"]/n, y0+meta["height"]/n
        info = {"credit": a.credit or meta.get("source") or f"本地图片 {a.map.name}"}
    else:
        raise ValueError("本地底图需要坐标。用 maptiles.py mosaic 输出的 PNG 和同名 .json，或加 --map-bbox 南 西 北 东")
    # Shift by whole turns so that a map just across 180° still meets the frame.
    middle = frame.u0+frame.left+frame.side/2/frame.k
    turn = round(middle-(x0+x1)/2)
    sx, sy = pic.width/(x1-x0), pic.height/(y1-y0)
    x, y = (frame.u0+frame.left-turn-x0)*sx, (frame.top-y0)*sy
    box = (x, y, x+frame.side/frame.k*sx, y+frame.side/frame.k*sy)
    if box[2] <= 0 or box[3] <= 0 or box[0] >= pic.width or box[1] >= pic.height:
        raise ValueError("本地底图没有盖住机位和地标，核对坐标，或用 --span-m 缩小范围")
    out = pic.transform(empty.size, image.Transform.EXTENT, box, image.Resampling.BICUBIC, fillcolor="#e9ecef")
    return out, dict(info, tiles=0)


# Placing marks so that nothing covers anything else.

def overlaps(a, b):
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def free_spot(anchor, size, used, bounds, start=0, lines=()):
    """Nearest free place for a tag around its anchor, off the lines if that can be had, or None."""
    if lines:
        box = free_spot(anchor, size, [*used, *lines], bounds, start)
        if box:
            return box
    w, h = size
    for far in (0, 12, 26, 44, 70, 100, 140, 190):
        for k in range(16):
            t = math.radians(start+k*22.5*(-1 if k % 2 else 1))
            x = anchor[0]+math.sin(t)*(w/2+12+far)-w/2
            y = anchor[1]-math.cos(t)*(h/2+12+far)-h/2
            box = (x, y, x+w, y+h)
            if (box[0] >= bounds[0] and box[1] >= bounds[1] and box[2] <= bounds[2] and box[3] <= bounds[3]
                    and not any(overlaps(box, u) for u in used)):
                return box
    return None


def tag(pen, type_, box, text, size, color, anchor=None, scale=1):
    s = scale
    if anchor:
        middle = (box[0]+box[2])/2*s, (box[1]+box[3])/2*s
        pen.line((anchor[0]*s, anchor[1]*s, *middle), fill="white", width=4*s)
        pen.line((anchor[0]*s, anchor[1]*s, *middle), fill=color, width=2*s)
    pen.rounded_rectangle([v*s for v in box], radius=7*s, fill=color, outline="white", width=2*s)
    x = (box[0]+box[2]-type_.width(text, size))/2
    type_.write(pen, (x*s, ((box[1]+box[3])/2-size*.62)*s), text, size*s, "white")


def beads(points, step=12):
    """Small boxes strung along a line, so that tags can keep off it."""
    out = []
    for (x, y), (u, v) in zip(points, points[1:]):
        n = max(1, math.ceil(math.hypot(u-x, v-y)/step))
        out += [(x+(u-x)*i/n-3, y+(v-y)*i/n-3, x+(u-x)*i/n+3, y+(v-y)*i/n+3) for i in range(n+1)]
    return out


def nice(value):
    """Largest 1, 2 or 5 times a power of ten not above the value."""
    base = 10**math.floor(math.log10(value))
    return max(n*base for n in (1, 2, 5) if n*base <= value)


def spell(metres):
    return f"{metres/1000:.4g} 公里" if metres >= 1000 else f"{metres:.3g} 米"


def clip(a, b, side):
    """Where the segment from a, inside the frame, towards b leaves the frame."""
    t = 1.
    for p, d in ((a[0], b[0]-a[0]), (a[1], b[1]-a[1])):
        if d > 0:
            t = min(t, (side-p)/d)
        elif d < 0:
            t = min(t, -p/d)
    return a[0]+t*(b[0]-a[0]), a[1]+t*(b[1]-a[1])


def along(start, bearing, metres, steps=24):
    return [geo.project(start, bearing, metres*i/steps) for i in range(steps+1)]


def draw_map(frame, back, a, marks, reach, type_, lib):
    image, draw = lib
    s, side = 2, frame.side
    page = back.resize((side*s, side*s), image.Resampling.BICUBIC).convert("RGBA")
    cam, lines = frame.px(a.camera), []

    def layer(paint):
        over = image.new("RGBA", page.size, (0, 0, 0, 0))
        paint(draw.Draw(over))
        page.alpha_composite(over)

    def scaled(points):
        return [(x*s, y*s) for x, y in map(frame.px, points)]
    if a.heading is not None and a.fov:
        n = max(8, round(a.fov/2))
        arc = [geo.project(a.camera, a.heading-a.fov/2+a.fov*i/n, reach) for i in range(n+1)]
        shape = scaled(along(a.camera, a.heading-a.fov/2, reach)+arc+along(a.camera, a.heading+a.fov/2, reach)[::-1])
        lines += beads([(x/s, y/s) for x, y in shape])
        layer(lambda pen: pen.polygon(shape, fill=(*ORANGE, 62)))
        layer(lambda pen: pen.line(shape+shape[:1], fill=(*ORANGE, 255), width=3*s, joint="curve"))
    radius_px = None
    if a.error_m:
        ring = scaled([geo.project(a.camera, b, a.error_m) for b in range(0, 361, 3)])
        radius_px = a.error_m/frame.metres_per_px()
        lines += beads([(x/s, y/s) for x, y in ring])
        layer(lambda pen: pen.polygon(ring, fill=(*RED, 38)))
        layer(lambda pen: (pen.line(ring, fill=(255, 255, 255, 255), width=5*s), pen.line(ring, fill=(*RED, 255), width=3*s)))
    pen = draw.Draw(page)
    if a.heading is not None:
        line = scaled(along(a.camera, a.heading, reach))
        lines += beads([(x/s, y/s) for x, y in line])
        for i in range(0, len(line)-1, 2):
            pen.line(line[i:i+2], fill=ORANGE, width=3*s)
        (x0, y0), (x1, y1) = line[-2:]
        t = math.atan2(y1-y0, x1-x0)
        pen.polygon([(x1, y1)]+[(x1-16*s*math.cos(t+d), y1-16*s*math.sin(t+d)) for d in (.45, -.45)], fill=ORANGE)
    ends = {}
    for m in marks:
        if m["lat"] is None:
            continue
        spot = frame.px((m["lat"], m["lon"]))
        m["on_map"] = 0 <= spot[0] <= side and 0 <= spot[1] <= side
        ends[m["id"]] = spot if m["on_map"] else clip(cam, spot, side)
        line = [(cam[0]*s, cam[1]*s), (ends[m["id"]][0]*s, ends[m["id"]][1]*s)]
        if m["on_map"]:
            line = scaled(along(a.camera, m["bearing_deg"], m["distance_m"]))
        lines += beads([(x/s, y/s) for x, y in line])
        pen.line(line, fill="white", width=5*s)
        pen.line(line, fill=BLUE, width=2*s)
    bounds = (6, 6, side-6, side-6)
    bar = nice(side*.26*frame.metres_per_px())
    long = bar/frame.metres_per_px()
    words = spell(bar)
    block = (14, side-58, 14+max(long, type_.width(words, 20))+24, side-14)
    north = (side-58, 14, side-14, 84)
    used = [block, north]
    for x, y in [cam, *(p for k, p in ends.items() if next(m for m in marks if m["id"] == k)["on_map"])]:
        used.append((x-10, y-10, x+10, y+10))
    pen.rounded_rectangle([v*s for v in block], radius=6*s, fill=(255, 255, 255, 235))
    type_.write(pen, ((block[0]+12)*s, (block[1]+4)*s), words, 20*s)
    y = (block[3]-10)*s
    pen.line([((block[0]+12)*s, y-7*s), ((block[0]+12)*s, y), ((block[0]+12+long)*s, y), ((block[0]+12+long)*s, y-7*s)],
             fill=INK, width=3*s)
    pen.rounded_rectangle([v*s for v in north], radius=6*s, fill=(255, 255, 255, 235))
    cx = (north[0]+north[2])/2
    pen.polygon([(cx*s, 20*s), ((cx-10)*s, 46*s), (cx*s, 40*s), ((cx+10)*s, 46*s)], fill=INK)
    type_.write(pen, ((cx-10)*s, 52*s), "北", 20*s)
    for m in marks:
        if m["id"] not in ends:
            continue
        x, y = ends[m["id"]]
        if m["on_map"]:
            pen.ellipse(((x-6)*s, (y-6)*s, (x+6)*s, (y+6)*s), fill=BLUE, outline="white", width=2*s)
        size = type_.width(m["id"], 20)+16, 30
        box = free_spot((x, y), size, used, bounds, geo.bearing(a.camera, (m["lat"], m["lon"])), lines)
        if box is None:
            raise ValueError(f"图上放不下编号 {m['id']}，地标太密，减少几个或用 --span-m 换个范围")
        used.append(box)
        tag(pen, type_, box, m["id"], 20, BLUE, (x, y), s)
    x, y = cam
    pen.ellipse(((x-9)*s, (y-9)*s, (x+9)*s, (y+9)*s), fill=RED, outline="white", width=3*s)
    words = "机位" if a.error_m else "机位，未给误差"
    size = type_.width(words, 20)+18, 30
    box = free_spot(cam, size, used, bounds, 180 if a.heading is None else a.heading+180, lines)
    if box:
        tag(pen, type_, box, words, 20, RED, cam, s)
    pen.rectangle((0, 0, side*s-1, side*s-1), outline="#98a2b3", width=2*s)
    return page.convert("RGB").resize((side, side), image.Resampling.LANCZOS), radius_px


# Pictures.

def opened(image, path):
    """Upright pixels only. Nothing else from the file is carried along."""
    ops = optional("PIL.ImageOps")
    try:
        with image.open(path) as im:
            upright = ops.exif_transpose(im).convert("RGB")
    except FileNotFoundError:
        raise ValueError(f"没有这个文件 {path}") from None
    except (OSError, SyntaxError, image.DecompressionBombError) as exc:
        raise ValueError(f"图片无法打开 {path}。底图请用 PNG 或 JPEG。{exc}") from exc
    clean = image.new("RGB", upright.size)
    clean.paste(upright)
    return clean


def covered(pic, boxes, draw, name):
    """Solid blocks, since blurred plates and faces can sometimes be recovered."""
    pen = draw.Draw(pic)
    for x, y, w, h in boxes:
        if w <= 0 or h <= 0 or x >= pic.width or y >= pic.height or x+w <= 0 or y+h <= 0:
            raise ValueError(f"{name}的遮挡框 {x} {y} {w} {h} 不在图内，图宽 {pic.width}，图高 {pic.height}")
        pen.rectangle((x, y, x+w-1, y+h-1), fill="#4a4f57")


def framed(pic, pins, room, type_, lib):
    """Scale to fit and number the marked spots. The spot itself stays visible inside a ring."""
    image, draw = lib
    k = min(room[0]/pic.width, room[1]/pic.height)
    w, h = max(1, round(pic.width*k)), max(1, round(pic.height*k))
    out = pic.resize((w, h), image.Resampling.LANCZOS)
    s = 2
    big = out.resize((w*s, h*s), image.Resampling.BICUBIC)
    pen = draw.Draw(big)
    spots = {i: (x*k, y*k) for i, (x, y) in pins.items()}
    used = [(x-12, y-12, x+12, y+12) for x, y in spots.values()]
    for i, (x, y) in spots.items():
        size = type_.width(i, 20)+16, 30
        box = free_spot((x, y), size, used, (3, 3, w-3, h-3))
        if box is None:
            raise ValueError(f"照片上放不下编号 {i}，标记太密或图太小")
        used.append(box)
        tag(pen, type_, box, i, 20, BLUE, None, s)
        cx, cy = min(max(x, box[0]), box[2]), min(max(y, box[1]), box[3])
        gap = math.hypot(cx-x, cy-y)
        if gap > 11:
            start = (x+(cx-x)*10/gap)*s, (y+(cy-y)*10/gap)*s
            pen.line((*start, cx*s, cy*s), fill="white", width=4*s)
            pen.line((*start, cx*s, cy*s), fill=BLUE, width=2*s)
        pen.ellipse(((x-10)*s, (y-10)*s, (x+10)*s, (y+10)*s), outline="white", width=5*s)
        pen.ellipse(((x-9)*s, (y-9)*s, (x+9)*s, (y+9)*s), outline=BLUE, width=3*s)
    return big.resize((w, h), image.Resampling.LANCZOS)


# Putting it together.

def table(a, width):
    """One row per number: where it is, and whether the picture agrees."""
    pins = {i: (float(x), float(y)) for i, x, y in a.pin}
    names = dict(a.name)
    rows, warnings = [], []
    ids = [m[0] for m in a.landmark]
    for i in dict.fromkeys([*ids, *pins, *(p[0] for p in a.compare_pin)]):
        if not 1 <= len(i) <= 3:
            raise ValueError(f"编号 {i} 太长，用 1–3 个字符")
        row = {"id": i, "name": names.get(i, ""), "lat": None, "lon": None}
        if i in ids:
            _, lat, lon, name = a.landmark[ids.index(i)]
            spot = geo.point(float(lat), float(lon))
            row.update(name=name, **geo.coords(spot), distance_m=round(geo.distance(a.camera, spot), 1),
                       bearing_deg=round(geo.bearing(a.camera, spot), 2))
            if a.heading is not None and a.fov:
                off = geo.delta(row["bearing_deg"], a.heading)
                row["in_view"] = abs(off) <= a.fov/2
                if width and i in pins and a.fov < 180:
                    focal = geo.focal_px(width, a.fov)
                    x = geo.image_x(off, width, focal)
                    seen = geo.pixel_offset(pins[i][0], width, focal)
                    row.update(photo_x=pins[i][0], expected_x=None if x is None else round(x, 1),
                               off_deg=round(seen-off, 2))
                    if abs(row["off_deg"]) > 3:
                        warnings.append(f"{i} 号{name}在照片里的方向与地图差 {abs(row['off_deg']):.1f}°，核对地标、朝向、视场角和裁切")
                elif not row["in_view"]:
                    warnings.append(f"{i} 号{name}在朝向扇形之外")
        rows.append(row)
    if len(set(ids)) != len(ids):
        raise ValueError("地标编号重复")
    return rows, warnings


def describe(r):
    text = r["name"] or "照片与对比图上的同一处"
    if r["lat"] is None:
        return text
    text += f"　距机位 {spell(r['distance_m'])}，方位 {r['bearing_deg']:.1f} 度"
    if "off_deg" in r:
        gap = round(r["off_deg"], 1)
        text += f"，照片上偏{'右' if gap > 0 else '左'} {abs(gap)} 度" if gap else "，与照片方向一致"
    elif r.get("in_view") is False:
        text += "，不在朝向扇形内"
    return text+("" if r.get("on_map", True) else "，在地图范围外")


def facts(a, radius_px):
    lat, lon = a.camera
    out = [f"机位 {lat:.6f}, {lon:.6f}（纬度在前，WGS84）"]
    if a.error_m:
        small = "，圈太小，图上只剩一个点" if radius_px < 9 else ""
        out.append(f"红圈为误差圈，半径 {spell(a.error_m)}{small}")
    else:
        out.append("未给误差，图上的机位不代表精确位置")
    if a.heading is None:
        out.append("未给朝向")
    else:
        out.append(f"朝向 {a.heading:.1f} 度（真北顺时针），"
                   + (f"橙色扇形为水平视场角 {a.fov:.1f} 度，长度只作示意" if a.fov else "未给视场角，只画方向"))
    return out


def compose(a):
    image, draw = lib = optional("PIL.Image"), optional("PIL.ImageDraw")
    type_ = Type(a.font)
    a.camera = geo.point(*a.camera)
    if a.heading is not None:
        a.heading = geo.angle(a.heading)
    if a.fov is not None and (a.heading is None or not 0 < a.fov <= 360):
        raise ValueError("--fov 需要 0–360 度，并同时给出 --heading")
    if a.error_m is not None and not 0 < a.error_m < 2.e6:
        raise ValueError("--error-m 须为正数，单位米")
    if a.span_m is not None and not 20 <= a.span_m <= 2.e7:
        raise ValueError("--span-m 范围为 20 米到 2 万公里")
    if a.layer_crs == "gcj02" and a.source:
        raise ValueError("内置图源是 WGS84，不要加 --layer-crs gcj02")
    if not 1 <= a.max_tiles <= 256 or not 0 < a.timeout <= 300:
        raise ValueError("--max-tiles 范围 1–256，--timeout 范围 0–300 秒")
    pictures = []
    for path, pins, hide, caption in ((a.photo, a.pin, a.hide, a.caption or "照片"),
                                      (a.compare, a.compare_pin, a.hide_compare, a.compare_caption or "对比图")):
        if path is None:
            if pins or hide:
                raise ValueError("给了 --compare-pin 或 --hide-compare，但没有 --compare")
            continue
        pic = opened(image, path)
        spots = {i: (float(x), float(y)) for i, x, y in pins}
        if any(not (0 <= x <= pic.width and 0 <= y <= pic.height) for x, y in spots.values()):
            raise ValueError(f"{caption}上的标记超出图片，图宽 {pic.width}，图高 {pic.height}，坐标按转正后的画面")
        covered(pic, hide, draw, caption)
        pictures.append((pic, spots, caption))
    marks, warnings = table(a, pictures[0][0].width)
    if a.error_m is None:
        warnings.insert(0, "未给误差。图上已写明，可用 --error-m 补上")
    known = [(m["lat"], m["lon"]) for m in marks if m["lat"] is not None]
    farthest = max((m["distance_m"] for m in marks if m["lat"] is not None), default=0)
    reach = (a.span_m*.36 if a.span_m else max(farthest*1.08, 3*(a.error_m or 0), 0 if farthest else 200))
    points = [a.camera, *known]
    if a.error_m:
        points += [geo.project(a.camera, b, a.error_m) for b in range(0, 360, 15)]
    if a.heading is not None:
        half = (a.fov or 0)/2
        points += [geo.project(a.camera, a.heading+t*half, reach) for t in (-1, -.5, 0, .5, 1)]
    if len(points) == 1:
        points += [geo.project(a.camera, b, reach) for b in (0, 90, 180, 270)]
    frame = Frame(a.camera, a.layer_crs, points, a.span_m)
    back, info = basemap(frame, a, image)
    report = {"camera": geo.coords(a.camera), "heading_deg": a.heading, "fov_deg": a.fov, "error_m": a.error_m,
              "metres_per_px": round(frame.metres_per_px(), 4), "basemap": info}
    if a.dry_run:
        return None, dict(report, landmarks=marks, warnings=warnings)
    left, radius_px = draw_map(frame, back, a, marks, reach, type_, lib)
    if info.get("failed"):
        warnings.append(f"有 {info['failed']} 张底图瓦片没取到，图上为灰块")

    beside = len(pictures) == 2 and not a.stack
    wide = 1640 if beside else 1100
    each = (wide-GAP)//2 if beside else wide
    lines = [(r, type_.wrap(describe(r), 24, wide-60)) for r in marks]
    deep = sum(34*len(t)+10 for _, t in lines)
    rows = len(pictures) if a.stack else 1
    tall = max(420, (SIDE-deep-44*rows-GAP)//rows)
    shots = [(framed(p, pins, (each, tall), type_, lib), type_.wrap(c, 24, each)) for p, pins, c in pictures]
    title = type_.wrap(a.title, 38, SIDE+GAP+wide) if a.title else []
    notes = [t for v in facts(a, radius_px) for t in type_.wrap(v, 24, SIDE)]
    notes += [t for t in type_.wrap(f"底图：{info['credit']}", 20, SIDE)]
    head = GAP+50*len(title)+(12 if title else 0)
    bottoms = [im.height+34*len(c)+10 for im, c in shots]
    right = (sum(bottoms)+GAP*(len(shots)-1) if a.stack else max(bottoms))+GAP+deep
    remark = type_.wrap(a.note, 24, wide) if a.note else []
    right += 34*len(remark)
    page = image.new("RGB", (SIDE+wide+3*GAP, math.ceil(head+max(SIDE+16+34*len(notes), right)+GAP)), "white")
    pen = draw.Draw(page)
    for k, text in enumerate(title):
        type_.write(pen, (GAP, GAP+50*k), text, 38)
    page.paste(left, (GAP, head))
    y = head+SIDE+14
    for text in notes:
        type_.write(pen, (GAP, y), text, 24 if text not in notes[-1:] else 20, INK if text not in notes[-1:] else FAINT)
        y += 34
    x0, y = 2*GAP+SIDE, head
    x = x0
    for (im, caption), used in zip(shots, bottoms):
        page.paste(im, (x, y))
        for k, text in enumerate(caption):
            type_.write(pen, (x, y+im.height+6+34*k), text, 24, FAINT)
        if a.stack:
            y += used+GAP
        else:
            x += each+GAP
    y = y if a.stack else head+max(bottoms)+GAP
    for r, text in lines:
        size = max(34, type_.width(r["id"], 20)+16)
        tag(pen, type_, (x0, y+1, x0+size, y+31), r["id"], 20, BLUE)
        for k, t in enumerate(text):
            type_.write(pen, (x0+56, y+34*k), t, 24)
        y += 34*len(text)+10
    for text in remark:
        type_.write(pen, (x0, y), text, 24, FAINT)
        y += 34
    if type_.missing:
        warnings.append(f"已有字体里没有这些字，图上以 ? 代替：{''.join(sorted(type_.missing))}。可用 --font 换字体")
    return page, dict(report, landmarks=marks, size=list(page.size), warnings=warnings)


def run(a):
    kind = {".png": "PNG", ".jpg": "JPEG", ".jpeg": "JPEG"}.get(a.out.suffix.lower())
    if not kind:
        raise ValueError("--out 请用 .png 或 .jpg")
    if a.out.exists():
        raise ValueError(f"输出文件已存在 {a.out}")
    page, report = compose(a)
    if page is None:
        return report
    options = {"quality": 90, "subsampling": 0} if kind == "JPEG" else {"optimize": True}
    layout.save(a.out, lambda f: page.save(f, kind, **options))
    return dict({"out": str(a.out)}, **report)


def main():
    p = argparse.ArgumentParser(description=__doc__+" 坐标为 WGS84，纬度在前。照片只在本机处理，成图不含原照片的元数据。")
    p.add_argument("photo", type=Path)
    p.add_argument("-o", "--out", type=Path, required=True, help="新的 .png 或 .jpg 文件")
    g = p.add_argument_group("答案")
    g.add_argument("--camera", type=float, nargs=2, required=True, metavar=("LAT", "LON"))
    g.add_argument("--error-m", type=float, help="机位误差半径，米。不给时图上写明未给误差")
    g.add_argument("--heading", type=float, help="镜头中心的真方位")
    g.add_argument("--fov", type=float, help="水平视场角，度")
    g.add_argument("--landmark", nargs=4, action="append", default=[], metavar=("ID", "LAT", "LON", "NAME"),
                   help="地标的编号、坐标和名称，编号 1–3 个字符，可重复")
    g.add_argument("--title", help="图上方的标题")
    g.add_argument("--note", help="右下角的一段说明")
    g = p.add_argument_group("照片和对比图")
    pixel = dict(nargs=3, action="append", default=[], metavar=("ID", "X", "Y"))
    box = dict(type=int, nargs=4, action="append", default=[], metavar=("X", "Y", "W", "H"))
    g.add_argument("--pin", **pixel, help="编号在照片上的像素位置，左上角起算，可重复。编号与地标相同时核对方向")
    g.add_argument("--compare", type=Path, help="街景、实拍等对比图")
    g.add_argument("--compare-pin", **pixel, help="同一编号在对比图上的位置")
    g.add_argument("--name", nargs=2, action="append", default=[], metavar=("ID", "NAME"), help="没有坐标的编号叫什么")
    g.add_argument("--caption", help="照片下方的文字，默认“照片”")
    g.add_argument("--compare-caption", help="对比图下方的文字，宜写来源、作者和许可")
    g.add_argument("--hide", **box, help="照片上要遮住的人脸、车牌，涂成实心块，可重复")
    g.add_argument("--hide-compare", **box, help="对比图上要遮住的区域")
    g.add_argument("--stack", action="store_true", help="两张图上下排，适合横幅很宽的照片")
    g = p.add_argument_group("底图，都不给时只画相对位置，不联网")
    one = g.add_mutually_exclusive_group()
    one.add_argument("--source", choices=("gsi", "modis"), help="日本国土地理院航空影像，或逐日 MODIS，同 maptiles.py")
    one.add_argument("--template", help="获准使用的 256 像素 HTTPS XYZ 模板")
    one.add_argument("--map", type=Path, help="本地底图。maptiles.py mosaic 的 PNG，或配 --map-bbox 的正北朝上截图")
    g.add_argument("--map-bbox", type=float, nargs=4, metavar=("S", "W", "N", "E"), help="本地底图四边的坐标")
    g.add_argument("--layer-crs", choices=("wgs84", "gcj02"), default="wgs84", help="底图的坐标系，输入坐标始终为 WGS84")
    g.add_argument("--credit", help="底图署名，默认按图源填写")
    g.add_argument("--date", help="MODIS 的 UTC 日期")
    g.add_argument("--span-m", type=float, help="以机位为中心，地图横向多少米。默认装下所有地标")
    g.add_argument("--zoom", type=int, help="默认自动选")
    g.add_argument("--cache", type=Path, default=horizon.CACHE.parent/"xyz", help="瓦片缓存，与 maptiles.py 共用")
    g.add_argument("--offline", action="store_true", help="只用缓存")
    g.add_argument("--max-tiles", type=int, default=36, help="默认 36，最大 256")
    g.add_argument("--timeout", type=float, default=20)
    g.add_argument("--dry-run", action="store_true", help="只算要取多少张瓦片，不联网，不出图")
    p.add_argument("--font", type=Path, help="中文字体文件，默认用系统已有的")
    a = p.parse_args()
    try:
        print(json.dumps(run(a), ensure_ascii=False, indent=1, allow_nan=False))
    except (ValueError, OSError, KeyError, TypeError) as exc:
        p.error(str(exc))


if __name__ == "__main__":
    main()
