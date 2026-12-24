#!/usr/bin/env python3
"""把一片区域切成格子取俯视影像，按文字、俯视参考图或颜色形状排先后，输出坐标和拼图。需 NumPy 和 Pillow。"""
import argparse
import csv
import io
import json
import math
import sqlite3
import time
from pathlib import Path

import geo
import horizon
import overpass
from layout import save
from satview import cells, model, pictures, simple
from terrain import optional

NOTE = "分数只在本次结果里排先后，不是概率，区域里没有目标时第 1 名照样有几分。排在后面或没列出，不等于那里没有。请逐格看图核实。"


class Store:
    """Vectors and single scores per cell, so that another description needs no new pictures."""

    def __init__(self, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, timeout=30)
        self.db.execute("CREATE TABLE IF NOT EXISTS seen (space TEXT, cell TEXT, share REAL, value BLOB, "
                        "PRIMARY KEY (space, cell)) WITHOUT ROWID")

    def read(self, space, keys):
        found = {}
        for k in range(0, len(keys), 500):
            part = keys[k:k+500]
            marks = ",".join("?"*len(part))
            found.update((c, (s, v)) for c, s, v in self.db.execute(
                f"SELECT cell, share, value FROM seen WHERE space=? AND cell IN ({marks})", (space, *part)))
        return found

    def write(self, space, rows):
        with self.db:
            self.db.executemany("INSERT OR REPLACE INTO seen VALUES (?,?,?,?)", [(space, *r) for r in rows])

    def close(self):
        self.db.close()


def sizes(a):
    """Cell side and step. A target no larger than their difference always fits whole into some cell."""
    if a.target_m is not None and not 5 <= a.target_m <= 50000:
        raise ValueError("--target-m 是要找的东西的大致长度，5–50000 米")
    target = a.target_m or 120.
    size = a.cell_m or 2*target
    step = a.step_m or (size-target if size > target else size/2)
    if not 10 <= size <= 100000:
        raise ValueError("--cell-m 须为 10–100000 米")
    return size, step


def asked(a):
    """The separate signals to compute, each with its sign."""
    wants = [("text", t, 1) for t in a.text or []]+[("text", t, -1) for t in a.exclude or []]
    wants += [("image", p, 1) for p in a.image or []]+[("look", v, 1) for v in a.look or []]
    wants += [("look", "color:"+c.lstrip("#"), 1) for c in a.color or []]
    if not any(sign > 0 for *_, sign in wants):
        raise ValueError("至少说一样要找什么：--text、--image、--look 或 --color。--not 只能作补充")
    for kind, value, _ in wants:
        if kind == "image" and not value.is_file():
            raise ValueError(f"找不到参考图 {value}")
        if kind == "look":
            simple.judge(value, a.diameter_m)
    return wants


def limits(a, plan, tile_limit):
    over = []
    if plan["cells"] > a.max_cells:
        over.append(f"{plan['cells']} 格超过 --max-cells {a.max_cells}")
    if plan.get("download_mb") is not None and plan["download_mb"] > a.max_mb:
        over.append(f"约需下载 {plan['download_mb']} MB，超过 --max-mb {a.max_mb:g}")
    if tile_limit and plan.get("tiles", 0) > tile_limit:
        over.append(f"{plan['tiles']} 张瓦片，这个来源一次最多 {tile_limit} 张，请缩小区域")
    return over


def folder_cells(a, source, lattice):
    """Own pictures: the area they cover when no region is given, or one cell per picture without a position."""
    if a.bbox or a.near or a.area or a.line or a.sites:
        if not source.items:
            raise ValueError("文件夹里的图片都没有坐标，不能配合区域。可加 images.csv，见说明页")
        return cells.region(a, lattice)
    if not source.items:
        return len(source.loose), [cells.Cell(f"file:{k}", 0., 0., 0., str(p.name), p.name)
                                   for k, p in enumerate(source.loose)]
    total = sum(lattice.count(box) for box in source.boxes())
    if total > cells.HARD_CAP:
        return total, []
    found = cells.capped(c for box in source.boxes() for c in lattice.box(box))
    return len(found), found


def prepare(a):
    size, step = sizes(a)
    lattice = cells.Lattice(step, size)
    if a.images:
        source = pictures.Folder(a)
        count, grid = folder_cells(a, source, lattice)
    else:
        count, grid = cells.region(a, lattice)
        if not count:
            raise ValueError("区域用 --bbox、--near、--area、--line 或 --sites 给出")
        source = pictures.open_source(a, grid[len(grid)//2]) if grid else None
    return size, step, lattice, source, count, grid


def spaces(a, wants, source, size, step):
    """Name of the stored results for each kind of signal."""
    base = f"{source.id}|{size:g}|{step:g}|"
    names = {}
    if any(kind != "look" for kind, *_ in wants):
        names["model"] = base+f"{a.model}/{model.MODELS[a.model]['files']['model.safetensors'][1][:16]}"
    for kind, value, _ in wants:
        if kind == "look":
            names[value] = base+simple.judge(value, a.diameter_m)[0]
    return names


def estimate(a, wants, source, size, step, count, grid, store):
    plan = {"cells": count, "cell_m": size, "step_m": round(step, 2), "area_km2": round(count*step*step/1.e6, 3)}
    if not grid:
        return plan, {}
    names = spaces(a, wants, source, size, step)
    known = {k: store.read(space, [c.key for c in grid]) for k, space in names.items()}
    todo = [c for c in grid if any(c.key not in rows for rows in known.values())]
    plan.update(cells_cached=count-len(todo), source=a.source or ("images" if a.images else "template"),
                credit=source.credit, terms=source.terms)
    if hasattr(source, "zoom"):
        plan["zoom"] = source.zoom
    if grid[0].size:
        plan["metres_per_pixel"] = round(source.metres(grid[len(grid)//2]), 3)
    if count <= max(a.max_cells, 20000):
        plan.update(source.plan(todo))
        # Measured: about half a second a picture with four at once, 0.075 s a cell for the network, up to 0.02 without.
        plan["seconds_estimate"] = round((plan["tiles"]-plan["tiles_cached"])*.5
                                         + len(todo)*(.075 if "model" in names else .02)+2)
    return plan, dict(names=names, known=known, todo=todo)


def compute(a, wants, source, work, store, net):
    """Fill the store for cells not seen before. Cells whose pictures failed stay out and are reported."""
    np, image = optional("numpy"), optional("PIL.Image")
    names, known, todo = work["names"], work["known"], work["todo"]
    failed = source.prepare(todo) if todo else {}
    todo = [c for c in todo if c.key not in failed]
    judges = {k: simple.judge(k, a.diameter_m)[1] for k in names if k != "model"}
    if todo and not todo[0].size and any(not k.startswith("color:") for k in judges):
        raise ValueError("--look 要知道图的尺度，没有坐标的图片只能用 --text、--image 或 --color")
    for at in range(0, len(todo), 16):
        fresh = {k: [] for k in names}
        batch = []
        for cell in todo[at:at+16]:
            loose = not cell.size
            side = 640 if loose else source.side(cell, .5 if judges else 0)
            picture, share = source.view(cell, side)
            if share < .5:
                for k in names:
                    fresh[k].append((cell.key, share, b""))
                continue
            if "model" in names and cell.key not in known["model"]:
                small = picture.resize((model.SIDE, model.SIDE), image.Resampling.BICUBIC)
                batch.append((cell.key, share, np.asarray(small)))
            for k, judge in judges.items():
                if cell.key not in known[k]:
                    value = judge(np.asarray(picture), 1. if loose else cell.size/side)
                    fresh[k].append((cell.key, share, np.float32(value).tobytes()))
        if batch:
            vectors = net().pictures(np.stack([p for *_, p in batch])).astype(np.float16)
            fresh["model"] += [(key, share, v.tobytes()) for (key, share, _), v in zip(batch, vectors)]
        for k, rows in fresh.items():
            store.write(names[k], rows)
            known[k].update((key, (share, value)) for key, share, value in rows)
    return failed


def level(np, x):
    """Distance from the middle of all cells in typical spreads, so different signals can be added."""
    mid = np.median(x)
    spread = 1.4826*np.median(np.abs(x-mid))
    if spread < 1.e-6:
        spread = max(float(x.std()), 1.e-6)
    return (x-mid)/spread


def score(a, wants, grid, known, net):
    """Rows best first. Several positive descriptions are averaged, or combined as --combine says."""
    np, image = optional("numpy"), optional("PIL.Image")
    good = [c for c in grid if all(c.key in rows and rows[c.key][1] for rows in known.values())]
    if not good:
        return []
    signals = []
    if "model" in known:
        vectors = np.stack([np.frombuffer(known["model"][c.key][1], dtype=np.float16) for c in good]).astype(np.float32)
    for kind, value, sign in wants:
        if kind == "look":
            # A cell with nothing of the kind scores zero, and most do. The spread of all cells is useless here,
            # and a fixed scale keeps the best of a region without the thing from looking like a find.
            x = np.array([np.frombuffer(known[value][c.key][1], dtype=np.float32)[0] for c in good])
            x = 5*x/simple.CLEAR[value.split(":")[0]]
        elif kind == "text":
            x = level(np, vectors @ net().phrase(value))
        else:
            with image.open(value) as f:
                reference = np.asarray(pictures.square(f.convert("RGB"), model.SIDE))
            x = level(np, (vectors @ net().pictures(model.turns(np, reference)).T).max(axis=1))
        signals.append((x, sign))
    plus = np.stack([x for x, s in signals if s > 0])
    total = {"mean": plus.mean(axis=0), "all": plus.min(axis=0), "any": plus.max(axis=0)}[a.combine]
    minus = [x for x, s in signals if s < 0]
    if minus:
        total = total-.5*np.maximum(np.stack(minus).max(axis=0), 0)
    order = np.argsort(-total, kind="stable")
    return [{"cell": good[k], "score": float(total[k]),
             "parts": [round(float(x[k]), 3) for x, _ in signals]} for k in order]


# Results.

def describe(row, rank, source):
    c = row["cell"]
    out = {"rank": rank, "score": round(row["score"], 3), "parts": row["parts"]}
    if c.size:
        s, w, n, e = c.bbox()
        out.update(geo.coords((round(c.lat, 6), round(c.lon, 6))), bbox=[round(v, 6) for v in (s, w, n, e)], cell_m=c.size)
    else:
        out.update(lat=None, lon=None, bbox=None, cell_m=None)
    return dict(out, merged=row["merged"], source_id=c.source_id or c.key, name=c.name)


def table(rows):
    text = io.StringIO()
    names = ("name", "lat", "lon", "source_id", "rank", "score", "south", "west", "north", "east", "cell_m", "merged")
    w = csv.DictWriter(text, names, lineterminator="\n", extrasaction="ignore")
    w.writeheader()
    for r in rows:
        w.writerow(dict(r, name=r["name"] or f"satrank {r['rank']}",
                        **dict(zip(("south", "west", "north", "east"), r["bbox"]))))
    return text.getvalue()


def points(rows):
    return [overpass.feature("Point", [r["lon"], r["lat"]], {
        "name": f"{r['rank']} {r['name']}".strip(), "source_id": r["source_id"], "rank": r["rank"], "score": r["score"],
        "cell_m": r["cell_m"]}) for r in rows]


def nice(metres):
    """The 1, 2 or 5 times a power of ten closest below."""
    base = 10**math.floor(math.log10(metres))
    return next(k*base for k in (5, 2, 1) if k*base <= metres)


def ascii_only(text):
    return "".join(ch for ch in text if 32 <= ord(ch) < 127).strip()


def sheet(a, rows, source, picked):
    """North-up thumbnails with number, scale bar and coordinates, and the credit line below."""
    image, draw = optional("PIL.Image"), optional("PIL.ImageDraw")
    side, gap, columns = a.thumb, 18, min(a.columns, len(rows))
    foot = 34
    page = image.new("RGB", (max(columns*side, 480), math.ceil(len(rows)/columns)*(side+gap)+foot), "white")
    pen = draw.Draw(page)
    for n, r in enumerate(rows):
        x, y = n % columns*side, n//columns*(side+gap)
        picture, _ = source.view(picked[n]["cell"], side-4)
        page.paste(picture, (x+2, y+2))
        label = f"#{r['rank']}"
        box = pen.textbbox((x+7, y+6), label)
        pen.rectangle((box[0]-3, box[1]-3, box[2]+3, box[3]+3), fill="black")
        pen.text((x+7, y+6), label, fill="#ffe14d")
        where = ascii_only(r["name"]) if r["lat"] is None else f"{r['lat']:.5f},{r['lon']:.5f}"
        pen.text((x+4, y+side+2), f"{where}  {r['score']:.2f}", fill="black")
        if r["cell_m"]:
            bar = nice(r["cell_m"]*.35)
            wide = bar/r["cell_m"]*(side-4)
            x1, y1 = x+side-10, y+side-9
            pen.rectangle((x1-wide-2, y1-2, x1+2, y1+4), fill="black")
            pen.rectangle((x1-wide, y1, x1, y1+2), fill="white")
            label = f"{bar:g} m"
            pen.text((x1-wide, y1-15), label, fill="white", stroke_width=2, stroke_fill="black")
    pen.text((4, page.height-foot+4), "North up. Rank only, not a probability. Missing here does not mean absent.", fill="black")
    pen.text((4, page.height-foot+18), "Imagery: "+(ascii_only(source.credit) or "supplied by user"), fill="black")
    return page


def rank(a):
    if a.out and (a.out.exists() or not a.out.parent.is_dir()):
        raise ValueError(f"--out 是还不存在的新文件夹，上一级须已存在：{a.out}")
    if not (1 <= a.top <= 500 and 1 <= a.columns <= 12 and 120 <= a.thumb <= 640 and 1 <= a.max_cells <= cells.HARD_CAP
            and 0 < a.max_mb <= 100000 and 0 < a.timeout <= 300 and (a.merge_m is None or a.merge_m >= 0)):
        raise ValueError("检查 --top（1–500）、--columns（1–12）、--thumb（120–640）、--max-cells、--max-mb、--timeout 和 --merge-m")
    wants = asked(a)
    optional("numpy"), optional("PIL.Image")
    began = time.time()
    size, step, _, source, count, grid = prepare(a)
    store = Store(a.cache/"satrank.sqlite")
    loaded = []

    def net():
        if not loaded:
            loaded.append(model.Model(a.model, a.cache/"models"))
        return loaded[0]
    try:
        plan, work = estimate(a, wants, source, size, step, count, grid, store)
        over = limits(a, plan, source.tile_limit if source else None)
        if a.dry_run:
            if "model" in work.get("names", {}):
                plan["model"] = a.model
                plan["model_ready"] = all((a.cache/"models"/a.model/f).is_file() for f in model.MODELS[a.model]["files"])
            return dict(plan, over_limit=over, note="没有下载影像。来源的目录可能已查询。时间是粗估，网速慢会更久。")
        if over:
            raise ValueError("；".join(over)+"。缩小区域、调大 --target-m，或在用户同意后放宽上限")
        warnings = []
        if grid[0].size and size/plan["metres_per_pixel"] < 60:
            warnings.append(f"每格只有约 {size/plan['metres_per_pixel']:.0f} 个像素，影像太粗，认不出这么小的东西")
        if any(kind != "look" for kind, *_ in wants):
            net()  # Complain about a missing model before downloading pictures.
        failed = compute(a, wants, source, work, store, net)
        if failed and len(failed) == count:
            raise ValueError(f"全部格子都没取到影像。{next(iter(failed.values()))}")
        rows = score(a, wants, grid, work["known"], net)
        loose = not grid[0].size
        radius = a.merge_m if a.merge_m is not None else 0 if loose or a.sites and not a.radius_m else 1.5*step
        kept = cells.merge(rows, radius)
        picked = kept[:a.top]
        result = {"query": [{"kind": k, "value": str(v), "sign": s} for k, v, s in wants], "combine": a.combine,
                  "model": a.model if "model" in work["names"] else None, "summary": plan,
                  "results": [describe(r, n, source) for n, r in enumerate(picked, 1)],
                  "ranked": len(kept), "no_image": count-len(rows)-len(failed), "failed": len(failed),
                  "downloaded": source.downloaded, "downloaded_mb": round(source.bytes/1.e6, 3), "seconds": 0.,
                  "warnings": warnings, "note": NOTE}
        if failed:
            warnings.append(f"{len(failed)} 格没取到影像，没有参加排序。再运行同一条命令会补取。{next(iter(failed.values()))}")
        if result["no_image"]:
            warnings.append(f"{result['no_image']} 格没有影像或是空白，没有参加排序")
        if not rows:
            raise ValueError("区域里没有可用的影像。可换来源，或先用 --dry-run 看有没有覆盖")
        if a.out:
            page = sheet(a, result["results"], source, picked)
        result["seconds"] = round(time.time()-began, 1)
        if not a.out:
            return result
        a.out.mkdir()
        located = [r for r in result["results"] if r["lat"] is not None]
        texts = {"results.json": json.dumps(result, ensure_ascii=False, indent=1, allow_nan=False)}
        if located:
            texts["results.csv"] = table(located)
            texts["results.geojson"] = json.dumps({"type": "FeatureCollection", "attribution": source.credit, "note": NOTE,
                                                   "features": points(located)}, ensure_ascii=False, allow_nan=False)
            texts["results.kml"] = overpass.as_kml(points(located), "卫星图排序候选", f"{source.credit} {NOTE}")
        for name, text in texts.items():
            save(a.out/name, lambda f, text=text: f.write(text.encode()))
        save(a.out/"sheet.jpg", lambda f: page.save(f, "JPEG", quality=88))
        brief = {k: result[k] for k in ("ranked", "no_image", "failed", "downloaded_mb", "seconds", "warnings", "note")}
        return dict(brief, out=str(a.out), files=[*texts, "sheet.jpg"],
                    top=[{k: r[k] for k in ("rank", "score", "lat", "lon", "name")} for r in result["results"][:10]])
    finally:
        store.close()


def fetch_model(a):
    return model.fetch(a.name, a.cache/"models", a.site, a.yes, a.timeout)


def sources(_):
    return {"sources": [{"name": k, "title": v["title"], "terms": v["terms"], "credit": v["credit"]}
                        for k, v in pictures.SOURCES.items()],
            "models": [{"name": k, "title": v["title"], "download_mb": model.megabytes(k), "license": v["license"],
                        "page": v["page"]} for k, v in model.MODELS.items()],
            "looks": simple.LOOKS}


def main():
    p = horizon.Parser(description=__doc__+" 坐标为 WGS84，纬度在前。只请求选区的影像，不上传图片。")
    sub = p.add_subparsers(dest="command", required=True)
    q = sub.add_parser("rank", help="给一片区域的格子排先后")
    g = q.add_argument_group("区域，选一种")
    where = g.add_mutually_exclusive_group()
    where.add_argument("--bbox", type=float, nargs=4, metavar=("S", "W", "N", "E"), help="南 西 北 东，西大于东表示跨 180°")
    where.add_argument("--near", type=float, nargs=2, metavar=("LAT", "LON"), help="一点，配 --radius-m")
    where.add_argument("--area", type=Path, help="GeoJSON 面，也接受 overpass.py 导出的闭合线")
    where.add_argument("--line", type=Path, help="GeoJSON 线，配 --width-m")
    where.add_argument("--sites", type=Path, help="带 lat,lon 表头的 CSV，每点一格。加 --radius-m 则看每点周围")
    g.add_argument("--radius-m", type=float, help="--near 或 --sites 的半径，米")
    g.add_argument("--width-m", type=float, help="--line 两侧各多少米")
    g = q.add_argument_group("格子")
    g.add_argument("--target-m", type=float, help="要找的东西大约多长，米，默认 120。格子取它的两倍，保证总有一格装得下整个目标")
    g.add_argument("--cell-m", type=float, help="直接指定格子边长")
    g.add_argument("--step-m", type=float, help="直接指定格心间距")
    g = q.add_argument_group("影像，选一种")
    image = g.add_mutually_exclusive_group()
    image.add_argument("--source", choices=tuple(pictures.SOURCES), help="内置来源，说明见 sources 子命令")
    image.add_argument("--template", help="获准批量使用的 256 像素 HTTPS XYZ 模板，含 {z} {x} {y}")
    image.add_argument("--images", type=Path, help="自己存下的图片文件夹，坐标取自 maptiles.py 的 .json、GeoTIFF 或 images.csv")
    g.add_argument("--layer-crs", choices=("wgs84", "gcj02"), default="wgs84", help="--template 图层的坐标系")
    g.add_argument("--credit", help="--template 或 --images 的署名")
    g.add_argument("--zoom", type=int, help="默认按格子大小自动选")
    g = q.add_argument_group("找什么，可以合用")
    g.add_argument("--text", action="append", help="描述，可重复。几句说同一样东西更稳")
    g.add_argument("--not", dest="exclude", action="append", metavar="TEXT", help="不要的东西，可重复")
    g.add_argument("--image", type=Path, action="append", help="俯视的参考图，可重复。平视照片不管用")
    g.add_argument("--look", choices=tuple(simple.LOOKS), action="append", help="不用模型，只看颜色和形状")
    g.add_argument("--color", action="append", metavar="HEX", help="不用模型，找某种颜色多的格子，如 '#b5483a'")
    g.add_argument("--diameter-m", type=float, nargs=2, default=(15, 60), metavar=("LO", "HI"), help="--look circle 的直径范围，默认 15 60")
    g.add_argument("--combine", choices=("mean", "all", "any"), default="mean", help="几个条件取平均、都要像、像一个就行，默认取平均")
    g.add_argument("--model", choices=tuple(model.MODELS), default="siglip2", help="文字和参考图用的模型，默认 siglip2")
    g = q.add_argument_group("用量与输出")
    g.add_argument("--dry-run", action="store_true", help="只报格子数、下载量和耗时，不取影像")
    g.add_argument("--max-cells", type=int, default=2000, help="格子上限，默认 2000")
    g.add_argument("--max-mb", type=float, default=30, help="影像下载上限，默认 30 MB")
    g.add_argument("--offline", action="store_true", help="只用缓存")
    g.add_argument("--timeout", type=float, default=30)
    g.add_argument("--top", type=int, default=30, help="输出前几格，默认 30")
    g.add_argument("--merge-m", type=float, help="这么近的格子合成一个，默认格心间距的 1.5 倍，0 为不合并")
    g.add_argument("--columns", type=int, default=6)
    g.add_argument("--thumb", type=int, default=240, help="拼图每格像素，默认 240")
    g.add_argument("-o", "--out", type=Path, help="新文件夹，存 JSON、CSV、GeoJSON、KML 和拼图。不给时只打印 JSON")
    q.set_defaults(run=rank)
    f = sub.add_parser("fetch-model", help="下载并校验模型权重。不加 --yes 只报大小、来源和许可")
    f.add_argument("name", choices=tuple(model.MODELS))
    f.add_argument("--yes", action="store_true", help="用户已同意大小和许可")
    f.add_argument("--site", choices=("modelscope", "huggingface"), default="modelscope", help="默认魔搭，国内可直连")
    f.add_argument("--timeout", type=float, default=60)
    f.set_defaults(run=fetch_model)
    s = sub.add_parser("sources", help="列出内置影像、模型和它们的许可，离线")
    s.set_defaults(run=sources)
    for c in (q, f):
        c.add_argument("--cache", type=Path, default=horizon.CACHE.parent, help="瓦片、特征和模型的存放目录")
    a = p.parse_args()
    try:
        print(json.dumps(a.run(a), ensure_ascii=False, indent=1, allow_nan=False))
    except (ValueError, OSError, KeyError, TypeError, ArithmeticError, sqlite3.Error) as exc:
        p.error(str(exc))


if __name__ == "__main__":
    main()
