#!/usr/bin/env python3
"""在区域、线或水边批量比对山脊。保留各机位与高度的最佳相机参数，可断点续算。"""
import csv
import hashlib
import itertools
import json
import math
import sqlite3
import sys
import time
from dataclasses import asdict
from pathlib import Path

import geo
import horizon
import overpass
import sites
import terrain


class Template:
    """Vectorised equivalent of horizon.match_profile. FOV-major grid, same tie order."""

    def __init__(self, np, points, width, headings, fovs, angles, max_tilt):
        self.np = np
        self.headings, self.fovs = headings, fovs
        self.limit = math.tan(math.radians(max_tilt))
        x, self.y = np.asarray(points, dtype=float).T
        u = x-width/2
        self.mean = float(u.mean())
        self.centered = u-self.mean
        self.spread = float(self.centered @ self.centered)
        self.focal = np.array([geo.focal_px(width, f) for f in fovs])
        self.scale = np.hypot(self.focal[:, None], u)
        offset = np.degrees(np.arctan2(u, self.focal[:, None]))
        az = np.array(headings)[None, :, None]+offset[:, None, :]
        pos = (np.maximum(0, az-angles[0]) % 360)/(angles[1]-angles[0])
        self.index = np.minimum(pos.astype(np.int32), len(angles)-2)
        self.fraction = pos-self.index

    def fit(self, profile):
        np = self.np
        slopes = np.fromiter((p[0] for p in profile), dtype=float, count=len(profile))
        lo = slopes[self.index]
        rows = self.y+self.scale[:, None, :]*(lo+self.fraction*(slopes[self.index+1]-lo))
        tilt = np.einsum("ijk,k->ij", rows, self.centered)/self.spread
        np.clip(tilt, -self.limit, self.limit, out=tilt)
        mean = rows.mean(axis=2)
        rows -= mean[:, :, None]
        rows -= tilt[:, :, None]*self.centered
        squared = np.einsum("ijk,ijk->ij", rows, rows)
        i, j = divmod(int(squared.argmin()), len(self.headings))
        slope = float(tilt[i, j])
        return {"rmse_px": math.sqrt(float(squared[i, j])/len(self.y)),
                "heading_deg": self.headings[j], "fov_deg": self.fovs[i],
                "focal_px": float(self.focal[i]), "horizon_y": float(mean[i, j])-slope*self.mean,
                "horizon_slope": slope, "tilt_deg": math.degrees(math.atan(slope))}


def dumps(data):
    return json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def fingerprint(path):
    if path is None:
        return None
    info = path.stat()
    large = info.st_size > 128 << 20
    with path.open("rb") as data:
        digest = hashlib.sha256()
        # Huge local rasters need not be scanned just to resume a small window.
        if large:
            digest.update(data.read(1 << 20))
            data.seek(-(1 << 20), 2)
        for chunk in iter(lambda: data.read(1 << 20), b""):
            digest.update(chunk)
    return [info.st_size, info.st_mtime_ns if large else None, digest.hexdigest()]


def signature(args, points, engine):
    # Output, network availability and tile budgets may change on resume.
    keys = ("width", "heading", "fov", "max_tilt", "agl", "elevation", "min_km", "max_km",
            "step", "step_m", "refraction", "dem", "zoom", "bbox", "spacing_m", "offset_m",
            "water", "land", "near_water_m")
    config = {k: getattr(args, k) for k in keys}
    config.update(version=1, points=points, engine=engine)
    for name in ("sites", "features", "mask"):
        config[name] = fingerprint(getattr(args, name))
    if args.dem not in ("terrarium", *terrain.COP):
        config["local_dem"] = fingerprint(Path(args.dem))
    return hashlib.sha256(dumps(config).encode()).hexdigest()


class Results:
    """One transaction contains complete sites, their heights and the global best profile."""

    def __init__(self, path, key):
        if path and path.is_symlink():
            raise ValueError("--checkpoint 请使用普通文件")
        exists = path and path.exists()
        # An empty SQLite filename makes a temporary disk-backed database.
        self.db = sqlite3.connect(str(path) if path else "", timeout=0)
        try:
            self.db.execute("PRAGMA trusted_schema=OFF")
            if path:
                # Keep the write lock across batch commits. Concurrent scans
                # must not both append rows starting at the same site number.
                self.db.execute("PRAGMA locking_mode=EXCLUSIVE")
                try:
                    self.db.execute("BEGIN EXCLUSIVE")
                except sqlite3.OperationalError as exc:
                    raise ValueError(f"无法独占 --checkpoint，请检查文件权限或是否已有任务在使用。{exc}") from exc
            if exists:
                if not self.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='scan_state'").fetchone():
                    raise ValueError("--checkpoint 已存在，且不是本工具的断点，请换一个新文件")
                saved = self.db.execute("SELECT config, completed, best FROM scan_state").fetchone()
                if not saved or saved[0] != key:
                    raise ValueError("断点与输入数据、引擎或计算参数不匹配，请恢复原参数或换一个 --checkpoint")
                self.completed = saved[1]
                self.best = json.loads(saved[2]) if saved[2] else None
            else:
                self.db.executescript("""
                    CREATE TABLE scan_state (config TEXT, completed INTEGER, best TEXT);
                    CREATE TABLE results (rmse REAL, record TEXT);
                    CREATE INDEX by_error ON results(rmse);
                """)
                self.db.execute("INSERT INTO scan_state VALUES (?,0,NULL)", (key,))
                self.db.commit()
                self.completed, self.best = 0, None
        except BaseException:
            self.db.close()
            raise

    def append(self, site, rows):
        best = self.best
        for _, fit, profile in rows:
            if best is None or fit["rmse_px"] < best[0]["rmse_px"]:
                best = fit, profile
        self.db.executemany("INSERT INTO results VALUES (?,?)",
                            ((fit["rmse_px"], dumps(row)) for row, fit, _ in rows))
        if best is not self.best:
            self.db.execute("UPDATE scan_state SET best=?", (dumps(best),))
            self.best = best
        self.completed = site

    def commit(self):
        self.db.execute("UPDATE scan_state SET completed=?", (self.completed,))
        self.db.commit()

    def ranked(self, top, per_feature, separation):
        used, selected = set(), []
        emitted = 0
        for data, in self.db.execute("SELECT record FROM results ORDER BY rmse, rowid"):
            row = json.loads(data)
            if per_feature and row["source_id"] in used:
                continue
            site = row["lat"], row["lon"]
            if separation and any(geo.distance(site, s) < separation for s in selected):
                continue
            if per_feature:
                used.add(row["source_id"])
            if separation:
                selected.append(site)
            yield row
            emitted += 1
            if top and emitted >= top:
                break


def compute(args, dem, points, headings, fovs, angles, distances, np):
    if np is not None:
        rays = terrain.Rays(angles, distances, args.refraction)
        template = Template(np, points, args.width, headings, fovs, angles, args.max_tilt)

    def score(item, seq):
        pos = item.lat, item.lon
        ground = None if args.elevation else dem.sample(*pos)
        eyes = args.heights if ground is None else [ground+h for h in args.heights]
        if np is None:
            profiles = horizon.trace(dem, pos, eyes, angles, distances, args.refraction)
        else:
            profiles = rays.trace(dem, pos, eyes)
        for eye, profile in zip(eyes, profiles):
            if np is None:
                slope = horizon.interpolator(angles, profile)
                fit = horizon.match_profile(points, args.width, headings, fovs, slope, args.max_tilt)
            else:
                fit = template.fit(profile)
            row = dict(asdict(item), site_no=seq, elevation_m=round(eye, 3),
                       agl_m=None if ground is None else round(eye-ground, 3))
            row.update({key: round(v, 8) for key, v in fit.items()})
            row["heading_deg"] %= 360
            yield row, fit, profile
    return score


def output(args, results, points, fovs, angles, summary):
    rows = results.ranked(args.top, args.per_feature, args.separation_m)
    if args.format == "csv" and not args.svg:
        for n, row in enumerate(rows):
            if n == 0:
                writer = csv.DictWriter(sys.stdout, list(row), lineterminator="\n")
                writer.writeheader()
            writer.writerow(row)
        return
    ranking = list(rows)
    fit, profile = results.best
    slope = horizon.interpolator(angles, profile)
    report = horizon.fit_report(args, fit, slope, ranking, points, fovs, angles, profile)
    if args.format == "json":
        print(dumps(dict(report, **summary)))
    elif args.format == "csv":
        writer = csv.DictWriter(sys.stdout, list(ranking[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(ranking)
    else:
        features = []
        for rank, row in enumerate(ranking, 1):
            props = {k: v for k, v in row.items() if k not in ("lat", "lon") and v is not None}
            props.update(rank=rank, name=f'{rank} · {row["name"] or row["source_id"]} · {row["rmse_px"]:.2f} px')
            features.append(overpass.feature("Point", [row["lon"], row["lat"]], props))
        if args.format == "geojson":
            print(dumps({"type": "FeatureCollection", "features": features, **summary}))
        else:
            print(overpass.as_kml(features, "山脊候选", "DEM "+summary["dem"]["source"]))


def run(args):
    distances = horizon.setup(args)
    points, headings, fovs, angles = horizon.fit_inputs(args)
    if not 0 <= args.top <= 100000 or (args.top == 0 and (args.format != "csv" or args.svg or args.separation_m)):
        raise ValueError("--top 须在 1–100000，完整流式表可用 --top 0 --format csv，不加 --svg 或 --separation-m")
    if not 0 <= args.separation_m < math.inf or args.progress < 0:
        raise ValueError("--separation-m 和 --progress 应为非负数")
    if args.per_feature and not (args.features or args.sites):
        raise ValueError("--per-feature 用于带不同 source_id 的 --features 或 --sites")
    if (len(points)*len(headings)*len(fovs) > 2_000_000 or
            len(angles)*len(args.heights) > 1_000_000):
        raise ValueError("单个机位的拟合表过大，可稀疏取点、调大 --heading / --fov 步长或减少高度")
    def workload(count):
        return {"sites": count, "heights_per_site": len(args.heights), "photo_points": len(points),
                "rays_per_site": len(angles), "distances_per_ray": len(distances),
                "terrain_samples": len(angles)*len(distances)*count,
                "camera_trials": len(args.heights)*count*len(headings)*len(fovs)}

    if args.dry_run:
        count = sum(1 for _ in sites.candidates(args))
        print(dumps(workload(count)))
        return
    np = None
    if args.engine != "python":
        try:
            np = terrain.optional("numpy")
        except ValueError:
            if args.engine == "numpy":
                raise
    if np is None and args.dem != "terrarium":
        raise ValueError("GeoTIFF 和 Copernicus 需要 NumPy 与 Rasterio，可用 --engine numpy 或 --dem terrarium")
    engine = "numpy" if np is not None else "python"
    source = iter(sites.candidates(args))
    first = next(source)
    dem = horizon.open_dem(args)
    results = None
    try:
        key = signature(args, points, engine) if args.checkpoint else ""
        results = Results(args.checkpoint, key)
        score = compute(args, dem, points, headings, fovs, angles, distances, np)
        start = last = time.monotonic()
        reused = results.completed
        south, west, north, east = 90, 180, -90, -180
        for seq, site in enumerate(itertools.chain([first], source), 1):
            south, west = min(south, site.lat), min(west, site.lon)
            north, east = max(north, site.lat), max(east, site.lon)
            if seq <= reused:
                continue
            try:
                batch = list(score(site, seq))
            except KeyboardInterrupt:
                results.commit()
                raise
            except (ValueError, OSError) as exc:
                results.commit()
                raise ValueError(f"机位 {seq}（{site.source_id}）计算失败。{exc}") from exc
            results.append(seq, batch)
            now = time.monotonic()
            if seq % 64 == 0 or now-last >= 2:
                results.commit()
                last = now
            if args.progress and seq % args.progress == 0:
                print(f"已算 {seq} 处，复用 {reused} 处，本次 {now-start:.1f} 秒", file=sys.stderr)
        if seq < reused:
            raise ValueError("候选数量少于断点记录，无法复用")
        results.commit()
        summary = {**workload(seq), "reused_sites": reused, "fits": seq*len(args.heights),
                   "sample_bbox": [south, west, north, east], "engine": engine,
                   "elapsed_s": round(time.monotonic()-start, 4), "dem": horizon.dem_info(args, dem)}
        output(args, results, points, fovs, angles, summary)
    finally:
        if results:
            results.db.close()
        if hasattr(dem, "close"):
            dem.close()


def main():
    p = horizon.Parser(description=__doc__+" WGS84，先纬度后经度。仅请求所选高程，不上传照片。")
    p.set_defaults(cmd="scan")
    sites.add_args(p.add_argument_group("候选来源（也可用 sites.py 预览）"))
    horizon.add_fit_args(p.add_argument_group("山脊和相机"))
    horizon.add_trace_args(p.add_argument_group("地形"), scan=True)
    p.add_argument("--engine", choices=("auto", "numpy", "python"), default="auto",
                   help="默认有 NumPy 就用，否则纯 Python。大批量可用 NumPy 加速")
    p.add_argument("--dry-run", action="store_true", help="只统计采样量，不取高程、不读写断点")
    p.add_argument("--checkpoint", type=Path, help="新建或续算 SQLite 断点，保留所有机位与高度的最优拟合")
    p.add_argument("--progress", type=int, default=0, metavar="N", help="每 N 个机位向标准错误报告进度")
    p.add_argument("--top", type=int, default=20, help="返回前 N 项，默认 20。0 用于完整 CSV")
    p.add_argument("--per-feature", action="store_true", help="每个 source_id 只展示一项，用于对比不同线段或群组")
    p.add_argument("--separation-m", type=float, default=0, help="展示与更靠前的入选点相距至少多少米的候选")
    p.add_argument("--format", choices=("json", "csv", "geojson", "kml"), default="json",
                   help="默认 JSON 含首项逐点残差，其他格式导出排名")
    try:
        run(p.parse_args())
    except (ValueError, OSError, KeyError, TypeError, AttributeError, ArithmeticError, csv.Error, sqlite3.Error) as exc:
        p.error(str(exc))
    except KeyboardInterrupt:
        p.exit(130, "已中断。指定过 --checkpoint 时，原命令可复用已提交的批次。\n")


if __name__ == "__main__":
    main()
