#!/usr/bin/env python3
"""查车牌归属、固定电话区号、国际区号、行驶方向、国际车辆识别代号和国家域名。离线，只用标准库。"""
import argparse
import csv
import json
import re
import sys
import unicodedata
from functools import lru_cache
from pathlib import Path

DATA = Path(__file__).resolve().parent/"lookup_data"
TABLES = {"plate": ("plates.csv", "车牌"), "area": ("areacodes.csv", "电话区号")}
CAUTION = "车会跨省，号码会异地使用，结果只说明登记地或号码归属，不能单独用来排除地点。"
# 常见民用车牌的样子，括号里是地区码。l 字母，d 数字，k 汉字或假名，空格处可有可无
SHAPES = {
    "CN": "(kl) [ld]{5,6}", "JP": "(k{1,4}) d[ld]{1,2} [kl] d{1,4}", "TR": "(d{2}) l{1,3} d{2,5}",
    "FR": "l{2} d{3} l{2} (d{2,3}|dl)", "RU": "l d{3} l{2} (d{2,3})", "KZ": "d{3} l{2,3} (d{2})",
    "VN": "(d{2}) l[ld]? d{4,5}", "ID": "(l{1,2}) d{1,4} l{0,3}", "DE": "(l{1,3}) l{1,2} d{1,4} l?",
}
# 含长途前缀 0 的最多位数，用来排除不可能的国家
LONGEST = {"CN": 12, "JP": 10, "KR": 11, "TW": 10, "TH": 9, "VN": 11, "TR": 11, "RU": 10, "KZ": 10}
PUNCTUATION = " \t-‐–—·•.()/"


@lru_cache(maxsize=None)
def load(name):
    with (DATA/name).open(encoding="utf-8", newline="") as f:
        return tuple(csv.DictReader(f))


def countries():
    return {r["iso"]: r for r in load("countries.csv")}


def sources():
    return {r["id"]: r for r in load("sources.csv")}


def country_code(text):
    """Accept an ISO code or a name, return the ISO code."""
    rows = countries()
    if text.upper() in rows:
        return text.upper()
    key = fold(text)
    found = [k for k, r in rows.items() if key in map(fold, [r["name"], r["en"], *r["alias"].split()])]
    if len(found) != 1:
        raise ValueError(f"不认识国家或地区 {text}，可写两位代码，如 CN、JP、DE")
    return found[0]


def fold(text):
    """Compare names without case, accents or spaces."""
    text = unicodedata.normalize("NFKD", text.casefold().replace("ı", "i").replace("đ", "d"))
    return "".join(c for c in text if not unicodedata.combining(c) and not c.isspace() and c not in "-'’.·–")


# ---- 看不清的字符

def parse(pattern, part=False):
    """'云[KR]' -> [{'云'}, {'K','R'}], '?' -> None, any single character."""
    text = unicodedata.normalize("NFKC", pattern).upper()
    out, i = [], 0
    while i < len(text):
        c = text[i]
        if c == "[":
            j = text.find("]", i)
            if j < i+2:
                raise ValueError("方括号里写可能的字符，如 云[KR]")
            body = text[i+1:j]
            for a, b in re.findall(r"(\w)-(\w)", body):
                if ord(a) > ord(b):
                    raise ValueError(f"范围 {a}-{b} 顺序反了")
            body = re.sub(r"(\w)-(\w)", lambda m: "".join(map(chr, range(ord(m[1]), ord(m[2])+1))), body)
            out.append(frozenset(body)-set(" ,，、/"))
            i = j
        elif c == "]":
            raise ValueError("多了一个 ]")
        elif c == "?":
            out.append(None)
        elif c not in PUNCTUATION:
            out.append(frozenset(c))
        i += 1
    if not out:
        raise ValueError("没有可查的字符")
    if not part and all(x is None for x in out):
        raise ValueError("至少要有一个看得清或能缩小范围的字符")
    return out


def fits(tokens, code):
    return len(tokens) == len(code) and all(t is None or c in t for t, c in zip(tokens, code))


def is_clear(tokens):
    return all(t is not None and len(t) == 1 for t in tokens)


def shape(tokens):
    """One letter per character: l, d, k, or . when it could be several kinds."""
    def kind(c):
        return "d" if c in "0123456789" else "l" if c.isascii() or c in "ÄÖÜ" else "k"
    return "".join("." if t is None or len({kind(c) for c in t}) > 1 else kind(next(iter(t))) for t in tokens)


def whole(pattern, iso):
    """Candidate region codes when the text has the layout of a whole plate of this country."""
    chunks = [c for c in re.split(f"[{re.escape(PUNCTUATION)}]+(?![^\\[]*\\])", unicodedata.normalize("NFKC", pattern)) if c]
    tokens, gaps = [], set()
    for c in chunks:
        tokens += parse(c, True)
        gaps.add(len(tokens))
    form = shape(tokens)
    left, code, right = (re.sub(r"\[(\w+)\]|([ldk])", lambda m: f"[{m[1] or m[2]}.]", x)
                         for x in re.split("[()]", SHAPES[iso].replace(" ", "")))
    for start in range(len(form)):
        for end in range(start+1, min(start+4, len(form))+1):
            if (not any(start < g < end for g in gaps) and re.fullmatch(left, form[:start])
                    and re.fullmatch(code, form[start:end]) and re.fullmatch(right, form[end:])):
                yield tokens[start:end]


# ---- 正查

def result(kind, row, match):
    return {"table": kind, "country": row["country"], "country_name": countries()[row["country"]]["name"],
            "code": row["code"], "region": row["region"], "local": row["local"], "parent": row["parent"],
            "since": row["since"], "until": row["until"], "period": period(row), "current": not row["until"],
            "match": match, "note": row["note"], "source": row["source"].split()}


def period(row):
    """'<=1992' means seen by then, '<2007' means gone by then."""
    since, until = row["since"], row["until"]
    out = []
    if since:
        out.append(f"最晚 {since[2:]} 年已在用" if since.startswith("<=") else f"{since} 起")
    if until:
        out.append(f"{until[1:]} 年前已停用" if until.startswith("<") else f"用到 {until}")
    return "，".join(out)


def plate(pattern, country=None):
    """Codes matching a plate fragment, or a whole plate when no code fits as typed."""
    rows = [r for r in load("plates.csv") if not country or r["country"] == country]
    tokens = parse(pattern)
    found = [result("plate", r, "code") for r in rows if fits(tokens, r["code"].upper())]
    if found:
        return found
    codes = {}
    for r in rows:
        iso = r["country"]
        if iso not in codes:
            codes[iso] = list(whole(pattern, iso))
        if any(fits(t, r["code"].upper()) for t in codes[iso]):
            found.append(result("plate", r, "whole_plate"))
    return found


def split_calling(text):
    """'+86 871…' -> ('CN', …)"""
    plain = re.sub(r"[\s().-]", "", unicodedata.normalize("NFKC", text))
    if not plain.startswith(("+", "00")):
        return None, text
    digits = plain.lstrip("+") if plain.startswith("+") else plain[2:]
    best = {}
    for iso, r in countries().items():
        for c in r["calling"].split():
            if digits.startswith(c[1:]):
                best.setdefault(len(c), []).append(iso)
    if not best:
        raise ValueError(f"{text} 的国家代码不存在或看不清，可去掉国家代码再查")
    size = max(best)
    return best[size], digits[size-1:]


def area(pattern, country=None):
    """Area codes equal to the pattern, or the code at the front of a longer number."""
    isos, rest = split_calling(pattern)
    if isos and not rest:
        raise ValueError("只有国家代码，用 lookup.py country 查")
    if isos and country and country not in isos:
        raise ValueError("号码里的国家代码和 --country 不一致")
    tokens = parse(rest)
    if any(t is not None and not all(c.isdigit() for c in t) for t in tokens):
        raise ValueError("区号只写数字、? 和 [ ]，如 0?51")
    exact, front = [], []
    for r in load("areacodes.csv"):
        if country and r["country"] != country or isos and r["country"] not in isos:
            continue
        code, forms = r["code"], [tokens]
        if tokens[0] is not None and "0" not in tokens[0]:
            if code.startswith("0"):
                code = code[1:]  # 有人省略开头的 0
            elif tokens[0] == {"8"} and r["country"] in ("RU", "KZ") and not isos:
                forms.append(tokens[1:])  # 国内长途前缀 8
        for form in forms:
            if form and fits(form, code):
                exact.append(result("area", r, "code"))
                break
            limit = LONGEST[r["country"]]-(r["code"] != code)
            if max(len(code), 6) < len(form) <= limit and fits(form[:len(code)], code):
                front.append(result("area", r, "number"))
                break
    if exact:
        return exact
    if is_clear(tokens):
        size = {}
        for x in front:
            size[x["country"]] = max(size.get(x["country"], 0), len(x["code"]))
        front = [x for x in front if len(x["code"]) == size[x["country"]]]
    return front


def country(text="", drive=""):
    """Countries by calling code, vehicle sign, domain, ISO code or name."""
    out = []
    text = text.strip()
    low = unicodedata.normalize("NFKC", text)
    digits = re.fullmatch(r"\+?[\d?\[\]\s()-]+", low) and re.search(r"\d", low)
    for r in load("countries.csv"):
        if drive and r["drive"] != drive:
            continue
        hits = []
        if text:
            if low.startswith("."):
                want = parse(low[1:].replace("。", "."))
                hits = ["tld"] if any(fits(want, t[1:].upper()) for t in r["tld"].split()) else []
            elif digits:
                want = parse(low.replace("+", ""))
                codes = [c[1:] for c in r["calling"].split()]
                if any(fits(want, c) for c in codes):
                    hits = ["calling"]
                elif len(want) > 6 and any(fits(want[:len(c)], c) for c in codes):
                    hits = ["calling_prefix"]
            else:
                key = fold(low)
                names = [fold(x) for x in (r["name"], r["en"], *r["alias"].split(), r["alias"]) if x]
                if key in names:
                    hits.append("name")
                elif len(key) > (3 if low.isascii() else 1) and any(key in n for n in names):
                    hits.append("part_of_name")
                if len(low) <= 24 and re.fullmatch(r"[A-Za-z?\[\]\s-]+", low) and set(low) != {"?"}:
                    want = parse(low)
                    if any(fits(want, s) for s in r["vehicle"].split()):
                        hits.append("vehicle")
                    if any(fits(want, s.partition("=")[0]) for s in r["vehicle_old"].split(";")):
                        hits.append("vehicle_old")
                    if fits(want, r["iso"]):
                        hits.append("iso")
            if not hits:
                continue
        out.append(dict(r, calling=r["calling"].split(), tld=r["tld"].split(), hits=hits))
    if any("name" in x["hits"] for x in out):
        out = [x for x in out if x["hits"] != ["part_of_name"]]
    longest = max((len(c) for x in out if x["hits"] == ["calling_prefix"] for c in x["calling"]
                   if re.sub(r"\D", "", low).startswith(c[1:])), default=0)
    if longest and not any("calling" in x["hits"] for x in out) and re.fullmatch(r"\+?[\d\s()-]+", low):
        out = [x for x in out if any(len(c) == longest and re.sub(r"\D", "", low).startswith(c[1:])
                                     for c in x["calling"])]
    return out


# ---- 反查

def without_excluded(text):
    """Drop places a rule leaves out, as in 杉並区及び板橋区以外（練馬） or 北葛飾郡（杉戸町以外）."""
    return re.sub("^.*以外(?=（|$)", "", re.sub("（[^（）]*以外）", "", text))


def region(name, country=None, tables=("plate", "area")):
    """Codes of a place. Chinese counties are answered through their prefecture."""
    key = fold(name)
    if not key:
        raise ValueError("请写地名")
    if len(key) == 1 and key.isascii():
        raise ValueError("地名太短")
    ranked = []
    for kind in tables:
        for r in load(TABLES[kind][0]):
            if country and r["country"] != country:
                continue
            fields = [fold(without_excluded(r["region"])), fold(r["local"]), fold(r["parent"])]
            place = [x for f in fields[:2] for x in re.split(r"[、,()（）;:：]", f) if x]
            if r["country"] == "JP" and kind == "plate":
                place.append(fold(r["code"]))
            if key in place or key in [re.sub("[市省县区州盟]$", "", x) for x in place]:
                rank = 0
            elif any(key in f for f in fields[:2]):
                rank = 1
            elif key in fields[2]:
                rank = 2
            else:
                continue
            ranked.append((rank, result(kind, r, "region" if rank < 2 else "parent")))
    direct = list(ranked)
    if not country or country == "CN":
        for c in load("cn_counties.csv"):
            names = c["counties"].split("、")
            hits = [n for n in names if key == fold(n) or len(key) > 1 and fold(n).startswith(key)]
            if not hits or fold(c["city"]) == key:
                continue
            own = {c["city"]}
            for kind in tables:
                for r in load(TABLES[kind][0]):
                    if r["country"] != "CN" or r["until"]:
                        continue
                    covers = set(r["region"].split("、"))
                    if kind == "plate" and covers & own and r["code"][1] != "O":
                        x = result(kind, r, "county")
                    elif kind == "area" and r["code"] == c["areacode"] and covers & own:
                        x = result(kind, r, "county")
                    else:
                        continue
                    x["county"] = "、".join(f"{c['province']}{'' if c['city'] == c['province'] else c['city']}{n}"
                                            for n in hits if n != c["city"])
                    if x["county"] and not any(y["table"] == kind and y["code"] == x["code"] and y["country"] == "CN"
                                               and rank == 0 for rank, y in direct):
                        ranked.append((0, x))
    best = min((r for r, _ in ranked), default=0)
    seen, out = set(), []
    for rank, x in sorted(ranked, key=lambda t: (t[0], not t[1]["current"])):
        if x["table"] == "plate" and x["country"] == "CN" and x["code"][0] in "京津沪渝":
            x = dict(x, code=x["code"][0]+"[A-Z]", since="<=2007", period=period({"since": "<=2007", "until": ""}))
        ident = x["table"], x["country"], x["code"], x["region"], x.get("county")
        if (best < 2 and rank == 2) or ident in seen:
            continue
        seen.add(ident)
        out.append(x)
    return out


def coverage():
    names, out = countries(), []
    for kind, (file, _) in TABLES.items():
        count = {}
        for r in load(file):
            n = count.setdefault(r["country"], {"codes": set(), "sources": set()})
            n["codes"].add(r["code"])
            n["sources"].update(r["source"].split())
        for iso, n in count.items():
            out.append({"table": kind, "country": iso, "country_name": names[iso]["name"],
                        "codes": len(n["codes"]), "source": sorted(n["sources"])})
    return out


# ---- 输出

def line(x):
    where = x["region"] if not x["local"] or x["local"] == x["region"] else f"{x['region']} {x['local']}"
    if x.get("county"):
        where = f"{x['county']}（按所属的 {where} 给出）"
    parts = [f"{TABLES[x['table']][1]} {x['code']}", x["country_name"],
             f"{x['parent']} {where}" if x["parent"] not in ("", where) and not x.get("county") else where]
    if not x["current"]:
        parts.append("旧代码")
    return " | ".join(parts+[p for p in (x["period"], x["note"]) if p])+f" [{','.join(x['source'])}]"


def country_line(x):
    sign = f"车辆代号 {x['vehicle']}（{x['vehicle_source']}）" if x["vehicle"] else "车辆代号 未查到"
    old = f"，旧代号 {x['vehicle_old'].replace('=', ' ')}" if x["vehicle_old"] else ""
    return " | ".join(filter(None, [f"{x['name']} {x['en']} {x['iso']}", "电话 "+(" ".join(x["calling"]) or "无"),
        f"靠{x['drive']}行驶" if x["drive"] else "行驶方向 未查到", sign+old, "域名 "+(" ".join(x["tld"]) or "无"), x["note"]]))


def answer(a):
    """One dict per request, the same shape for every table."""
    if a.command == "tables":
        rows = coverage()
        return {"query": None, "count": len(rows), "results": rows, "sources": sources()}
    if a.command == "country":
        if not a.text and not a.drive:
            raise ValueError("写出电话代码、车辆代号、域名或国名，或用 --drive 左")
        rows = country(a.text or "", a.drive or "")
        used = {"itu-e164", "un-signs", "iana-root", "wd-country"}
    else:
        iso = country_code(a.country) if a.country else None
        rows = region(a.text, iso, (a.table,) if a.table else ("plate", "area")) if a.command == "region" \
            else {"plate": plate, "area": area}[a.command](a.text, iso)
        if a.current:
            rows = [x for x in rows if x["current"]]
        used = {s for x in rows for s in x["source"]}
    return {"query": a.text, "count": len(rows), "results": rows,
            "sources": {k: v for k, v in sources().items() if k in used and rows},
            "caution": CAUTION+(without_plate(a, rows) if a.command == "region" else "")}


def without_plate(a, rows):
    """Say so when a Chinese place has an area code and the standard gives it no letter."""
    mine = [x for x in rows if x["country"] == "CN"]
    if a.table == "area" or not mine or any(x["table"] == "plate" and x["current"] for x in mine):
        return ""
    return f"国家标准没有给{mine[0]['region']}单列车牌代号，同省的代号可用 region {mine[0]['parent']} --table plate 查。"


def show(a, data):
    rows = data["results"]
    if a.command == "tables":
        for kind, (_, title) in TABLES.items():
            print(f"{title}："+"，".join(f"{x['country_name']} {x['country']} {x['codes']} 个" for x in rows if x["table"] == kind))
        print(f"国际电话代码、行驶方向、车辆识别代号、域名：{len(load('countries.csv'))} 个国家和地区")
        return
    if not rows:
        have = {x["country_name"] for x in coverage() if a.command == "region" or x["table"] == a.command}
        print("没有查到。" + ("" if a.command == "country" else
              f"表里只有 {'、'.join(sorted(have))}，查不到不等于不存在。"))
        return
    for x in rows[:a.limit]:
        print(country_line(x) if a.command == "country" else line(x))
    if len(rows) > a.limit:
        print(f"共 {len(rows)} 条，只显示 {a.limit} 条，可加 --country、--limit 或 --json。")
    print("出处："+"；".join(f"{k}={v['title']}（{v['date'] or '日期不详'}）{v['url']}" for k, v in data["sources"].items()))
    if a.command != "country":
        print(data["caution"])


def main():
    p = argparse.ArgumentParser(description=__doc__+" 看不清的字符写 ?，几种可能写 [KR]，参数要加引号。")
    sub = p.add_subparsers(dest="command", required=True)
    for name, text, sample in (("plate", "车牌查地区", "如 云K、'云[KR]'、34"),
                               ("area", "区号或整个固话号码查地区", "如 0871、'0?51'、+81-75-123-4567"),
                               ("region", "地名查车牌和区号", "如 昆明、石林、München、京都")):
        c = sub.add_parser(name, help=text)
        c.add_argument("text", help=sample)
        c.add_argument("--country", help="只查一个国家或地区，如 CN、日本")
        c.add_argument("--current", action="store_true", help="不列已停用的旧代码")
        if name == "region":
            c.add_argument("--table", choices=tuple(TABLES), help="只查车牌或只查区号")
    c = sub.add_parser("country", help="国际电话代码、车辆识别代号、域名、行驶方向")
    c.add_argument("text", nargs="?", help="如 +84、.vn、'B?'、越南")
    c.add_argument("--drive", choices=("左", "右"), help="只列靠左或靠右行驶的")
    sub.add_parser("tables", help="列出收了哪些国家和地区")
    for c in sub.choices.values():
        c.add_argument("--limit", type=int, default=60, help="文字输出最多几条，默认 60")
        c.add_argument("--json", action="store_true", help="输出 JSON，不截断")
    a = p.parse_args()
    try:
        if a.limit < 1:
            raise ValueError("--limit 至少为 1")
        data = answer(a)
    except (ValueError, OSError, KeyError) as exc:
        p.error(str(exc))
    if a.json:
        json.dump(data, sys.stdout, ensure_ascii=False, indent=1)
        print()
    else:
        show(a, data)


if __name__ == "__main__":
    main()
