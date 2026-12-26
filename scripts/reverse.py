#!/usr/bin/env python3
"""把整图和几块裁图批量交给 360 识图与 Yandex，收回相似图、推荐词，汇总出现过的地名。加 --upload 才会上传。"""
import argparse
import base64
import csv
import html
import io
import json
import re
import secrets
import shutil
import subprocess
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPException
from pathlib import Path

import prepare

SO = "https://st.so.com/"
YANDEX = "https://yandex.com/images/search?"
LIMIT = {"360": 100, "yandex": 40}  # Yandex asks for a captcha from its second page on
MAX_BYTES = 1_900_000  # 360 refuses files above 2 MB

REGIONS = """北京 天津 上海 重庆 河北 山西 辽宁 吉林 黑龙江 江苏 浙江 安徽 福建 江西 山东 河南 湖北 湖南 广东 海南 四川 贵州
云南 陕西 甘肃 青海 台湾 内蒙古 广西 西藏 宁夏 新疆 香港 澳门
石家庄 唐山 秦皇岛 邯郸 邢台 保定 张家口 承德 沧州 廊坊 衡水 太原 大同 阳泉 长治 晋城 朔州 晋中 运城 忻州 临汾 吕梁
呼和浩特 包头 乌海 赤峰 通辽 鄂尔多斯 呼伦贝尔 巴彦淖尔 乌兰察布 沈阳 大连 鞍山 抚顺 本溪 丹东 锦州 营口 阜新 辽阳 盘锦
铁岭 朝阳 葫芦岛 长春 四平 辽源 通化 白山 松原 白城 延边 哈尔滨 齐齐哈尔 鸡西 鹤岗 双鸭山 大庆 伊春 佳木斯 七台河 牡丹江
黑河 绥化 大兴安岭 南京 无锡 徐州 常州 苏州 南通 连云港 淮安 盐城 扬州 镇江 泰州 宿迁 杭州 宁波 温州 嘉兴 湖州 绍兴 金华
衢州 舟山 台州 丽水 合肥 芜湖 蚌埠 淮南 马鞍山 淮北 铜陵 安庆 黄山 滁州 阜阳 宿州 六安 亳州 池州 宣城 福州 厦门 莆田 三明
泉州 漳州 南平 龙岩 宁德 南昌 景德镇 萍乡 九江 新余 鹰潭 赣州 吉安 宜春 抚州 上饶 济南 青岛 淄博 枣庄 东营 烟台 潍坊 济宁
泰安 威海 日照 临沂 德州 聊城 滨州 菏泽 郑州 开封 洛阳 平顶山 安阳 鹤壁 新乡 焦作 濮阳 许昌 漯河 三门峡 南阳 商丘 信阳 周口
驻马店 济源 武汉 黄石 十堰 宜昌 襄阳 鄂州 荆门 孝感 荆州 黄冈 咸宁 随州 恩施 神农架 长沙 株洲 湘潭 衡阳 邵阳 岳阳 常德
张家界 益阳 郴州 永州 怀化 娄底 湘西 广州 韶关 深圳 珠海 汕头 佛山 江门 湛江 茂名 肇庆 惠州 梅州 汕尾 河源 阳江 清远 东莞
中山 潮州 揭阳 云浮 南宁 柳州 桂林 梧州 北海 防城港 钦州 贵港 玉林 百色 贺州 河池 来宾 崇左 海口 三亚 儋州 成都 自贡 攀枝花
泸州 德阳 绵阳 广元 遂宁 内江 乐山 南充 眉山 宜宾 广安 达州 雅安 巴中 资阳 阿坝 甘孜 凉山 贵阳 六盘水 遵义 安顺 毕节 铜仁
黔西南 黔东南 黔南 昆明 曲靖 玉溪 保山 昭通 丽江 普洱 临沧 楚雄 红河 文山 西双版纳 大理 德宏 怒江 迪庆 拉萨 日喀则 昌都 林芝
山南 那曲 阿里 西安 铜川 宝鸡 咸阳 渭南 延安 汉中 榆林 安康 商洛 兰州 嘉峪关 金昌 白银 天水 武威 张掖 平凉 酒泉 庆阳 定西
陇南 临夏 甘南 西宁 海东 海北 黄南 果洛 玉树 海西 银川 石嘴山 吴忠 固原 中卫 乌鲁木齐 克拉玛依 吐鲁番 哈密 昌吉 博尔塔拉
巴音郭楞 阿克苏 喀什 和田 伊犁 塔城 阿勒泰""".split()
PROVINCES = set(REGIONS[:34])
REGION = re.compile("|".join(sorted(REGIONS, key=len, reverse=True)))
PARK = "国家|森林公园|地质公园|湿地公园|公园|风景名胜区|风景区|旅游区|景区|景点|度假区"
FEATURE = re.compile(f"(?:{PARK}|水库|瀑布|草原|沙漠|长城|半岛|古镇|大桥|高速|[山峰岭崖岩峡谷沟洞湖岛湾寺庙塔桥村寨镇乡县市州关])+")
# Words that end like a place name but name nothing in particular.
GENERIC = set("""登山 爬山 高山 名山 大山 深山 上山 下山 青山 雪山 火山 石山 江山 山峰 主峰 高峰 顶峰 险峰 山岭 山崖 悬崖 断崖
山岩 岩 奇岩 山峡 山谷 峡谷 大峡谷 河谷 山沟 溶洞 山洞 湖 大湖 海岛 小岛 海湾 寺 古寺 寺庙 山塔 古塔 铁塔 大桥 小桥 石桥 桥
山村 小山村 农村 乡村 古村 村 城镇 小镇 古镇 乡 家乡 故乡 城市 都市 市 县 州 关 有关 相关 公园 森林公园 国家公园 地质公园 风景区
景区 旅游景区 旅游区 水库 瀑布 大瀑布 草原 大草原 沙漠 大沙漠 长城 半岛 高速 小山 群山 远山 登顶峰 最高峰 第一峰 山寨 开关 机关 灯塔 超市 全国 中国 我国""".split())
CUT = re.compile("[的在和与了是去到从游爬登看第座这那有之于及或把被拍一个该此各为叫]")


class Blocked(Exception):
    """The site asked for verification or refused us. Never worked around."""


class BadImage(ValueError):
    """The site did not take this picture. The only failure worth sending it once more."""


REFUSED = (r"captcha|forbidden|access denied|too many requests|rate[ _-]?limit|not a robot|не робот|"
           r"验证码|请.{0,16}验证|人机验证|安全验证|拒绝|禁止访问|频繁|限流")
CODES = r"(?:401|403|407|429|451)\b"


def allowed(reply):
    """Sites also refuse under HTTP 200. Reads status fields only, never captions or article text."""
    for part in (reply, reply.get("data")) if isinstance(reply, dict) else ():
        if not isinstance(part, dict):
            continue
        control = {k.lower().replace("_", ""): v for k, v in part.items()}
        reason = " ".join(str(control[k]) for k in (
            "errno", "code", "status", "statuscode", "errorcode", "type", "errmsg", "error", "msg", "message",
            "reason", "detail", "errordescription") if k in control)
        said = re.search(rf"\b{CODES}|{REFUSED}", reason, re.I)
        if said or any(str(control.get(k) or "").lower() not in ("", "0", "false")
                       for k in ("captcha", "captchaurl", "captcharequired", "needcaptcha")):
            raise Blocked(f"网站拒绝访问或要求验证（{said[0] if said else '验证码'}）")
    return reply


def fetch(url, data=None, headers=None):
    request = urllib.request.Request(url, data, {"User-Agent": "reverse-image-search/1.0", **(headers or {})})
    try:
        with urllib.request.urlopen(request, timeout=40) as r:
            final, body = r.geturl(), r.read()
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403, 407, 429, 451):
            raise Blocked(f"网站拒绝请求（HTTP {exc.code}）") from exc
        raise
    if re.search("captcha|verify", urllib.parse.urlsplit(final).path, re.I):
        raise Blocked("网站要求验证码")
    for heading in re.findall(rb"<(?:title|h1)\b[^>]*>(.{0,300}?)<", body[:20000], re.I | re.S):
        text = heading.decode("utf-8", "replace").strip()
        if re.match(CODES, text) or re.search(REFUSED, text, re.I):
            raise Blocked(f"网站拒绝访问或要求验证（{text[:40]}）")
    return body


# Pictures

def ffmpeg(data, vf, *output):
    cmd = ["ffmpeg", "-nostdin", "-loglevel", "error", "-protocol_whitelist", "pipe", "-i", "pipe:0",
           "-frames:v", "1", "-map_metadata", "-1", "-vf", vf, *output, "-f", "image2pipe", "pipe:1"]
    r = subprocess.run(cmd, input=data, capture_output=True, timeout=90)
    if r.returncode or not r.stdout:
        raise ValueError("裁图失败，检查裁框是否越界。"+r.stderr.decode("utf-8", "replace").strip()[-300:])
    return r.stdout


def decode(path):
    """The first frame as PNG, turned the way viewers show it, with its size."""
    with prepare.literal(path) as source:
        png = subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-protocol_whitelist", "file,pipe",
                              "-i", source, "-frames:v", "1", "-map_metadata", "-1", "-c:v", "png",
                              "-f", "image2pipe", "pipe:1"], capture_output=True, timeout=90)
    if png.returncode or not png.stdout.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("无法解码图片。"+png.stderr.decode("utf-8", "replace").strip()[-300:])
    return png.stdout, int.from_bytes(png.stdout[16:20], "big"), int.from_bytes(png.stdout[20:24], "big")


def strip_jpeg(data):
    """Drop EXIF, XMP, ICC and comments. Keeps only what is needed to decode."""
    out, i = bytearray(data[:2]), 2
    while i+4 <= len(data) and data[i] == 0xff:
        kind, end = data[i+1], i+2+int.from_bytes(data[i+2:i+4], "big")
        if kind == 0xda:
            return bytes(out+data[i:])
        if not (0xe1 <= kind <= 0xed or kind in (0xef, 0xfe)):
            out += data[i:end]
        i = end
    raise ValueError("JPEG 不完整")


def cut(png, box):
    x, y, w, h = box
    # Engines refuse very small pictures, so enlarge those and shrink the big ones.
    scale = min(1600/max(w, h), max(1, min(4, 320/min(w, h))))
    vf = prepare.filters(argparse.Namespace(crop=box, hflip=False, gamma=1, brightness=0, contrast=1, scale=1))
    vf += f",scale={max(1, round(w*scale))}:{max(1, round(h*scale))}:flags=lanczos,format=yuvj420p"
    for quality in (2, 5, 10):
        data = strip_jpeg(ffmpeg(png, vf, "-c:v", "mjpeg", "-q:v", str(quality)))
        if len(data) <= MAX_BYTES:
            return data
    raise ValueError("裁图压缩后仍超过 2 MB")


def boxes(a, width, height):
    """Named crop boxes in pixels. The whole photo goes only when asked for or when nothing else is."""
    out, taken = {}, set()

    def add(name, box):
        # Some disks treat A and a as one file, and then the preview would not show what is sent.
        key = unicodedata.normalize("NFC", name).casefold()
        if key in taken:
            raise ValueError(f"裁图名 {name} 重复。grid 加行列号和 whole 留给自动切块与整图，大小写不算区别")
        taken.add(key)
        out[name] = box

    for name, *box in a.crop or []:
        if not re.fullmatch(r"[\w-]{1,40}", name):
            raise ValueError("裁图名用字母、数字、汉字、下划线或连字符，且不重复")
        x, y, w, h = map(int, box)
        if min(x, y) < 0 or min(w, h) < 1 or x+w > width or y+h > height:
            raise ValueError(f"裁图 {name} 超出图片范围 {width}x{height}")
        add(name, (x, y, w, h))
    if a.grid:
        m = re.fullmatch(r"([1-6])x([1-6])", a.grid)
        if not m:
            raise ValueError("--grid 写成 列x行，如 3x2，每边最多 6")
        cols, rows = map(int, m.groups())
        # Neighbours overlap by a quarter so that a landmark on a seam survives in one of them.
        w, h = (round(size/(1+.75*(n-1))) for size, n in ((width, cols), (height, rows)))
        for r in range(rows):
            for c in range(cols):
                add(f"grid{r+1}{c+1}", (round((width-w)*c/max(1, cols-1)), round((height-h)*r/max(1, rows-1)), w, h))
    if a.whole or not out:
        add("whole", (0, 0, width, height))
    return out


# Engines. Each returns (keywords, items) and keeps what it already has when a later page fails.

def after_brace(text):
    return allowed(json.loads(text[text.index("{"):text.rindex("}")+1]))


def so360(image, depth, pause):
    form = {"src": "st", "submittype": "upload", "img_url": "", "upload": "image.jpg",
            "img_buf": "data:image/jpeg;base64,"+base64.b64encode(image).decode()}
    page = fetch(SO+"r?src=st&srcsp=home", urllib.parse.urlencode(form).encode()).decode("utf-8", "replace")
    m = re.search(r'data-imgurl="([^"]+)"', page)
    if not m:
        if re.match(r'\W*\{\s*"', page):
            after_brace(page)
        raise BadImage("360 没有收下这张图，换大一点或内容更多的裁图")
    key = urllib.parse.urlencode({"img_url": html.unescape(m[1])}).encode()

    def ask(kind, start):
        time.sleep(pause)
        reply = after_brace(fetch(f"{SO}stu?a={kind}&start={start}", key).decode("utf-8", "replace"))
        if reply.get("errno"):
            raise ValueError(f"360 返回错误 {reply['errno']}")
        return (reply.get("data") or {}).get("result") or []

    words, items, seen, note = [], [], set(), None
    try:
        # The word list sometimes comes back empty and is there a second later.
        words = [w for w in ask("dqrecomm", 0) or ask("dqrecomm", 0) if isinstance(w, str)]
        for start in range(0, depth, 20):
            found = ask("mrecomm", start)
            for rank, v in enumerate(found, start+1):
                if v.get("imgkey") in seen or rank > depth:
                    continue
                seen.add(v.get("imgkey"))
                items.append({"rank": rank, "title": v.get("title") or "", "keyword": v.get("keyword") or "",
                              "text": v.get("content") or "", "page": v.get("purl") or "",
                              "image": v.get("imgurl") or "",
                              "thumb": f"https://{v.get('https')}/bdr/400_300_/{v.get('imgkey')}"})
            if not found:
                break
    except (Blocked, ValueError, OSError, HTTPException) as exc:
        if not words and not items:
            raise
        note = exc
    if not words and not items:
        raise BadImage("360 收下了图，但没有给出任何内容")
    return words, items, note


def yandex_state(page):
    blocks = re.findall(r'data-state="([^"]*)"', page)
    if not blocks:
        raise ValueError("Yandex 返回的页面里没有结果数据，页面结构可能变了")
    return allowed(allowed(json.loads(html.unescape(max(blocks, key=len))))["initialState"])


def yandex(image, depth, pause):
    ask = {"rpt": "imageview", "format": "json",
           "request": json.dumps({"blocks": [{"block": "b-page_type_search-by-image__link"}]})}
    mark = secrets.token_hex(12)
    body = (f'--{mark}\r\nContent-Disposition: form-data; name="upfile"; filename="image.jpg"\r\n'
            "Content-Type: image/jpeg\r\n\r\n").encode()+image+f"\r\n--{mark}--\r\n".encode()
    reply = allowed(json.loads(fetch(YANDEX+urllib.parse.urlencode(ask), body,
                                     {"Content-Type": "multipart/form-data; boundary="+mark})))
    try:
        cbir = reply["blocks"][0]["params"]["cbirId"]
    except (KeyError, IndexError, TypeError) as exc:
        raise BadImage("Yandex 没有收下这张图") from exc
    time.sleep(pause)
    state = yandex_state(fetch(YANDEX+urllib.parse.urlencode(
        {"rpt": "imageview", "cbir_page": "similar", "cbir_id": cbir})).decode("utf-8", "replace"))
    words = [t["text"] for t in (state.get("cbirTags") or {}).get("tags") or [] if t.get("text")]
    found = ((state.get("serpList") or {}).get("items") or {}).get("entities") or {}
    items = []
    for v in sorted(found.values(), key=lambda v: v.get("pos", 0))[:depth]:
        snippet = v.get("snippet") or {}
        items.append({"rank": v.get("pos", 0)+1, "title": snippet.get("title") or v.get("alt") or "", "keyword": "",
                      "text": snippet.get("text") or "", "page": snippet.get("url") or "",
                      "image": v.get("origUrl") or "", "thumb": "https:"+v["image"] if v.get("image") else ""})
    return words, items, None


ENGINES = {"360": so360, "yandex": yandex}


def ask_twice(engine, image, depth, pause):
    """Both sites now and then fail on a picture they accept a moment later under another encoding."""
    try:
        return ENGINES[engine](image, depth, pause)
    except BadImage:
        time.sleep(pause)
        again = strip_jpeg(ffmpeg(image, "format=yuvj420p", "-c:v", "mjpeg", "-q:v", "4"))
        return ENGINES[engine](again, depth, pause)


def search(engine, crops, depth, pause):
    """Every crop on one engine, one after another. A refusal ends that engine, not the others."""
    out = []
    for i, (name, image) in enumerate(crops.items()):
        if i:
            time.sleep(pause)
        row = {"crop": name, "engine": engine, "keywords": [], "items": [], "error": None}
        out.append(row)
        try:
            row["keywords"], row["items"], note = ask_twice(engine, image, min(depth, LIMIT[engine]), pause)
            if isinstance(note, Blocked):  # Refused on a later page. Keep the first ones, send nothing more.
                raise note
            row["error"] = note and (str(note) or type(note).__name__)
        except Blocked as exc:
            row["error"] = f"{exc}，已停止使用 {engine}"
            out += [{**row, "crop": rest, "error": f"{engine} 已停用，没有搜索"} for rest in list(crops)[i+1:]]
            break
        except (ValueError, KeyError, OSError, HTTPException, AttributeError, TypeError) as exc:
            row["error"] = str(exc) or type(exc).__name__
    return out


# Place names

def names(text):
    """Chinese place-like words. Rough on purpose, since a missed name costs more than a stray one."""
    out = []
    for run in re.findall(r"[\u4e00-\u9fff]+", text):
        out += REGION.findall(run)
        start = 0
        for m in FEATURE.finditer(run):
            word = run[max(start, m.start()-5):m.end()]
            start = m.end()
            word = re.sub(f"(?<=..)(?:{PARK})+$", "", CUT.split(word)[-1])
            region = REGION.match(word)
            if region and len(word)-region.end() >= 2:
                word = word[region.end():].lstrip("省市")
            if len(word) >= 2 and word not in GENERIC and not FEATURE.fullmatch(word) and word not in out:
                out.append(word)
    return list(dict.fromkeys(out))


def places(rows):
    """Names with the crops, engines and pages that gave them. Single hits stay in.

    region lists the provinces and cities written beside the name, which is a hint and not a lookup.
    """
    found = {}

    def note(name, row, kind, rank, title, page):
        p = found.setdefault(name, {"pages": set(), "from": set(), "crops": set(), "region": {}, "best": None})
        p["from"].add((row["crop"], row["engine"], kind))
        p["crops"].add(row["crop"])
        p["pages"].add(page or title)
        if kind == "结果" and (p["best"] is None or rank < p["best"][0]):
            p["best"] = rank, row["crop"], row["engine"], title, page

    for row in rows:
        for word in row["keywords"]:
            for name in names(word):
                note(name, row, "推荐词", 0, f"{row['engine']} {row['crop']} 推荐词：{word}", "")
        for v in row["items"]:
            head = v["title"]+" "+v["keyword"]
            near = set(REGION.findall(head+" "+v["text"]))
            # Body text is long and mostly noise, so it is read only when the title names no feature.
            for name in names(head) if set(names(head))-near else names(head+" "+v["text"]):
                note(name, row, "结果", v["rank"], v["title"], v["page"])
                for r in near-{name}:
                    found[name]["region"][r] = found[name]["region"].get(r, 0)+1
    # "乐清雁荡山" also supports "雁荡山" when that stands on its own elsewhere.
    for long in sorted(found, key=len, reverse=True):
        short = next((long[i:] for i in range(1, len(long)-2) if long[i:] in found), None)
        if short:
            a, b = found.pop(long), found[short]
            for key in ("pages", "from", "crops"):
                b[key] |= a[key]
            for r, n in a["region"].items():
                b["region"][r] = b["region"].get(r, 0)+n
            b["best"] = min(filter(None, (a["best"], b["best"])), default=None)
    out = []
    for name, p in found.items():
        rank, crop, engine, title, page = p["best"] or (None, None, None, min(p["pages"]), "")
        out.append({"name": name, "sources": len(p["from"]), "pages": len(p["pages"]),
                    "in_keywords": any(kind == "推荐词" for _, _, kind in p["from"]), "crops": sorted(p["crops"]),
                    "region": sorted(p["region"], key=lambda r: (-p["region"][r], r)), "best_rank": rank, "best_crop": crop, "best_engine": engine, "example": title, "page": page})
    return sorted(out, key=lambda p: (-p["sources"], -p["pages"], p["best_rank"] or 999, p["name"]))


def leads(table):
    """Names an engine both suggested and showed in a result, in order of rank, never of frequency.

    Famous places fill the results of any mountain photo, so counting hits would bury the rest.
    """
    both = [r for r in table if r["name"] not in REGIONS and r["in_keywords"] and r["best_rank"]]
    return [f"{r['name']}{'（'+' '.join(r['region'][:2])+'）' if r['region'] else ''} {r['best_crop']}#{r['best_rank']}"
            for r in sorted(both, key=lambda r: (r["best_rank"], r["name"]))]


def by_region(table):
    """Every name once, as "name crop#rank" under the city or province written beside it."""
    out = {}
    for r in table:
        if r["name"] in REGIONS:
            continue
        home = next((x for x in r["region"] if x not in PROVINCES), (r["region"] or ["未注明"])[0])
        where = f"{r['best_crop']}#{r['best_rank']}" if r["best_rank"] else ""
        mark = "推荐词" if r["in_keywords"] else ""
        out.setdefault(home, []).append(" ".join(filter(None, (r["name"], where, mark))))
    return {k: "、".join(out[k]) for k in sorted(out, key=lambda k: (k == "未注明", -len(out[k]), k))}


# Output

def thumbnail(v):
    from PIL import Image, ImageOps
    try:
        with Image.open(io.BytesIO(fetch(v["thumb"]))) as im:
            return ImageOps.fit(im.convert("RGB"), (240, 180))
    except (Blocked, ValueError, OSError, HTTPException):
        return None


def sheet(items, thumbs, path):
    """Numbered thumbnails on one page. Numbers are the ranks in results.json."""
    from PIL import Image, ImageDraw
    page = Image.new("RGB", (6*246, -(-len(items)//6)*186), "white")
    draw = ImageDraw.Draw(page)
    for i, (v, im) in enumerate(zip(items, thumbs)):
        x, y = i % 6*246, i//6*186
        if im:
            page.paste(im, (x, y))
        draw.rectangle((x, y, x+30, y+15), fill="black")
        draw.text((x+4, y+2), str(v["rank"]), fill="white")
    page.save(path, quality=85)


def sheets(rows, out):
    """One page per search. All thumbnails share one pool, since they come from image hosts, not the engines."""
    done = {}
    with ThreadPoolExecutor(16) as pool:
        jobs = [(row, [(v, pool.submit(thumbnail, v)) for v in row["items"] if v["thumb"]]) for row in rows]
        for row, pairs in jobs:
            if pairs:
                path = out/f"sheet-{row['crop']}-{row['engine']}.jpg"
                thumbs = [f.result() for _, f in pairs]
                sheet([v for v, _ in pairs], thumbs, path)
                done[row["crop"], row["engine"]] = str(path), sum(im is not None for im in thumbs)
    return done


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("photo", type=Path, help="本地图片")
    p.add_argument("--out", type=Path, required=True, help="存放裁图和结果的目录")
    p.add_argument("--crop", nargs=5, action="append", metavar=("名称", "X", "Y", "W", "H"),
                   help="一块裁图，左上角起算的像素坐标和宽高，可重复")
    p.add_argument("--grid", metavar="列x行", help="均匀切块，相邻块重叠四分之一，如 3x2")
    p.add_argument("--whole", action="store_true", help="给了裁图时，也搜整张图")
    p.add_argument("--engine", nargs="+", choices=list(ENGINES), default=list(ENGINES), help="默认两家都用")
    p.add_argument("--depth", type=int, default=100, help="每块裁图看多少条，默认 100。360 至多约 100，Yandex 至多 40")
    p.add_argument("--pause", type=float, default=.5, help="同一网站两次请求的间隔秒数，默认 0.5")
    p.add_argument("--sheet", action="store_true", help="把缩略图按名次拼成一页，需 Pillow")
    p.add_argument("--upload", action="store_true",
                   help="用户已允许上传到识图网站。不加时只在本机生成裁图")
    a = p.parse_args()
    if not shutil.which("ffmpeg"):
        p.error("缺少 FFmpeg，请先从 https://ffmpeg.org/download.html 安装并加入 PATH")
    if not a.photo.is_file():
        p.error("找不到图片")
    if a.depth < 1 or not .2 <= a.pause <= 60:
        p.error("--depth 至少为 1，--pause 范围 0.2–60")
    if (a.out/"results.json").exists():
        p.error("输出目录里已有 results.json，请换一个目录")
    if a.sheet:
        try:
            import PIL  # noqa: F401
        except ImportError:
            p.error("--sheet 需要 Pillow，去掉它也能搜索")
    try:
        png, width, height = decode(a.photo)
        frame = boxes(a, width, height)
        for name in [f"crop-{n}.jpg" for n in frame]+["results.json", "places.csv"]+[
                f"sheet-{n}-{e}.jpg" for n in frame for e in a.engine if a.sheet]:
            target = a.out/name
            if target.is_symlink() or target.exists() and (not target.is_file() or target.samefile(a.photo)):
                raise ValueError(f"{name} 就是原图，或是链接、目录，不会改写。请换一个输出目录")
        crops = {name: cut(png, box) for name, box in frame.items()}
        a.out.mkdir(parents=True, exist_ok=True)
        for name, data in crops.items():
            (a.out/f"crop-{name}.jpg").write_bytes(data)
    except (ValueError, OSError, subprocess.TimeoutExpired) as exc:
        p.error(str(exc))
    report = {"size": [width, height], "crops": {k: list(v) for k, v in frame.items()}, "uploaded": a.upload}
    if not a.upload:
        report["note"] = "没有上传。先看裁图里有没有人脸、车牌等，用户允许后加 --upload 再运行。"
        print(json.dumps(report, ensure_ascii=False, indent=1))
        return
    engines = list(dict.fromkeys(a.engine))
    with ThreadPoolExecutor(len(engines)) as pool:
        rows = [r for rs in pool.map(lambda e: search(e, crops, a.depth, a.pause), engines) for r in rs]
    table = places(rows)
    (a.out/"results.json").write_text(json.dumps({**report, "searches": rows}, ensure_ascii=False, indent=1),
                                      encoding="utf-8")
    with (a.out/"places.csv").open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["name", "sources", "pages", "in_keywords", "crops", "region", "best_rank", "best_crop",
                    "best_engine", "example", "page"])
        w.writerows([" ".join(v) if isinstance(v, list) else v for v in r.values()] for r in table)
    drawn, searches = sheets(rows, a.out) if a.sheet else {}, []
    for row in rows:
        line = {"crop": row["crop"], "engine": row["engine"], "results": len(row["items"]),
                "keywords": row["keywords"]}
        if row["error"]:
            line["error"] = row["error"]
        if (row["crop"], row["engine"]) in drawn:
            line["sheet"], line["thumbs"] = drawn[row["crop"], row["engine"]]
        searches.append(line)
    report.update(searches=searches, regions={r["name"]: r["pages"] for r in table if r["name"] in REGIONS},
                  places=by_region(table))
    first = leads(table)
    if first:
        report = {"leads": first, "leads_note": "既是推荐词、又写在结果标题里的地名，逐个对照画面再取舍。"
                  "次序和出现次数都不代表可能性，越有名的地方照片越多。正确地点也可能只在下面的 places 里", **report}
    print(json.dumps(report, ensure_ascii=False, indent=1))
    if not any(row["items"] or row["keywords"] for row in rows):
        print("没有取得任何结果，原因见各条 error。这不等于没有相似图。", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
