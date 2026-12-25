#!/usr/bin/env python3
"""在本机读出照片里的文字。整图读一遍，再放大分块读，合并重复，可试左右翻转。不上传图片。"""
import argparse
import importlib.util
import json
import math
import re
import shutil
import subprocess
import sys
import time
import unicodedata
from difflib import SequenceMatcher
from pathlib import Path

from terrain import optional

LANGS = {"zh": ("zh-Hans", "zh-Hant"), "ja": ("ja-JP",), "en": ("en-US",), "ko": ("ko-KR",)}
SMALL = 20  # Original letter height in pixels below which an enlarged reading is only a hint.

# macOS ships a text recogniser. JavaScript for Automation reaches it without any Python package.
VISION = """
['Foundation', 'CoreGraphics', 'CoreImage', 'Vision'].forEach(name => ObjC.import(name));
const move = (a, tx, ty) => $.CGAffineTransformMake(a, 0, 0, 1, tx, ty);
function run(argv) {
  const job = JSON.parse(argv[0]);
  const url = $.NSURL.fileURLWithPath(job.path);
  let img = $.CIImage.imageWithContentsOfURLOptions(url, $.NSDictionary.dictionaryWithObjectForKey($(true), $.kCIImageApplyOrientationProperty));
  if (!img || img.isNil()) return JSON.stringify({error: 'decode'});
  const full = img.extent, W = full.size.width, H = full.size.height;
  img = img.imageByApplyingTransform(move(1, -full.origin.x, -full.origin.y));
  const out = {width: W, height: H, tiles: []};
  for (const t of job.tiles) {
    const [x, y, w, h] = t.box, s = t.scale, lines = [];
    let part = img.imageByCroppingToRect($.CGRectMake(x, H-y-h, w, h));
    part = part.imageByApplyingTransform(move(1, -x, -(H-y-h)));
    if (s != 1) {
      const f = $.CIFilter.filterWithName('CILanczosScaleTransform');
      f.setValueForKey(part.imageByClampingToExtent, 'inputImage');
      f.setValueForKey($(s), 'inputScale');
      f.setValueForKey($(1), 'inputAspectRatio');
      part = f.outputImage.imageByCroppingToRect($.CGRectMake(0, 0, Math.floor(w*s), Math.floor(h*s)));
    }
    if (t.flip) part = part.imageByApplyingTransform(move(-1, Math.floor(w*s), 0));
    for (const langs of job.langs) {
      const req = $.VNRecognizeTextRequest.alloc.init;
      req.recognitionLevel = 0;
      req.usesLanguageCorrection = false;
      req.minimumTextHeight = 0;
      req.recognitionLanguages = $(langs);
      const handler = $.VNImageRequestHandler.alloc.initWithCIImageOptions(part, $({}));
      const err = $();
      if (!handler.performRequestsError($([req]), err))
        return JSON.stringify({error: err.isNil() ? 'unknown' : ObjC.unwrap(err.localizedDescription)});
      for (let i = 0; i < req.results.count; i++) {
        const seen = req.results.objectAtIndex(i), best = seen.topCandidates(1);
        if (!best.count) continue;
        const b = seen.boundingBox, c = best.objectAtIndex(0);
        lines.push({text: ObjC.unwrap(c.string), confidence: c.confidence, korean: langs[0] == 'ko-KR',
                    box: [b.origin.x, 1-b.origin.y-b.size.height, b.size.width, b.size.height]});
      }
    }
    out.tiles.push(lines);
  }
  return JSON.stringify(out);
}
"""


class Vision:
    name = "macOS Vision"

    def __init__(self, langs, download):
        self.groups = [[c for k in ("zh", "ja", "en") if k in langs for c in LANGS[k]]]
        if "ko" in langs:
            self.groups.append(["ko-KR", "en-US"])
        self.groups = [g for g in self.groups if g and g != ["en-US"] or langs == ["en"]]

    def ask(self, path, tiles):
        job = {"path": str(path.resolve()), "tiles": tiles, "langs": self.groups}
        r = subprocess.run(["osascript", "-l", "JavaScript", "-e", VISION, json.dumps(job)],
                           capture_output=True, text=True, timeout=60+20*len(tiles))
        if r.returncode:
            raise ValueError(f"系统文字识别没有运行成功。{r.stderr.strip()[-300:]}")
        out = json.loads(r.stdout)
        if "error" in out:
            raise ValueError("图片无法打开" if out["error"] == "decode" else f"系统文字识别报错 {out['error']}")
        return out

    def size(self, path):
        out = self.ask(path, [])
        return int(out["width"]), int(out["height"])

    def read(self, path, tiles):
        """Lines per tile, boxes as fractions of the tile from its top left corner."""
        return self.ask(path, tiles)["tiles"]


def korean_model():
    """The Korean model is a separate download into the package folder."""
    found = importlib.util.find_spec("rapidocr")
    return bool(found and any(Path(found.origin).parent.rglob("korean_PP-OCRv5_rec_mobile.onnx")))


class Rapid:
    name = "RapidOCR"

    def __init__(self, langs, download):
        optional("onnxruntime")
        rapid = optional("rapidocr")
        self.np, self.image, self.ops = optional("numpy"), optional("PIL.Image"), optional("PIL.ImageOps")
        self.picture = None
        quiet = {"Global.log_level": "critical"}
        self.models = [(False, rapid.RapidOCR(params=quiet))] if set(langs)-{"ko"} else []
        if "ko" in langs:
            chosen = dict(quiet, **{"Rec.lang_type": rapid.LangRec.KOREAN, "Rec.ocr_version": rapid.OCRVersion.PPOCRV5,
                                    "Rec.model_type": rapid.ModelType.MOBILE})
            if not download and not korean_model():
                raise ValueError("RapidOCR 随包的模型不含韩文。加 --download-korean 从国内的 ModelScope 下载约 13 MB 的韩文模型，"
                                 "以后不再下载。不读韩文可用 --lang zh en ja")
            self.models.append((True, rapid.RapidOCR(params=chosen)))

    def size(self, path):
        try:
            with self.image.open(path) as im:
                self.picture = self.ops.exif_transpose(im).convert("RGB")
        except (OSError, self.image.DecompressionBombError) as exc:
            raise ValueError(f"图片无法打开。{exc}") from exc
        return self.picture.size

    def read(self, path, tiles):
        out = []
        for t in tiles:
            x, y, w, h = t["box"]
            part = self.picture.crop((x, y, x+w, y+h))
            if t["scale"] != 1:
                part = part.resize((int(w*t["scale"]), int(h*t["scale"])), self.image.Resampling.LANCZOS)
            if t["flip"]:
                part = self.ops.mirror(part)
            pixels, lines = self.np.asarray(part)[:, :, ::-1], []
            for korean, model in self.models:
                r = model(pixels)
                for quad, text, score in zip(r.boxes if r.boxes is not None else (), r.txts or (), r.scores or ()):
                    (x0, y0), (x1, y1) = quad.min(axis=0).tolist(), quad.max(axis=0).tolist()
                    lines.append({"text": text, "confidence": float(score), "korean": korean,
                                  "box": [x0/part.width, y0/part.height, (x1-x0)/part.width, (y1-y0)/part.height]})
            out.append(lines)
        return out


class Both:
    name = "RapidOCR 与 macOS Vision"

    def __init__(self, langs, download):
        # The system reader covers Korean when RapidOCR lacks that model.
        mine = [v for v in langs if v != "ko" or download or korean_model()]
        self.parts = ([Rapid(mine, download)] if mine else [])+[Vision(langs, download)]

    def size(self, path):
        return [p.size(path) for p in self.parts][0]

    def read(self, path, tiles):
        return [sum(lines, []) for lines in zip(*(p.read(path, tiles) for p in self.parts))]


ENGINES = {"rapidocr": Rapid, "vision": Vision, "both": Both}


def engine(name, langs, download):
    system = sys.platform == "darwin" and bool(shutil.which("osascript"))
    rapid = all(importlib.util.find_spec(v) for v in ("rapidocr", "onnxruntime"))
    if name == "auto":
        if not (system or rapid):
            raise ValueError("没有可用的文字识别。在虚拟环境里装 rapidocr 和 onnxruntime，两个都要，"
                             "连同依赖约 90 MB，模型随包安装，步骤见 references/setup.md")
        name = "both" if system and rapid else "vision" if system else "rapidocr"
        if name == "rapidocr" and not (download or korean_model()):
            langs = [v for v in langs if v != "ko"] or langs
    if name != "rapidocr" and not system:
        raise ValueError("系统自带的文字识别只在 macOS 上有，其他系统用 --engine rapidocr")
    return ENGINES[name](langs, download)


# Planning and merging. No recogniser needed below.

def plan(width, height, area, tile, zoom, overlap, flip=False):
    """The whole picture first, then overlapping enlarged pieces."""
    x0, y0, w, h = area
    tiles = [{"name": "整图" if (w, h) == (width, height) else "选区", "box": [x0, y0, w, h], "scale": 1, "flip": flip}]
    if not tile:
        return tiles

    def cuts(start, size):
        count = max(1, math.ceil((size-overlap*tile)/((1-overlap)*tile)))
        side = min(tile, size)
        return [(round(start+i*(size-side)/max(1, count-1)), side) for i in range(count)]
    for r, (y, hh) in enumerate(cuts(y0, h), 1):
        for c, (x, ww) in enumerate(cuts(x0, w), 1):
            tiles.append({"name": f"第{r}行第{c}块", "box": [x, y, ww, hh], "scale": zoom, "flip": flip})
    return tiles


def plain(text):
    return "".join(c for c in unicodedata.normalize("NFKC", text).casefold() if c.isalnum())


def usable(line, wide, high):
    """Drop two kinds of nonsense: other scripts forced through the Korean reader, and one letter for a long sign."""
    text = plain(line["text"])
    room = sum(1 if unicodedata.east_asian_width(c) in "WF" else .5 for c in text)
    if room < .45*max(wide, high)/min(wide, high):
        return False
    letters = [c for c in text if c.isalpha()]
    return not line["korean"] or bool(letters) and sum("가" <= c <= "힣" for c in letters) > .6*len(letters)


def place(tiles, found, area):
    """Lines in pixels of the upright original, unflipped."""
    x0, y0, w0, h0 = area
    out = []
    for t, lines in zip(tiles, found):
        x, y, w, h = t["box"]
        for v in lines:
            fx, fy, fw, fh = v["box"]
            if min(fw, fh) <= 0 or not usable(v, fw*w, fh*h):
                continue
            if t["flip"]:
                fx = 1-fx-fw
            box = [x+fx*w, y+fy*h, fw*w, fh*h]
            edge = .004
            cut = (fx < edge and x > x0 or fx+fw > 1-edge and x+w < x0+w0
                   or fy < edge and y > y0 or fy+fh > 1-edge and y+h < y0+h0)
            out.append({"text": " ".join(v["text"].split()), "confidence": round(v["confidence"], 3), "box": box,
                        "tile": t["name"], "scale": t["scale"], "cut": cut, "korean": v["korean"]})
    return out


def like(a, b):
    return SequenceMatcher(None, plain(a["text"]), plain(b["text"]), autojunk=False).ratio()


def same_spot(a, b):
    (x, y, w, h), (u, v, p, q) = a["box"], b["box"]
    wide = min(x+w, u+p)-max(x, u)
    high = min(y+h, v+q)-max(y, v)
    if wide <= .5*min(w, p) or high <= .5*min(h, q):
        return False
    # Boxes around small print come out up to three times too tall, so equal text excuses a mismatch.
    return max(h, q) < 2.2*min(h, q) or max(h, q) < 4*min(h, q) and like(a, b) > .6


def joined(v, lines):
    """True when separate signs standing in a row were read as one line and also one by one."""
    x, _, w, _ = v["box"]
    end, text = x, ""
    for o in sorted(lines, key=lambda o: o["box"][0]):
        if o is v or o["cut"] or o["box"][2] > .8*w or not same_spot(o, v) or o["box"][0] < end-.02*w:
            continue
        end, text = o["box"][0]+o["box"][2], text+plain(o["text"])
    return SequenceMatcher(None, text, plain(v["text"]), autojunk=False).ratio() > .8


def merge(lines, least):
    """One entry per piece of text. Different readings of the same spot are kept beside the best one."""
    sure = [v for v in lines if v["confidence"] >= least]
    sure = [v for v in sure if not joined(v, sure)]
    # A piece cut off by the edge of its tile is dropped when a complete reading covers it.
    sure = [v for v in sure if not (v["cut"] and any(not o["cut"] and same_spot(v, o) for o in sure))]
    groups = []
    for v in sorted(sure, key=lambda v: -v["box"][2]):
        home = next((g for g in groups if same_spot(v, g[0])), None)
        home.append(v) if home else groups.append([v])
    out = []
    for g in groups:
        votes, wide = {}, max(v["box"][2] for v in g)
        for v in g:
            votes.setdefault(plain(v["text"]), []).append(v)

        def worth(key):
            rows = votes[key]
            top = max(v["confidence"] for v in rows)
            # Reading half of the line is not better than reading all of it.
            return (top+.15*(len({v["tile"] for v in rows})-1))*min(1, max(v["box"][2] for v in rows)/wide/.85), len(key)
        ranked = sorted(votes, key=worth, reverse=True)
        best = max(votes[ranked[0]], key=lambda v: (v["confidence"], -v["box"][3]))
        x, y, w, h = best["box"]
        height = min(w, h)
        whole = any(v["scale"] <= 1 and like(v, best) > .8 for v in g)
        rest = [max(votes[k], key=lambda v: v["confidence"])["text"] for k in ranked[1:] if k not in ranked[0]]
        out.append({"text": best["text"], "confidence": best["confidence"], "box": [round(n) for n in (x, y, w, h)],
                    "height_px": round(height), "from": sorted({v["tile"] for v in votes[ranked[0]]}),
                    "enlarged_only": not whole, "hint_only": not whole and height < SMALL,
                    "cut_off": best["cut"], "other_readings": rest[:4]})
    out.sort(key=lambda v: (round(v["box"][1]/max(20, v["height_px"])), v["box"][0]))
    # Spots where nothing was read with enough confidence.
    weak = []
    for v in sorted(lines, key=lambda v: (-v["confidence"], -v["box"][2])):
        if v["confidence"] < least and not any(same_spot(v, o) for o in sure+weak):
            weak.append(v)
    return out, [{"text": v["text"], "confidence": v["confidence"], "box": [round(n) for n in v["box"]]} for v in weak]


def amount(lines):
    """How much was read with confidence, for comparing the picture with its mirror image."""
    return round(sum(v["confidence"]*len(plain(v["text"])) for v in lines if not v["hint_only"]), 1)


def verdict(normal, flipped):
    if max(normal, flipped) < 6:
        return "读出的字太少，判断不了"
    if flipped > 1.8*normal:
        return "翻转后读出的字明显更多，照片可能是镜像"
    if normal > 1.8*flipped:
        return "原图读出的字明显更多，不像镜像"
    return "两边差不多，判断不了"


def read(a):
    if not a.image.is_file():
        raise ValueError(f"没有这个文件 {a.image}")
    if not (1 <= a.zoom <= 6 and 0 <= a.overlap <= .5 and 0 <= a.min_confidence <= 1 and (a.tile == 0 or a.tile >= 100)):
        raise ValueError("--zoom 范围 1–6，--overlap 范围 0–0.5，--min-confidence 范围 0–1，--tile 至少 100 或 0")
    began = time.time()
    reader = engine(a.engine, a.lang, a.download_korean)
    width, height = reader.size(a.image)
    area = a.box or [0, 0, width, height]
    if min(area[:2]) < 0 or min(area[2:]) < 1 or area[0]+area[2] > width or area[1]+area[3] > height:
        raise ValueError(f"--box 超出图片，图宽 {width}，图高 {height}")
    tiles = plan(width, height, area, a.tile, a.zoom, a.overlap)
    sides = [tiles]+([[dict(t, flip=True) for t in tiles]] if a.mirror else [])
    if sum(map(len, sides)) > a.max_tiles:
        raise ValueError(f"要读 {sum(map(len, sides))} 块，超过 --max-tiles {a.max_tiles}。可用 --box 只读一部分，或调大 --tile")
    results = [merge(place(s, reader.read(a.image, s), area), a.min_confidence) for s in sides]
    lines, weak = results[0]
    warnings = []
    if weak:
        warnings.append(f"另有 {len(weak)} 处把握低，放在 uncertain，多半有错字，裁出来看过再用")
    if "ko" in a.lang and isinstance(reader, Rapid) and not any(k for k, _ in reader.models):
        warnings.append("没有韩文模型，韩文没有读。可加 --download-korean")
    if any(v["hint_only"] for v in lines):
        warnings.append("hint_only 的字在原图里很小，放大后才读出来，只当线索，用 prepare.py 裁出来看过再信")
    out = {"image": a.image.name, "width": width, "height": height, "engine": reader.name, "languages": a.lang,
           "tiles": len(tiles), "zoom": a.zoom if a.tile else 1, "lines": lines, "uncertain": weak}
    if a.mirror:
        other = results[1][0]
        score = amount(lines), amount(other)
        out["mirror"] = {"original": score[0], "flipped": score[1], "verdict": verdict(*score), "flipped_lines": other}
    return dict(out, warnings=warnings, seconds=round(time.time()-began, 1))


def as_text(out):
    def rows(lines):
        for v in lines:
            mark = "（放大才读出，只当线索）" if v["hint_only"] else ""
            other = f"　或读作 {' / '.join(v['other_readings'])}" if v["other_readings"] else ""
            yield f"{v['confidence']:.2f}  {v['text']}{mark}{other}  位置 {' '.join(map(str, v['box']))}"
    text = list(rows(out["lines"])) or ["没有读出文字"]
    if "mirror" in out:
        text += ["", f"翻转后：{out['mirror']['verdict']}", *rows(out["mirror"]["flipped_lines"])]
    if out["uncertain"]:
        text += ["", "把握低，多半有错字："+"｜".join(v["text"] for v in out["uncertain"])]
    return "\n".join(text+out["warnings"])


def main():
    p = argparse.ArgumentParser(description=__doc__+" 位置为原图像素 X Y 宽 高，左上角起算，可直接交给 prepare.py --crop。")
    p.add_argument("image", type=Path)
    p.add_argument("--lang", nargs="+", choices=LANGS, default=list(LANGS), help="默认 zh ja en ko 全读。确定没有韩文时去掉 ko 会快一半")
    p.add_argument("--box", type=int, nargs=4, metavar=("X", "Y", "W", "H"), help="只读这一块")
    p.add_argument("--tile", type=int, default=1000, help="每块在原图上的边长，默认 1000，0 表示只读整图")
    p.add_argument("--zoom", type=float, default=2, help="分块放大倍数，默认 2")
    p.add_argument("--overlap", type=float, default=.2, help="相邻两块重叠的比例，默认 0.2")
    p.add_argument("--mirror", action="store_true", help="左右翻转后再读一遍，比较哪边读出的字多")
    p.add_argument("--min-confidence", type=float, default=.5, help="低于它的另放在 uncertain，默认 0.5")
    p.add_argument("--engine", choices=("auto", *ENGINES), default="auto", help="默认有什么用什么。macOS 自带 vision，装了 rapidocr 就两个一起读")
    p.add_argument("--download-korean", action="store_true", help="允许 RapidOCR 从 ModelScope 下载韩文模型")
    p.add_argument("--max-tiles", type=int, default=200, help="默认 200")
    p.add_argument("--format", choices=("json", "text"), default="json")
    a = p.parse_args()
    try:
        out = read(a)
        print(as_text(out) if a.format == "text" else json.dumps(out, ensure_ascii=False, indent=1, allow_nan=False))
    except (ValueError, OSError, subprocess.TimeoutExpired) as exc:
        p.error(str(exc))


if __name__ == "__main__":
    main()
