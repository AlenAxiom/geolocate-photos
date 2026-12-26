#!/usr/bin/env python3
"""把候选、线索、依据和排除理由记在一个本机 JSON 文件里，按固定规则算分，随时可复算。"""
import argparse
import contextlib
import csv
import io
import json
import math
import os
import re
import sys
import time
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from urllib.parse import urldefrag, urlsplit

import geo
import layout
import overpass
import sites

KINDS = {"seen": (4, "看到"), "read": (3, "读到"), "computed": (3, "算出"), "inferred": (1, "推断")}
CAP = 3  # All guesses together stay below the weakest thing actually seen.
GAP = 4  # One weakest direct observation. Anything closer is a tie.
RULE = (f"每条线索的分值是力度 1–3 乘以类别系数（看到 4、读到 3、算出 3、推断 1），支持为正，反对为负。"
        f"同一来源对同一候选只算最强的一条支持和最强的一条反对，推断加起来最多 ±{CAP} 分，各来源相加就是总分。")
LINKS = ("support", "against", "unclear")
FULL = .95  # Share of an area that must be covered before all of it can be ruled out.
MOVED = "{} 换了地点，旧的排除和查看记录不再算数。线索仍挂在这个编号上，请逐条核对"
KEEP = ("rank", "score", "rmse_px", "heading_deg", "heading", "fov_deg")


# The file itself.

def empty():
    return {"version": 1, "candidates": {}, "clues": {}, "questions": {}, "log": []}


def load(path):
    try:
        book = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ValueError(f"还没有记录文件 {path}，先用 add 或 import 建立，或用 --book 指定") from None
    except ValueError as exc:
        raise ValueError(f"{path} 不是完整的 JSON，{exc}") from exc
    if not isinstance(book, dict) or book.get("version") != 1 or not all(
            isinstance(book.get(k), type(v)) for k, v in empty().items()):
        raise ValueError(f"{path} 不是本工具的记录文件")
    return book


@contextlib.contextmanager
def editing(path):
    """Read, change, publish. Parallel calls wait for each other instead of losing entries."""
    lock = Path(str(path)+".lock")
    for _ in range(200):
        try:
            os.close(os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
            break
        except FileExistsError:
            time.sleep(.05)
    else:
        raise ValueError(f"另一条命令占用着 {path}。确认没有命令在运行后，删掉 {lock} 再试")
    try:
        book = load(path) if path.exists() else empty()
        yield book
        tmp = Path(str(path)+".tmp")
        tmp.write_text(json.dumps(book, ensure_ascii=False, indent=1, allow_nan=False)+"\n", encoding="utf-8")
        os.replace(tmp, path)
    finally:
        lock.unlink()


def log(book, action, key, **details):
    event = dict({"time": datetime.now().astimezone().isoformat(timespec="seconds"), "action": action, "id": key},
                 **{k: v for k, v in details.items() if v is not None})
    book["log"].append(event)
    return event


def line(value, what):
    text = " ".join(str(value).split())
    if not text:
        raise ValueError(f"{what}不能为空")
    return text


def fresh(table, key, replace=False):
    if not re.fullmatch(r"\w[\w.-]*", key):
        raise ValueError(f"编号 {key} 请用文字、数字、下划线、点或短横线，不含空格")
    if key in table and not replace:
        raise ValueError(f"编号 {key} 已存在，换一个编号，或加 --replace 改写")


def need(table, key):
    if key not in table:
        raise ValueError(f"没有编号 {key}")
    return table[key]


def is_link(ref):
    return bool(re.match(r"https?://", ref, re.I))


def reference(value, folder):
    """Links stay as they are and are never opened. File paths are kept relative to the record."""
    value = line(value, "依据")
    if is_link(value):
        if not urlsplit(value).hostname:
            raise ValueError(f"链接不完整 {value}")
        return value
    if "://" in value:
        raise ValueError("依据用本地文件路径或 http(s) 链接")
    path = Path(value).expanduser().resolve()
    try:
        return Path(os.path.relpath(path, folder.resolve())).as_posix()
    except ValueError:  # Another drive on Windows.
        return str(path)


# Reading places from the other tools.

def rectangle(bbox):
    s, w, n, e = sites.bbox_ok(bbox)
    return {"type": "Polygon", "coordinates": [[[w, s], [e, s], [e, n], [w, n], [w, s]]]}


PARTS = {"MultiPoint": "Point", "LineString": "Point", "MultiLineString": "LineString",
         "Polygon": "LineString", "MultiPolygon": "Polygon"}


def geometry(kind, coords):
    if kind == "Point":
        lat, lon = sites.position(coords)
        return {"type": kind, "coordinates": [lon, lat]}
    if kind not in PARTS or not isinstance(coords, list) or not coords:
        raise ValueError(f"不支持的几何类型或坐标为空 {kind}")
    return {"type": kind, "coordinates": [geometry(PARTS[kind], part)["coordinates"] for part in coords]}


def records(data):
    """The list of places in a tool's output. Landmarks and starting points used for fitting are left out."""
    if isinstance(data, list):
        return data
    if not isinstance(data, dict):
        raise ValueError("JSON 顶层应为对象或列表")
    if "elements" in data:
        return overpass.convert(overpass.decode(json.dumps(data), math.inf)["elements"])
    if data.get("type") == "FeatureCollection":
        return data["features"]
    if data.get("type") == "Feature":
        return [data]
    if "camera" in data or "lat" in data:
        return [data.get("camera", data)]+data.get("alternatives", [])
    if "matching_runways" in data:
        return [dict(end, name=f"{r['airport']} {end['ident']}") for r in data["matches"] for end in r["ends"]]
    for key in ("ranking", "results", "places", "solutions", "candidates"):
        if isinstance(data.get(key), list):
            return data[key]
    raise ValueError("没找到地点列表。可读 GeoJSON、带 lat,lon 的 JSON，或本技能脚本的 JSON 输出")


def trust(meta, row, tags, first):
    """What a tool says about its own answer: (error in metres or None, why the place is still open or None)."""
    own, whole = (d.get("uncertainty") if isinstance(d.get("uncertainty"), dict) else {} for d in (row, meta))
    extent = row["range"] if isinstance(row.get("range"), dict) else {}
    error = next((v for v in (tags.get("error_m"), extent.get("radius_m"), tags.get("radius_m")) if v), None)
    if own.get("angular_radius90_deg"):  # stars.py
        error = math.radians(own["angular_radius90_deg"])*geo.R
    elif first and "camera" in meta and whole.get("position_major_m"):  # pose.py gives one standard deviation.
        error = 2*whole["position_major_m"]
    error = round(error, 1) if isinstance(error, (int, float)) and 0 < error < math.inf else None
    why = [tags["unsettled"]] if tags.get("unsettled") else []
    if tags.get("fixed") is False:  # interval.py
        why += meta.get("need") or ["这只是可能位置中的一个例子"]
    elif meta.get("resolved") is False and "solutions" in meta:
        why.append(f"有 {len(meta['solutions'])} 组解都说得通")
    if "solutions" in meta and meta.get("status") in ("ambiguous", "inconsistent"):
        why.append("存在多解" if meta["status"] == "ambiguous" else "观测互相矛盾，不宜采用")
    return error, "；".join(map(str, why)) or None


def places(path):
    """Yield (name, geometry or None, source id, attribution, numbers worth keeping, error, doubt), or None for a row without a place."""
    if path.suffix.lower() == ".csv":
        for p in sites.csv_sites(path):
            extra = {} if p.look_deg is None else {"heading_deg": p.look_deg}
            yield p.name or p.source_id, geometry("Point", [p.lon, p.lat]), p.source_id, "", extra, None, None
        return
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    meta = data if isinstance(data, dict) else {}
    credit = overpass.COPYRIGHT if "elements" in meta else meta.get("attribution") or meta.get("source") or ""
    if isinstance(meta.get("dem"), dict):
        credit = credit or meta["dem"].get("source", "")
    for i, row in enumerate(records(data), 1):
        if not isinstance(row, dict):
            raise ValueError(f"第 {i} 项不是对象")
        if row.get("type") == "Feature":
            tags, shape = row.get("properties") or {}, row.get("geometry")
            shape = shape and geometry(shape["type"], shape["coordinates"])
        else:
            tags = row
            spot = row["best"] if isinstance(row.get("best"), dict) else row
            if spot.get("lat") not in (None, "") and spot.get("lon") not in (None, ""):
                shape = geometry("Point", [spot["lon"], spot["lat"]])
                tags = dict(row, **spot)
            elif "lat" in spot or "lon" in spot or not row.get("name"):
                yield None
                continue
            else:
                shape = None  # reverse.py gives names only.
        key = next((tags[k] for k in ("source_id", "osm_id", "candidate_id", "id") if tags.get(k) not in (None, "")),
                   row.get("id", i))
        name = tags.get("name") or tags.get("place") or tags.get("ref") or f"{path.stem} 第 {i} 项"
        extra = {k: tags[k] for k in KEEP if isinstance(tags.get(k), (int, float)) and not isinstance(tags[k], bool)}
        yield str(name), shape, str(key), str(credit), extra, *trust(meta, row, tags, i == 1)


# Changing the record.

def add(book, key, name, shape=None, parent=None, level=None, error_m=None, ref=None, replace=False, **more):
    table = book["candidates"]
    fresh(table, key, replace)
    if parent is not None:
        need(table, parent)
        if key in lineage(book, parent):
            raise ValueError("上级不能是自己或自己的下级")
    if error_m is not None and not 0 < error_m < math.inf:
        raise ValueError("--error-m 须为正数")
    name, old = line(name, "名称"), table.get(key)
    moved = old and (old["geometry"] != shape or not shape and old["name"] != name)
    if moved:  # Another place under an old number. What was checked there says nothing about this one.
        retire(book, key, old)
    table[key] = {"name": name, "level": level or ("点" if shape and shape["type"] == "Point" else "区域"),
                  "parent": parent, "geometry": shape, "error_m": error_m, "ref": ref, **more}
    log(book, "add", key)
    return bool(moved)


def relink(book, key, **lists):
    """Move candidates between the three lists. Those not mentioned stay where they are."""
    clue = need(book["clues"], key)
    named = [c for field in LINKS for c in lists.get(field) or ()]
    if len(set(named)) != len(named):
        raise ValueError("同一候选只能归入支持、反对、看不出中的一类")
    for c in named:
        need(book["candidates"], c)
    for field in LINKS:
        clue[field] = [c for c in clue.get(field, []) if c not in named]+list(lists.get(field) or ())
    return clue


def note(book, key, text, kind, strength, ref, source=None, answers=None, replace=False, **lists):
    table = book["clues"]
    fresh(table, key, replace)
    if kind not in KINDS or strength not in (1, 2, 3):
        raise ValueError("类别为 "+"、".join(KINDS)+"，力度为 1、2 或 3")
    if answers is not None:
        need(book["questions"], answers)
    old = table.get(key)
    page = urldefrag(ref).url if is_link(ref) else ref
    clue = {"text": line(text, "线索"), "kind": kind, "strength": strength, "ref": ref,
            "source": line(source or page, "来源"), "support": [], "against": [], "unclear": [], "answers": answers}
    table[key] = clue
    try:
        relink(book, key, **lists)
    except ValueError:
        table.pop(key) if old is None else table.update({key: old})
        raise
    log(book, "clue", key, before=old)
    return clue


def lineage(book, key):
    path = []
    while key is not None:
        if key in path:
            raise ValueError(f"上下级绕成了圈 {key}")
        path.append(key)
        key = need(book["candidates"], key)["parent"]
    return path


def retire(book, key, old):
    if "geometry" in old and key in excluded(book):
        log(book, "restore", key, why="原地点已撤下，旧排除失效")
    log(book, "remove", key, before=old)


def current(book):
    """The log without what belongs to an earlier place that had the same number."""
    start = {e["id"]: i for i, e in enumerate(book["log"])
             if e["action"] == "remove" and "geometry" in (e.get("before") or {})}
    return [e for i, e in enumerate(book["log"]) if i > start.get(e["id"], -1)]


def excluded(book):
    """Exclusions in force. The log keeps withdrawn ones."""
    out = {}
    for event in current(book):
        if event["action"] == "exclude":
            out[event["id"]] = event
        elif event["action"] == "restore":
            out.pop(event["id"], None)
    return out


def disjoint_boxes(boxes):
    """Split at every latitude boundary, merging overlapping intervals within a band."""
    levels = sorted({v for s, w, n, e in boxes for v in (s, n)})
    for low, high in zip(levels, levels[1:]):
        spans = sorted((w, e) for s, w, n, e in boxes if s <= low and n >= high)
        if not spans:
            continue
        left, right = spans[0]
        for west, east in spans[1:]:
            if west > right:
                yield low, left, high, right
                left = west
            right = max(right, east)
        yield low, left, high, right


def ring_area(ring, box):
    """Clip to a rectangle, then integrate sin(latitude) d(longitude) on the sphere."""
    if box:
        south, west, north, east = box
        # Swap axes after each pass, so each of the four boundaries clips x.
        for edge, sign in ((west, 1), (south, 1), (east, -1), (north, -1)):
            clipped = []
            for (x, y), (u, v) in zip(ring[-1:]+ring, ring):
                inside = (u-edge)*sign >= 0
                if inside != ((x-edge)*sign >= 0):
                    clipped.append((y+(v-y)*(edge-x)/(u-x), edge))
                if inside:
                    clipped.append((v, u))
            ring = clipped
    strips = []
    for (x, y), (u, v) in zip(ring, ring[1:]+ring[:1]):
        half = math.radians(v-y)/2
        mean = math.sin(math.radians((v+y)/2))*(math.sin(half)/half if half else 1)
        strips.append((u-x)*mean)
    return abs(math.fsum(strips))


def coverage(shape, boxes):
    """Area fraction on a sphere. Integrate every island and subtract holes, regardless of winding."""
    if not shape or shape["type"] not in ("Polygon", "MultiPolygon"):
        return None
    parts = shape["coordinates"] if shape["type"] == "MultiPolygon" else [shape["coordinates"]]

    def area(box=None):
        return math.fsum((-1 if i else 1)*ring_area(r, box)
                         for part in parts for i, r in enumerate(part))

    total = area()
    if total <= 0:
        return None
    share = math.fsum(area(b) for b in disjoint_boxes(boxes))/total
    return round(max(0., min(1., share)), 10)


def looked(book, key):
    return [b for e in current(book) if e["id"] == key and e["action"] in ("look", "exclude") for b in e.get("checked", [])]


def below(book, key):
    return [k for k in book["candidates"] if k != key and key in lineage(book, k)]


def exclude(book, key, why, ref, kind, checked=(), whole=False):
    c = need(book["candidates"], key)
    if key in excluded(book):
        raise ValueError(f"{key} 已经排除。要重查先用 restore")
    if kind not in KINDS:
        raise ValueError("类别为 "+"、".join(KINDS))
    checked = [list(sites.bbox_ok(b)) for b in checked]
    kids = [k for k in below(book, key) if k not in excluded(book)]
    notes = []
    if (c["geometry"] or {}).get("type") != "Point" or kids:
        share = coverage(c["geometry"], looked(book, key)+checked)
        if not whole:
            if share is None or share < FULL:
                known = f"按登记的范围只查了约 {share:.0%}" if share is not None else "没有登记查过多大范围"
                raise ValueError(f"{c['name']} 是一片区域，{known}，不能排除整个区域。可以用 look --checked 记下查过的部分，"
                                 "或只排除其中的下级候选。依据本身对整片区域都成立时（如全省都没有海岸），加 --whole")
        elif share is not None and 0 < share < FULL:
            notes.append(f"登记的检查范围只占约 {share:.0%}，排除理由须对整片区域都成立")
        if kids:
            notes.append(f"{len(kids)} 个下级候选一并排除："+"、".join(kids[:10])+("等" if len(kids) > 10 else ""))
    if kind == "inferred":
        notes.append("理由只是推断，check 会一直提醒，查到实据后可恢复再重新排除")
    log(book, "exclude", key, why=line(why, "理由"), ref=ref, kind=kind, checked=checked or None, whole=whole or None)
    return notes


# Scoring. Everything below only reads the record.

def tally(rows):
    """Give every clue its points, so that the points add up to the score."""
    best, left = {}, {1: CAP, -1: CAP}
    out = []
    for r in sorted(rows, key=lambda r: (-r["weight"], r["kind"] == "inferred", r["id"])):
        sign = 1 if r["side"] == "support" else -1
        first = best.setdefault((r["source"], sign), r["id"])
        points, why = r["weight"], None
        if first != r["id"]:
            points, why = 0, f"与 {first} 同一来源，不重复计分"
        elif r["kind"] == "inferred":
            points = min(points, left[sign])
            left[sign] -= points
            if points < r["weight"]:
                why = f"推断合计以 {CAP} 分为限"
        out.append(dict(r, points=sign*points, note=why))
    return out


def scored(book):
    """Evidence about an area holds for everything inside it. Nothing is inferred the other way round."""
    index = defaultdict(list)
    for key, c in book["clues"].items():
        for side in LINKS:
            for target in c[side]:
                index[target].append((key, side))
    gone = excluded(book)
    out = []
    for key, c in book["candidates"].items():
        path = lineage(book, key)
        rows, met = [], set()
        for target in path:  # The closest level has the last word on a clue.
            for clue, side in index[target]:
                if clue not in met:
                    met.add(clue)
                    rows.append(dict(brief(book, clue), side=side, on=target))
        evidence = tally(r for r in rows if r["side"] != "unclear")
        shape = c["geometry"] or {}
        lon, lat = shape["coordinates"] if shape.get("type") == "Point" else (None, None)
        out.append({"id": key, "name": c["name"], "level": c["level"], "path": path[::-1], "lat": lat, "lon": lon,
                    "error_m": c.get("error_m"), "unsettled": c.get("unsettled"), "score": sum(r["points"] for r in evidence),
                    "without_inferred": sum(r["points"] for r in evidence if r["kind"] != "inferred"),
                    "evidence": evidence, "unclear": [r["id"] for r in rows if r["side"] == "unclear"],
                    "excluded": next((gone[p] for p in path if p in gone), None)})
    return out


def missing(book, row, clues):
    """Clues that were held against a rival but never against this one, and the score if they all fitted."""
    known = {r["id"] for r in row["evidence"]}.union(row["unclear"])
    gaps = [k for k in clues if k not in known]
    extra = [dict(brief(book, k), side="support") for k in gaps]
    return gaps, sum(r["points"] for r in tally(row["evidence"]+extra))


def brief(book, key):
    c = book["clues"][key]
    return {"id": key, "text": c["text"], "kind": c["kind"], "strength": c["strength"],
            "weight": c["strength"]*KINDS[c["kind"]][0], "source": c["source"], "ref": c["ref"]}


def rank(book, parent=None, top=5):
    if parent is not None:
        need(book["candidates"], parent)
    if not 1 <= top <= 200:
        raise ValueError("--top 应为 1–200")
    rows = scored(book)
    if parent is not None:
        rows = [r for r in rows if book["candidates"][r["id"]]["parent"] == parent]
        areas = []
    else:
        # An area gives way to the places listed inside it, as long as one of them is still open.
        busy = {p for r in rows if not r["excluded"] for p in r["path"][:-1]}
        areas = [r["id"] for r in rows if r["id"] in busy and not r["excluded"]]
        rows = [r for r in rows if r["id"] not in busy or r["excluded"]]
    live = sorted((r for r in rows if not r["excluded"]), key=lambda r: (-r["score"], r["id"]))
    first, tied, notes, following = None, [], [], []
    if live:
        lead = live[0]
        tied = [r["id"] for r in live if lead["score"]-r["score"] < GAP
                or r["without_inferred"] >= lead["without_inferred"]]
        front = live[:max(top, 2)]
        used = [k for k, c in book["clues"].items() if any(
            e["id"] == k for r in front for e in r["evidence"])]
        for r in live:
            r["unchecked"], r["could_reach"] = missing(book, r, used)
        if lead["without_inferred"] <= 0:
            notes.append("还没有实测依据支持排在最前的候选，暂不定首选")
        elif len(tied) > 1:
            notes.append(f"{len(tied)} 个候选分不开：分差不到 {GAP} 分，或去掉推断后领先就没了")
        else:
            first = lead["id"]
        late = [r for r in front[1:] if r["could_reach"] > lead["score"]-GAP and r["id"] not in tied]
        if first and len({e["source"] for e in lead["evidence"] if e["points"] > 0 and e["kind"] != "inferred"}) < 2:
            notes.append("首选目前只靠一个来源")
        if first and lead["unsettled"]:
            notes.append("首选的坐标本身还没定下来，只是一个例子")
        if first and late:
            notes.append("、".join(r["name"] for r in late)+"还有线索没对照过，分差可能只是没查")
        following = todo(book, front, tied)
    else:
        notes.append("没有可比较的候选")
    order = {r["id"]: i for i, r in enumerate(live, 1)}
    return {"rule": RULE, "preferred": first, "tied": tied if len(tied) > 1 else [], "notes": notes,
            "ranking": [dict({"rank": order[r["id"]]}, **{k: v for k, v in r.items() if k != "excluded"}) for r in live[:top]],
            "not_shown": max(0, len(live)-top), "areas": areas, "next": following,
            "excluded": [{"id": r["id"], "name": r["name"], "by": r["excluded"]["id"], "why": r["excluded"]["why"],
                          "kind": r["excluded"]["kind"], "ref": r["excluded"]["ref"]} for r in rows if r["excluded"]]}


def todo(book, front, tied):
    """Open checks, those that would split the most pairs of leaders first. A suggestion, nothing more."""
    ids = {r["id"]: i for i, r in enumerate(front)}
    close = set(tied)
    out = []

    def value(groups):
        pairs = [(a, b) for i, x in enumerate(groups) for y in groups[:i] for a in x for b in y]
        return sum(3 if a in close and b in close else 1 for a, b in pairs)
    answered = {c["answers"] for c in book["clues"].values()}
    for key, q in book["questions"].items():
        if key in answered:
            continue
        groups, silent = defaultdict(list), []
        for r in front:
            guess = next((q["expect"][p] for p in reversed(r["path"]) if p in q["expect"]), None)
            if guess is None:
                silent.append(r["id"])
            else:
                groups[guess].append(r["id"])
        out.append({"type": "question", "id": key, "text": q["text"], "splits": value(list(groups.values())),
                    "expect": dict(groups), "unknown": silent})
    for key in book["clues"]:
        lacking = [r["id"] for r in front if key in r["unchecked"]]
        if lacking:
            have = [i for i in ids if i not in lacking]
            c = brief(book, key)
            out.append({"type": "clue", "id": key, "text": c["text"], "splits": value([have, lacking]),
                        "weight": c["weight"], "not_compared": lacking})
    return sorted(out, key=lambda v: (-v["splits"], -v.get("weight", 0), v["id"]))


def check(book, folder):
    """Loose ends in the record."""
    table, gone = book["candidates"], excluded(book)
    kids = {c["parent"] for c in table.values()}
    seen = {e["id"] for e in current(book) if e["action"] in ("look", "exclude")}
    for c in book["clues"].values():
        if c["kind"] != "inferred":
            seen.update(k for side in LINKS for k in c[side])
    rows = scored(book)
    unseen = [r["id"] for r in rows if r["id"] not in seen and r["id"] not in kids and not r["excluded"]]
    guessed = []
    for r in rows:
        minus = [e for e in r["evidence"] if e["points"] < 0]
        if r["id"] in gone and gone[r["id"]]["kind"] == "inferred":
            guessed.append({"id": r["id"], "how": "已排除", "why": gone[r["id"]]["why"]})
        elif not r["excluded"] and minus and all(e["kind"] == "inferred" for e in minus):
            guessed.append({"id": r["id"], "how": "扣分", "why": "，".join(e["text"] for e in minus)})
    refs = [("候选", k, c.get("ref")) for k, c in table.items()]+[("线索", k, c["ref"]) for k, c in book["clues"].items()]
    refs += [({"look": "查看", "exclude": "排除"}[e["action"]], e["id"], e.get("ref"))
             for e in book["log"] if e["action"] in ("look", "exclude")]
    lost = [{"type": t, "id": k, "ref": r} for t, k, r in refs if r and not is_link(r) and not (folder/r).exists()]
    areas = []
    for key, c in table.items():
        boxes = looked(book, key)
        share = coverage(c["geometry"], boxes) if boxes else None
        inner = [k for k in below(book, key) if k in unseen]
        if key not in gone and (share is not None or inner and key in kids):
            areas.append({"id": key, "checked": None if share is None else round(share, 2), "unseen_inside": len(inner)})
    spots = sorted((r["lat"], r["lon"], r["id"]) for r in rows if r["lat"] is not None and not r["excluded"])
    twins = []
    for i, a in enumerate(spots):
        for b in spots[i+1:]:
            if b[0]-a[0] > .0005:
                break
            d = geo.distance(a[:2], b[:2])
            if d < 50:
                twins.append({"ids": [a[2], b[2]], "distance_m": round(d, 1)})
    return {"unseen": unseen, "unused_clues": [k for k, c in book["clues"].items() if not any(c[s] for s in LINKS)],
            "only_inferred": guessed, "missing_files": lost, "areas": areas, "near_duplicates": twins,
            "links_not_opened": sum(bool(r and is_link(r)) for _, _, r in refs)}


# Output.

def where(r):
    if r["lat"] is None:
        return "没有坐标"
    size = f"误差约 {r['error_m']:g} 米" if r["error_m"] else "未给误差"
    return f"{r['lat']:.6f}, {r['lon']:.6f}（纬度在前，WGS84，{'位置未定，' if r['unsettled'] else ''}{size}）"


def full_name(book, r):
    return " · ".join(book["candidates"][p]["name"] for p in r["path"])


def answer(book, result):
    """Text that can go straight into the reply."""
    def reasons(r, sign):
        return "；".join(f"{e['text']}（{KINDS[e['kind']][1]}，{e['points']:+d}，{e['ref']}）"
                        for e in r["evidence"] if e["points"]*sign > 0)
    rows, out = result["ranking"], []
    first = result["preferred"]
    for r in rows[:1 if first else 0]+[r for r in rows if r["id"] != first][:4]:
        title = "首选" if r["id"] == first else "并列" if r["id"] in result["tied"] else "备选"
        out.append(f"**{title}：{full_name(book, r)}**　{where(r)}，{r['score']} 分")
        if r["unsettled"]:
            out.append(f"- 位置未定：{r['unsettled']}")
        if reasons(r, 1):
            out.append(f"- 支持：{reasons(r, 1)}")
        if reasons(r, -1):
            out.append(f"- 反对：{reasons(r, -1)}")
        if not r["evidence"]:
            out.append("- 还没有依据")
        out.append("")
    if not first:
        out[:0] = ["**暂不定首选。** "+"。".join(result["notes"])+"。", ""]
    elif result["notes"]:
        out += ["。".join(result["notes"])+"。", ""]
    rest = len(rows)+result["not_shown"]-min(5, len(rows))
    if rest > 0:
        out += [f"另有 {rest} 个候选未列出。", ""]
    if result["excluded"]:
        out.append("**已排除**")
        out += [f"- {v['name']}：{v['why']}（{KINDS[v['kind']][1]}，{v['ref']}）" for v in result["excluded"] if v["by"] == v["id"]]
        out.append("")
    out.append("**还缺什么**")
    for v in result["next"][:5]:
        lacks = "、".join(book["candidates"][k]["name"] for k in v.get("not_compared", ()))
        out.append(f"- {v['text']}{f'，{lacks}还没对照' if lacks else ''}")
    if not result["next"]:
        out.append("- 没有登记待查项，不代表证据已经齐全")
    out += ["", "分数只比较已记录的证据，不是概率。"]
    return "\n".join(out)


def export(book, fmt, parent=None):
    result = rank(book, parent, 200)
    if fmt == "md":
        return answer(book, result)
    rows = {r["id"]: r for r in scored(book)}
    order = [r["id"] for r in result["ranking"]]
    order += [k for k in rows if k not in order and (parent is None or book["candidates"][k]["parent"] == parent)]
    ranks = {r["id"]: r["rank"] for r in result["ranking"]}
    flat = []
    for key in order:
        r, gone = rows[key], rows[key]["excluded"]
        flat.append({"rank": ranks.get(key, ""), "source_id": key, "name": r["name"], "level": r["level"],
                     "inside": full_name(book, dict(r, path=r["path"][:-1])),
                     "status": "已排除" if gone else "首选" if key == result["preferred"] else
                     "并列" if key in result["tied"] else "备选" if key in ranks else "上级区域" if key in result["areas"] else "未列入",
                     "lat": r["lat"], "lon": r["lon"], "error_m": r["error_m"], "unsettled": r["unsettled"], "score": r["score"],
                     "without_inferred": r["without_inferred"],
                     "evidence": "；".join(f"{e['points']:+d} {e['text']}（{e['ref']}）" for e in r["evidence"]),
                     "excluded_why": gone["why"] if gone else ""})
    if fmt == "csv":
        out = io.StringIO()
        w = csv.DictWriter(out, list(flat[0]) if flat else ["rank"], lineterminator="\n")
        w.writeheader()
        w.writerows({k: "" if v is None else v for k, v in r.items()} for r in flat)
        return out.getvalue().rstrip("\n")
    features, bare = [], 0
    for r in flat:
        shape = book["candidates"][r["source_id"]]["geometry"]
        attrs = {k: v for k, v in r.items() if k not in ("lat", "lon") and v not in ("", None)}
        attrs["attribution"] = book["candidates"][r["source_id"]].get("attribution") or ""
        if fmt == "geojson":
            features.append({"type": "Feature", "geometry": shape, "properties": attrs})
            continue
        if not shape:
            bare += 1
            continue
        attrs["name"] = f"{r['status']} {r['name']}（{r['score']} 分）"
        kind, xy = shape["type"], shape["coordinates"]
        if kind == "MultiPoint":
            features += [overpass.feature("Point", p, attrs) for p in xy]
        elif kind in ("Polygon", "MultiPolygon"):
            rings = xy if kind == "Polygon" else [ring for part in xy for ring in part]
            features.append(overpass.feature("MultiLineString", rings, attrs))
        else:
            features.append(overpass.feature(kind, xy, attrs))
    if bare:
        print(f"{bare} 个候选没有坐标，不在 KML 里。", file=sys.stderr)
    if fmt == "kml":
        return overpass.as_kml(features, "候选名单", RULE)
    return json.dumps({"type": "FeatureCollection", "features": features}, ensure_ascii=False, allow_nan=False)


# Command line.

def run(a):
    path = a.book
    folder = path.resolve().parent
    if a.cmd in ("rank", "check", "export"):
        book = load(path)
        if a.cmd == "rank":
            return rank(book, a.parent, a.top)
        if a.cmd == "check":
            return check(book, folder)
        text = export(book, a.format, a.parent)
        if a.out:
            layout.save(a.out, lambda f: f.write((text+"\n").encode()))
            return {"out": str(a.out), "candidates": len(book["candidates"])}
        return text
    if not folder.is_dir():
        raise ValueError(f"目录不存在 {folder}")
    ref = reference(a.ref, folder) if getattr(a, "ref", None) else None
    warn = []
    if ref and not is_link(ref) and not (folder/ref).exists():
        warn.append(f"依据文件现在不存在 {ref}，已照记")
    if a.cmd == "import" and a.dry_run:
        rows = list(places(a.file))
        return {"file": str(a.file), "found": sum(r is not None for r in rows), "skipped": rows.count(None),
                "first": [{"name": r[0], "geometry": r[1] and r[1]["type"]} for r in rows if r][:5]}
    with editing(path) as book:
        done = change(book, a, folder, ref)
    return {"book": str(path), **done, "warnings": warn+done.get("warnings", [])}


def change(book, a, folder, ref):
    if a.cmd == "add":
        shape = None
        if a.at:
            lat, lon = geo.point(*a.at)
            shape = {"type": "Point", "coordinates": [lon, lat]}
        elif a.bbox:
            shape = rectangle(a.bbox)
        moved = add(book, a.id, a.name or a.id, shape, a.parent, a.level, a.error_m, ref, a.replace)
        return {"id": a.id, "warnings": [MOVED.format(a.id)] if moved else []}
    if a.cmd == "import":
        prefix = a.prefix or re.sub(r"[^\w-]+", "-", a.file.stem).strip("-") or "p"
        ids, skipped, moved = [], 0, []
        for i, row in enumerate(places(a.file), 1):
            if a.top and len(ids) >= a.top:
                break
            if row is None:
                skipped += 1
                continue
            name, shape, source_id, credit, extra, error, open_ = row
            ids.append(f"{prefix}-{i}")
            if add(book, ids[-1], name, shape, a.parent, a.level, error, reference(a.file, folder), a.replace,
                   source_id=source_id, attribution=credit, from_tool=extra, **({"unsettled": open_} if open_ else {})):
                moved.append(ids[-1])
        if not ids:
            raise ValueError("文件里没有可用的地点")
        return {"added": len(ids), "ids": ids if len(ids) <= 20 else [*ids[:3], "…", ids[-1]],
                "warnings": ([f"跳过 {skipped} 项，坐标为空"] if skipped else [])+(
                    [MOVED.format("、".join(moved[:10])+("等" if len(moved) > 10 else ""))] if moved else [])}
    if a.cmd in ("clue", "link"):
        lists = {k: getattr(a, k) for k in LINKS}
        if a.cmd == "link":
            before = {k: list(need(book["clues"], a.id)[k]) for k in LINKS}
            clue = relink(book, a.id, **lists)
            log(book, "link", a.id, before=before)
        else:
            clue = note(book, a.id, a.text, a.kind, a.strength, ref, a.source, a.answers, a.replace, **lists)
        kin = [k for k, c in book["clues"].items() if k != a.id and c["source"] == clue["source"]]
        return {"id": a.id, "weight": clue["strength"]*KINDS[clue["kind"]][0],
                "warnings": [f"与 {'、'.join(kin)} 同一来源，对同一候选只算最强的一条"] if kin else []}
    if a.cmd == "ask":
        fresh(book["questions"], a.id, a.replace)
        expect = {}
        for pair in a.expect:
            key, sep, value = pair.partition("=")
            if not sep or not value.strip():
                raise ValueError("--expect 写成 候选编号=预期看到什么")
            need(book["candidates"], key)
            expect[key] = value.strip()
        book["questions"][a.id] = {"text": line(a.text, "问题"), "expect": expect}
        log(book, "ask", a.id)
        return {"id": a.id}
    if a.cmd == "look":
        shape = need(book["candidates"], a.id)["geometry"]
        boxes = [list(sites.bbox_ok(b)) for b in a.checked]
        log(book, "look", a.id, note=line(a.note, "说明"), ref=ref, checked=boxes or None)
        share = coverage(shape, looked(book, a.id))
        return {"id": a.id, "checked": None if share is None else round(share, 2)}
    if a.cmd == "exclude":
        return {"id": a.id, "warnings": exclude(book, a.id, a.why, ref, a.kind, a.checked, a.whole)}
    if a.cmd == "restore":
        need(book["candidates"], a.id)
        gone = excluded(book)
        if a.id not in gone:
            up = next((p for p in lineage(book, a.id) if p in gone), None)
            raise ValueError(f"{a.id} 随上级 {up} 一起排除，请恢复 {up}" if up else f"{a.id} 没有被排除")
        log(book, "restore", a.id, why=a.why)
        return {"id": a.id}
    for key in a.ids:  # remove
        table = next((book[t] for t in ("candidates", "clues", "questions") if key in book[t]), None)
        if table is None:
            raise ValueError(f"没有编号 {key}")
        users = [k for k, c in book["candidates"].items() if c["parent"] == key]
        users += [k for k, c in book["clues"].items() if c["answers"] == key or any(key in c[s] for s in LINKS)]
        users += [k for k, q in book["questions"].items() if key in q["expect"]]
        if users:
            raise ValueError(f"{key} 还被 {'、'.join(users[:5])} 用到，先改那些记录。只是不再考虑的候选用 exclude")
        retire(book, key, table.pop(key))
    return {"removed": a.ids}


def main():
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("-b", "--book", type=Path, default=Path("shortlist.json"), help="记录文件，默认当前目录的 shortlist.json，首次写入时新建")
    p = argparse.ArgumentParser(description=__doc__+" 不联网，不打开链接。坐标为 WGS84，纬度在前。",
                                epilog=RULE)
    sub = p.add_subparsers(dest="cmd", required=True)

    def command(name, text):
        return sub.add_parser(name, help=text, description=text+"。", parents=[common])
    kinds = "seen 画面或影像里直接看到，read 从文字或网页读到，computed 算出来，inferred 推断"
    box = dict(type=float, nargs=4, metavar=("S", "W", "N", "E"))
    q = command("add", "手工加一个候选，点、区域或只有名字都行")
    q.add_argument("id", help="自己起的短编号，如 A、甲镇")
    q.add_argument("--name", help="默认同编号")
    spot = q.add_mutually_exclusive_group()
    spot.add_argument("--at", type=float, nargs=2, metavar=("LAT", "LON"))
    spot.add_argument("--bbox", **box, help="区域的南西北东")
    q.add_argument("--parent", help="上级候选的编号，如所在的市")
    q.add_argument("--level", help="省、市、区、路、点等，自由填写")
    q.add_argument("--error-m", type=float, help="位置误差，米")
    q.add_argument("--ref", help="出处，本地文件或链接")
    q.add_argument("--replace", action="store_true", help="改写同编号的旧记录")
    q = command("import", "读入 CSV、GeoJSON、Overpass JSON 或本技能其他脚本的 JSON 输出")
    q.add_argument("file", type=Path)
    q.add_argument("--prefix", help="编号前缀，默认用文件名，得到 前缀-1、前缀-2")
    q.add_argument("--parent", help="统一挂到哪个上级下面")
    q.add_argument("--level", help="统一的层级名")
    q.add_argument("--top", type=int, help="只取前几个")
    q.add_argument("--replace", action="store_true", help="改写同编号的旧记录")
    q.add_argument("--dry-run", action="store_true", help="只看能读出几个，不写入")
    for name, text in (("clue", "记一条线索，以及它支持或反对哪些候选"), ("link", "补记一条已有线索与候选的关系")):
        q = command(name, text)
        q.add_argument("id")
        if name == "clue":
            q.add_argument("--text", required=True, help="一句话写清看到或读到什么")
            q.add_argument("--kind", choices=KINDS, required=True, help=kinds)
            q.add_argument("--strength", type=int, choices=(1, 2, 3), default=2, help="1 很多地方都有，2 少见，3 几乎只此一处")
            q.add_argument("--ref", required=True, help="依据，本地文件或链接，宜写用来比对的地图、街景或网页")
            q.add_argument("--source", help="来源名。转载、裁图、同一消息的多家报道写同一个名字，默认按 --ref 区分")
            q.add_argument("--answers", help="回答了哪个待查问题")
            q.add_argument("--replace", action="store_true", help="改写同编号的旧记录")
        q.add_argument("--support", nargs="+", default=[], metavar="ID")
        q.add_argument("--against", nargs="+", default=[], metavar="ID")
        q.add_argument("--unclear", nargs="+", default=[], metavar="ID", help="对照过，但看不出")
    q = command("ask", "登记一个待查问题")
    q.add_argument("id")
    q.add_argument("--text", required=True)
    q.add_argument("--expect", nargs="+", default=[], metavar="ID=预期", help="各候选下应看到什么，用来判断问题能不能区分它们")
    q.add_argument("--replace", action="store_true", help="改写同编号的旧记录")
    q = command("look", "记下看过某个候选，或查过某片区域的一部分")
    q.add_argument("id")
    q.add_argument("--note", required=True, help="看了什么，看到什么")
    q.add_argument("--ref", help="截图或链接")
    q.add_argument("--checked", action="append", default=[], **box, help="区域里实际查过的范围，可重复")
    q = command("exclude", "排除一个候选，要写理由和依据")
    q.add_argument("id")
    q.add_argument("--why", required=True)
    q.add_argument("--ref", required=True)
    q.add_argument("--kind", choices=KINDS, required=True, help="理由的性质。"+kinds)
    q.add_argument("--checked", action="append", default=[], **box, help="区域里实际查过的范围，可重复")
    q.add_argument("--whole", action="store_true", help="理由对整片区域都成立，不靠逐处查看")
    q = command("restore", "恢复一个已排除的候选，旧理由仍留在记录里")
    q.add_argument("id")
    q.add_argument("--why")
    q = command("remove", "删掉记错的候选、线索或问题")
    q.add_argument("ids", nargs="+")
    q = command("rank", "排名，列出每一分的来历、分不开的候选和还没查的项目")
    q.add_argument("--parent", help="只比较这个上级下面的一层")
    q.add_argument("--top", type=int, default=5, help="默认 5")
    command("check", "找没看过的候选、没用上的线索、只靠推断压下去的候选和失效的依据")
    q = command("export", "导出表格、GeoJSON、KML 或可直接放进答案的文字")
    q.add_argument("--format", choices=("csv", "geojson", "kml", "md"), default="md")
    q.add_argument("--parent", help="只导出这个上级下面的一层")
    q.add_argument("-o", "--out", type=Path, help="另存为新文件，默认输出到屏幕")
    a = p.parse_args()
    try:
        out = run(a)
        print(out if isinstance(out, str) else json.dumps(out, ensure_ascii=False, indent=1, allow_nan=False))
    except (ValueError, OSError, KeyError, TypeError, AttributeError) as exc:
        p.error(f"缺少字段 {exc}" if isinstance(exc, KeyError) else str(exc))


if __name__ == "__main__":
    main()
