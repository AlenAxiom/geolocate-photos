#!/usr/bin/env python3
"""按拍摄日期批量查许多地点的逐小时天气，用条件筛掉不相符的。只用标准库，只发送坐标和日期。"""
import argparse
import csv
import hashlib
import io
import json
import os
import re
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from http.client import HTTPException
from pathlib import Path

from sites import bbox_ok, csv_sites, grid, inside
from sun import parse_time

ARCHIVE = "https://archive-api.open-meteo.com/v1/archive"
CREDIT = "Weather data by Open-Meteo.com, CC BY 4.0, https://open-meteo.com/"
HOURLY = ("temperature_2m", "snowfall", "snow_depth", "rain", "cloud_cover", "wind_speed_10m", "sunshine_duration")
BATCH = 50
# name: (source column, summary, factor, digits, description)
METRICS = {
    "temp_min": ("temperature_2m", min, 1, 1, "最低气温 °C"),
    "temp_max": ("temperature_2m", max, 1, 1, "最高气温 °C"),
    "snow_cm": ("snowfall", sum, 1, 2, "新增降雪 厘米"),
    "snow_hours": ("snowfall", lambda v: sum(x > 0 for x in v), 1, 0, "有降雪的小时数"),
    "depth_cm": ("snow_depth", max, 100, 1, "最大积雪深度 厘米"),
    "rain_mm": ("rain", sum, 1, 1, "降雨 毫米"),
    "rain_hours": ("rain", lambda v: sum(x > 0 for x in v), 1, 0, "有降雨的小时数"),
    "cloud_min": ("cloud_cover", min, 1, 0, "最低总云量 %"),
    "cloud_mean": ("cloud_cover", lambda v: sum(v)/len(v), 1, 0, "平均总云量 %"),
    "wind_max": ("wind_speed_10m", max, 1, 1, "10 米最大风速 km/h"),
    "sun_min": ("sunshine_duration", sum, 1/60, 0, "日照 分钟"),
}
CONDITION = re.compile(r"\s*([a-z_]+)\s*(>=|<=|>|<)\s*(-?\d+(?:\.\d+)?)\s*")
TESTS = {">=": lambda a, b: a >= b, "<=": lambda a, b: a <= b, ">": lambda a, b: a > b, "<": lambda a, b: a < b}


def condition(text):
    found = CONDITION.fullmatch(text)
    if not found or found[1] not in METRICS:
        raise argparse.ArgumentTypeError(f"条件写成 指标>=数值，指标可用 {'、'.join(METRICS)}")
    return found[1], found[2], float(found[3])


def geonames(path, country, population, bbox):
    """Settlements from a GeoNames cities file, under a Chinese name when there is one."""
    with path.open(encoding="utf-8") as f:
        for row in csv.reader(f, delimiter="\t", quoting=csv.QUOTE_NONE):
            if len(row) < 15 or country and row[8] != country or int(row[14] or 0) < population:
                continue
            lat, lon = float(row[4]), float(row[5])
            if inside(lat, lon, bbox):
                han = [n for n in row[3].split(",") if re.fullmatch("[\u4e00-\u9fff]{2,12}", n)]
                yield han[0] if han else row[1], lat, lon


def places(a):
    box = bbox_ok(a.bbox) if a.bbox else None
    if a.places:
        rows = [(s.name or f"{s.lat},{s.lon}", s.lat, s.lon) for s in csv_sites(a.places) if inside(s.lat, s.lon, box)]
    elif a.geonames:
        rows = list(geonames(a.geonames, a.country, a.population, box))
    else:
        if not box or not 5 <= a.grid <= 500:
            raise ValueError("--grid 要和 --bbox 同用，间距 5–500 公里")
        rows = [(f"{s.lat:.2f},{s.lon:.2f}", s.lat, s.lon) for s in grid(box, a.grid*1000)]
    if not rows:
        raise ValueError("没有符合范围的地点")
    if len(rows) > a.max_places:
        raise ValueError(f"共 {len(rows)} 个地点，超过 --max-places {a.max_places}。免费接口按地点计次，先缩小范围")
    return rows


def ask(rows, start, end, a):
    params = {"latitude": ",".join(f"{r[1]:.4f}" for r in rows), "longitude": ",".join(f"{r[2]:.4f}" for r in rows),
              "start_date": start, "end_date": end, "hourly": ",".join(HOURLY), "timezone": "GMT"}
    url = ARCHIVE+"?"+urllib.parse.urlencode(params, safe=",")
    path = a.cache/(hashlib.sha256(url.encode()).hexdigest()[:24]+".json")
    if path.is_file():
        return json.loads(path.read_text(encoding="utf-8"))
    if a.offline:
        raise ValueError("--offline 缺少这批地点的缓存")
    for attempt in range(3):
        try:
            with urllib.request.urlopen(url, timeout=a.timeout) as r:
                data = json.loads(r.read())
            data = data if isinstance(data, list) else [data]
            if (datetime.now(timezone.utc).date()-end).days > 10:  # Recent days are still being revised.
                a.cache.mkdir(parents=True, exist_ok=True)
                tmp = path.with_suffix(f".{os.getpid()}.tmp")
                tmp.write_text(json.dumps(data), encoding="utf-8")
                tmp.replace(path)
            return data
        except urllib.error.HTTPError as exc:
            reason = exc.read(400).decode("utf-8", "replace")
            if exc.code == 429 and attempt < 2 and "inute" in reason:
                print("到达每分钟限额，等 60 秒", file=sys.stderr)
                time.sleep(60)
                continue
            raise ValueError(f"Open-Meteo HTTP {exc.code}。{reason}") from exc
        except (OSError, ValueError, HTTPException) as exc:
            if attempt == 2:
                raise ValueError(f"Open-Meteo 请求失败，{exc}") from exc
            time.sleep(2)


def summarize(block, begin, end):
    """Hourly sums in this source cover the hour before the stamp."""
    hourly = block["hourly"]
    stamps = [datetime.fromisoformat(t).replace(tzinfo=timezone.utc) for t in hourly["time"]]
    out = {}
    for name, (column, how, factor, digits, _) in METRICS.items():
        running = column in ("snowfall", "rain", "sunshine_duration")
        values = [v for t, v in zip(stamps, hourly[column])
                  if v is not None and (begin < t <= end if running and begin < end else begin <= t <= end)]
        out[name] = round(how(values)*factor, digits) if values else None
        if digits == 0 and values:
            out[name] = int(out[name])
    return out


def run(a):
    lo, hi = a.hours
    if not 0 <= lo <= hi <= 24:
        raise ValueError("--hours 为当地时刻，0–24，开始不晚于结束")
    midnight = parse_time(f"{date.fromisoformat(a.date)}T00:00{a.utc_offset}")
    begin, end = midnight+timedelta(hours=lo), midnight+timedelta(hours=hi)
    first, last = begin.astimezone(timezone.utc).date(), end.astimezone(timezone.utc).date()
    if last > datetime.now(timezone.utc).date():
        raise ValueError("只能查已经过去的日期")
    rows = places(a)
    if a.save and a.save.exists():
        raise ValueError(f"输出文件已存在 {a.save}")
    parts = [rows[k:k+BATCH] for k in range(0, len(rows), BATCH)]
    with ThreadPoolExecutor(3) as pool:
        blocks = [b for got in pool.map(lambda part: ask(part, first, last, a), parts) for b in got]
    if len(blocks) != len(rows):
        raise ValueError("返回的地点数不符，请重试")
    table = [dict({"name": r[0], "lat": round(r[1], 5), "lon": round(r[2], 5)}, **summarize(b, begin, end))
             for r, b in zip(rows, blocks)]
    empty = [r["name"] for r in table if r["temp_min"] is None]
    if len(empty) == len(table):
        raise ValueError("这一天还没有数据，历史接口通常晚几天")
    # Missing readings are kept, since absence of data is not evidence.
    good = [r for r in table if all(r[m] is None or TESTS[op](r[m], v) for m, op, v in a.where)]
    if a.sort:
        good.sort(key=lambda r: (r[a.sort] is None, -(r[a.sort] or 0) if not a.ascending else r[a.sort] or 0))
    if a.save:
        text = io.StringIO()
        w = csv.DictWriter(text, ("name", "lat", "lon", *METRICS), lineterminator="\n")
        w.writeheader()
        w.writerows(good)
        with a.save.open("x", encoding="utf-8") as f:
            f.write(text.getvalue())
    shown = good[:a.top]
    return {"window": [begin.isoformat(), end.isoformat()], "checked": len(table), "kept": len(good),
            "no_data": empty, "shown": len(shown), "places": shown, "source": CREDIT,
            "note": "网格估算值，不是测站实况，同城山上山下也会不同。条件放宽一些，用来排先后。"}


def main():
    p = argparse.ArgumentParser(description=__doc__, epilog="指标："+"；".join(f"{k} {v[4]}" for k, v in METRICS.items()))
    p.add_argument("--date", required=True, help="当地日期 YYYY-MM-DD")
    p.add_argument("--hours", type=float, nargs=2, default=[8, 18], metavar=("从", "到"), help="当地时刻，默认 8 18")
    p.add_argument("--utc-offset", default="+08:00", help="当地 UTC 偏移，默认 +08:00")
    source = p.add_mutually_exclusive_group(required=True)
    source.add_argument("--places", type=Path, help="带 lat,lon 表头的 CSV，可另有 name")
    source.add_argument("--geonames", type=Path, help="GeoNames 的 cities5000.txt 之类")
    source.add_argument("--grid", type=float, metavar="KM", help="在 --bbox 内按间距布点")
    p.add_argument("--country", help="--geonames 的国家代码，如 CN")
    p.add_argument("--population", type=int, default=0, help="--geonames 的最少人口")
    p.add_argument("--bbox", type=float, nargs=4, metavar=("S", "W", "N", "E"))
    p.add_argument("--where", type=condition, action="append", default=[], metavar="条件",
                   help="如 'snow_cm>=1'，可重复，须同时满足。没有数据的地点会留下")
    p.add_argument("--sort", choices=list(METRICS), help="按某项从大到小排")
    p.add_argument("--ascending", action="store_true", help="改成从小到大")
    p.add_argument("--top", type=int, default=40, help="屏幕最多显示几行，默认 40")
    p.add_argument("--save", type=Path, help="把留下的地点全部存成 CSV，可直接给 layout.py fetch --places")
    p.add_argument("--max-places", type=int, default=600, help="地点上限，默认 600")
    p.add_argument("--timeout", type=float, default=60)
    p.add_argument("--cache", type=Path, default=Path(tempfile.gettempdir())/"geolocate-weather")
    p.add_argument("--offline", action="store_true", help="只用缓存")
    a = p.parse_args()
    try:
        print(json.dumps(run(a), ensure_ascii=False, indent=1))
    except (ValueError, OSError, KeyError, TypeError) as exc:
        p.error(str(exc))


if __name__ == "__main__":
    main()
