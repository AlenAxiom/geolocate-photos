"""从星点拟合相机姿态，从地平线和铅垂线拟合天顶，二者合起来确定位置。"""
import math as m
from itertools import combinations
from typing import NamedTuple

import camera
import geo
from geo import cross, dot
from . import sky
from .sky import RAD, SEC, add, unit


def apply(rows, v):
    return tuple(dot(row, v) for row in rows)


def transpose(rows):
    return tuple(zip(*rows))


def align(a, b):
    """把正交基 a 旋转到 b。"""
    return tuple(apply(transpose(a), row) for row in transpose(b))


def triad(a, b):
    normal = unit(cross(a, b))
    return a, cross(normal, a), normal


def spin(v, w):
    """用与 (2, w) 成比例的四元数表示旋转，原点附近的 w 以弧度计。"""
    t = cross(w, v)
    return add(v, add(t, cross(w, t), .5), 4/(4+dot(w, w)))


class Frame:
    """画面向右、向下为正，相机三轴依次向右、向下、向前。"""
    def __init__(self, width, height, focal=None, fov=None, fov_range=None, cx=None, cy=None):
        if not (1 <= width <= 1.e7 and 1 <= height <= 1.e7):
            raise ValueError("图宽和图高须为正，单位像素")
        self.width, self.height = width, height
        self.cx = width/2 if cx is None else cx
        self.cy = height/2 if cy is None else cy
        if not (abs(self.cx) < 100*width and abs(self.cy) < 100*height):
            raise ValueError("请检查主点的像素坐标")
        if sum(x is not None for x in (focal, fov, fov_range)) > 1:
            raise ValueError("焦距、视场角、搜索范围只能选一项")
        if fov is not None:
            focal = geo.focal_px(width, fov)
        if focal is not None and not 1.e-4*width <= focal <= width*1.e5:
            raise ValueError("请输入合理的正焦距，单位像素")
        self.focal = focal
        lo, hi = fov_range or (1., 150.)
        if not .01 <= lo < hi <= 175:
            raise ValueError("视场角搜索范围须递增，在 0.01–175° 内")
        self.bounds = geo.focal_px(width, hi), geo.focal_px(width, lo)

    def points(self, points):
        xy = [tuple(map(float, pair)) for pair in points]
        if any(not (0 <= x <= self.width and 0 <= y <= self.height) for x, y in xy):
            raise ValueError("像素须在图内，左上为原点，x 向右、y 向下")
        return xy

    def offset(self, point, parity):
        return (point[0]-self.cx)*parity, point[1]-self.cy

    def ray(self, point, focal, parity):
        return unit((*self.offset(point, parity), focal))

    def pixel(self, v, focal, parity):
        if v[2] <= 1.e-8:
            return None
        return self.cx+parity*focal*v[0]/v[2], self.cy+focal*v[1]/v[2]

    def lens(self, f):
        return dict(focal_px=round(f, 5), fov_deg=round(2*m.degrees(m.atan2(self.width/2, f)), 6),
                    cx=self.cx, cy=self.cy)


def parities(mirror):
    if mirror not in ("auto", "yes", "no"):
        raise ValueError("镜像参数须为 auto、yes 或 no")
    return {"auto": (1, -1), "yes": (-1,), "no": (1,)}[mirror]


class Level:
    def __init__(self, frame, verticals, horizon, parity):
        def centered(points):
            return [frame.offset(p, parity) for p in frame.points(points)]
        self.lines = []
        for line in verticals:
            a, b = centered([line[:2], line[2:]])
            if m.dist(a, b) < 2:
                raise ValueError("每条竖直线需两个相隔至少 2 像素的端点")
            self.lines.append((a, b))
        self.horizon = centered(horizon)

    def constraints(self, f):
        # 竖线两端的视线张成包含天顶的平面，地平线视线则垂直于天顶。
        # 直接使用齐次条件，即使天顶的 z 分量为零也不用除它。
        return ([unit(cross((*a, f), (*b, f))) for a, b in self.lines]
                + [unit((*p, f)) for p in self.horizon])

    def initial(self, f, rays):
        normals = self.constraints(f)
        pairs = (cross(a, b) for a, b in combinations(normals, 2))
        p = max(pairs, key=lambda n: dot(n, n), default=(0., 0., 0.))
        if m.hypot(*p) < 1.e-8:
            return None
        z = unit(p)
        return z if sum(dot(z, r) for r in rays) >= 0 else tuple(-x for x in z)

    def residuals(self, z, f):
        # 每条约束除以它对测量像素的导数长度。两端都参与，短线的权重更小。
        x, y, w = z
        scale = max(m.hypot(x, y), 1.e-12)
        out = [(x*a+y*b+w*f)/scale for a, b in self.horizon]
        for (a, b), (c, d) in self.lines:
            u, v = f*x-w*a, f*y-w*b
            norm = m.hypot(u, v, f*x-w*c, f*y-w*d)
            out.append(((c-a)*v-(d-b)*u)/max(norm, 1.e-12))
        return out

    def fit(self, f, rays):
        z = self.initial(f, rays)
        if z is None:
            return None
        if len(self.lines)+len(self.horizon) == 2:
            return z
        a, b, _ = sky.basis(z)

        def model(q):
            v = unit(add(add(z, a, q[0]), b, q[1]))
            return self.residuals(v, f), v
        return camera.refine(model, (0., 0.), None)[1]

    def influence(self, z, f):
        """逐条去掉地面参照，估计天顶最多会偏多少。

        固定星空姿态和焦距，在天顶切平面上线性化。
        从两个法方程里逐条扣除对应的贡献。
        """
        rows = self.residuals(z, f)
        if len(rows) <= 2:
            return None
        h = 1.e-6
        def derivative(v):
            trial = self.residuals(unit(add(z, v, h)), f)
            return [(k-r)/h for k, r in zip(trial, rows)]
        dx, dy = map(derivative, sky.basis(z)[:2])
        aa, ab, bb = dot(dx, dx), dot(dx, dy), dot(dy, dy)
        ax, by = dot(dx, rows), dot(dy, rows)
        largest = None
        for i, (x, y, r) in enumerate(zip(dx, dy, rows)):
            horizon = i < len(self.horizon)
            item = dict(kind="horizon" if horizon else "vertical",
                        index=i+1 if horizon else i+1-len(self.horizon), shift_km=None)
            a, b, c = aa-x*x, ab-x*y, bb-y*y
            det = a*c-b*b
            if det <= 1.e-12*(a+c)**2:
                return item
            u, v = x*r-ax, y*r-by
            step = m.hypot(c*u-b*v, a*v-b*u)/det
            item["shift_km"] = round(m.atan(step)*geo.R/1000, 3)
            if largest is None or item["shift_km"] > largest["shift_km"]:
                largest = item
        return largest


def pair_focals(p, q, cosine, lo, hi):
    """Focal lengths at which two image points are as far apart as their stars. There can be two.

    Solves (t+p·q)² = cos²(t+|p|²)(t+|q|²) for t = f².
    """
    u, v, w, c2 = dot(p, p), dot(q, q), dot(p, q), cosine*cosine
    a, b, c = 1-c2, 2*w-c2*(u+v), w*w-c2*u*v
    disc = b*b-4*a*c
    if a <= 0 or disc < 0:
        return []
    k = -.5*(b+m.copysign(m.sqrt(disc), b))
    # Squaring lets in the supplementary angle, so check the sign.
    roots = {k/a, c/k} if k else set()
    return [m.sqrt(t) for t in sorted(roots) if lo*lo <= t <= hi*hi and (t+w)*cosine >= 0]


def seeds(frame, xy, bodies):
    """在对数焦距上找星对角距误差的局部极小值，同时保留可能的短焦解。"""
    if frame.focal:
        return [frame.focal]
    idx = sorted(range(len(xy)), key=lambda i: bodies[i].star is None)[:10]
    fixed = [i for i in idx if bodies[i].star]
    pairs = [(i, j, m.dist(bodies[i].vec, bodies[j].vec))
             for i, j in combinations(fixed if len(fixed) >= 2 else idx, 2)]

    if len(pairs) == 1:
        i, j, _ = pairs[0]
        roots = pair_focals(frame.offset(xy[i], 1), frame.offset(xy[j], 1), dot(bodies[i].vec, bodies[j].vec), *frame.bounds)
        if roots:
            return roots

    def cost(q):
        f = m.exp(q)
        rays = {i: frame.ray(xy[i], f, 1) for i in idx}
        return sum((m.dist(rays[i], rays[j])-d)**2 for i, j, d in pairs)

    lo, hi = map(m.log, frame.bounds)
    grid = [lo+(hi-lo)*i/48 for i in range(49)]
    scores = [cost(q) for q in grid]
    result = []
    for i, score in enumerate(scores):
        if (i and score > scores[i-1]) or (i < 48 and score > scores[i+1]):
            continue
        l, r = grid[max(0, i-1)], grid[min(i+1, 48)]
        for _ in range(17):
            a, b = (2*l+r)/3, (l+2*r)/3
            if cost(a) < cost(b):
                r = b
            else:
                l = a
        result.append(m.exp((l+r)/2))
    return result


class Solution(NamedTuple):
    residuals: list
    q: list
    f: float
    up: tuple
    rotation: tuple
    pixels: list
    heights: list
    level_errors: list

    @property
    def score(self):
        return dot(self.residuals, self.residuals)


def shift_lon(lst, epoch):
    return geo.delta(lst, epoch.gast)


def project(frame, rotation, vectors, f, parity):
    return [frame.pixel(apply(rotation, v), f, parity) for v in vectors]


def star_rows(bodies, xy, predicted, heights):
    out = []
    for body, (x, y), p, alt in zip(bodies, xy, predicted, heights):
        out.append(dict(body.label(), x_px=x, y_px=y, altitude_deg=round(alt, 6),
                        predicted_x_px=None if p is None else round(p[0], 5),
                        predicted_y_px=None if p is None else round(p[1], 5),
                        residual_px=None if p is None else round(m.dist((x, y), p), 5)))
    return out


def rmse(xy, pixels):
    if None in pixels:
        return None
    return round(camera.rms([m.dist(a, b) for a, b in zip(xy, pixels)]), 6)


class Field:
    def __init__(self, frame, epoch, marks, verticals, horizon, pressure, temperature):
        self.frame, self.epoch = frame, epoch
        self.xy = frame.points([(x, y) for _, x, y in marks])
        self.bodies = [epoch.body(name) for name, _, _ in marks]
        if not self.xy or len(set(self.bodies)) != len(self.xy) or len(set(self.xy)) != len(self.xy):
            raise ValueError("星名与星点须一一对应，不能重复")
        self.verticals, self.horizon = verticals, horizon
        sky.refraction(0, pressure, temperature)
        self.air = pressure, temperature
        self.motion = {}
        self.focals = seeds(frame, self.xy, self.bodies) if len(self.xy) >= 2 else [frame.focal]

    def allow_motion(self, seconds):
        from datetime import timedelta
        for sign in (-1, 1):
            other = sky.Epoch(self.epoch.time+timedelta(seconds=sign*seconds))
            for b in self.bodies:
                if not b.star:
                    arc = m.dist(b.vec, other.planet(b.name).vec)
                    self.motion[b.name] = max(self.motion.get(b.name, 0.), arc)

    def initial(self, rays):
        # 选一对分开的恒星初始化姿态，随后在像面上用全部观测拟合。
        def quality(pair):
            a, b = pair
            return int(bool(a.star))+int(bool(b.star)), m.hypot(*cross(a.vec, b.vec))
        a, b = max(combinations(self.bodies, 2), key=quality)
        r, s = (rays[self.bodies.index(k)] for k in (a, b))
        return align(triad(a.vec, b.vec), triad(r, s))

    def model(self, f0, parity, level, z0, rotation, star_sigma, line_sigma):
        e, n, _ = sky.basis(z0)
        norms = []
        for p, b in zip(self.xy, self.bodies):
            # 径向像素尺度，单位为像素每弧度。
            scale = f0+dot(self.frame.offset(p, 1), self.frame.offset(p, 1))/f0
            norms.append(m.hypot(star_sigma, scale*SEC*sky.MODEL_ERROR.get(b.name, .3),
                                 scale*self.motion.get(b.name, 0.)))

        def evaluate(q):
            f = f0 if self.frame.focal else m.exp(q[-1])
            axes = tuple(spin(v, q[:3]) for v in rotation)
            zenith = unit(add(add(z0, e, q[3]), n, q[4]))
            up = apply(transpose(axes), zenith)
            level_errors = level.residuals(zenith, f)
            obs = [sky.sight(b, up, *self.air) for b in self.bodies]
            pixels = project(self.frame, axes, [o[0] for o in obs], f, parity)
            errors = [err/line_sigma for err in level_errors]
            for p, v, scale in zip(self.xy, pixels, norms):
                if v is None:  # 落到镜头背面的代价要大于任何图内误差。
                    errors.extend([1.e10, 1.e10])
                else:
                    errors.extend([(p[0]-v[0])/scale, (p[1]-v[1])/scale])
            return Solution(errors, list(q), f, up, axes, pixels, [o[2] for o in obs], level_errors)
        return evaluate

    def fits(self, parity, star_sigma, line_sigma):
        level = Level(self.frame, self.verticals, self.horizon, parity)
        for f in self.focals:
            rays = [self.frame.ray(xy, f, parity) for xy in self.xy]
            z = level.initial(f, rays)
            if z is None:
                continue
            rotation = self.initial(rays)
            # 通常能用地平线上方的星确定天顶正负。若所有点都可能落在地平线上，保留两种符号。
            slack = max(.002, (star_sigma+line_sigma)*3/f)
            signs = (1, -1) if max(dot(r, z) for r in rays) < slack else (1,)
            for sign in signs:
                model = self.model(f, parity, level, tuple(sign*k for k in z), rotation, star_sigma, line_sigma)
                bounds, q = None, [0.]*5
                if not self.frame.focal:
                    bounds = tuple(map(m.log, self.frame.bounds))
                    q.append(m.log(f))
                try:
                    fit = camera.refine(model, q, bounds)
                except ValueError:  # 约束重合等情形会使法方程退化。
                    continue
                if None not in fit.pixels:
                    yield fit, model


def lon_interval(lon, half):
    if lon is None or half >= 180:
        return [-180., 180.]
    return [round(geo.delta(lon, half), 7), round(geo.delta(lon, -half), 7)]


def uncertainty(model, fit, lat, lon, star_sigma, line_sigma, time_error):
    """把像素噪声通过完整拟合传播，包括焦距的影响。
    天顶切平面协方差的最大特征值给出正态 90% 椭圆的外接半径。
    """
    q, up = fit.q, fit.up
    cols, east, north = [], [], []
    e, n, _ = sky.basis(up)
    for i in range(len(q)):
        h = 1.e-6
        p = q.copy()
        p[i] += h
        trial = model(p)
        cols.append([(x-y)/h for x, y in zip(trial.residuals, fit.residuals)])
        d = add(trial.up, up, -1)
        east.append(dot(e, d)/h)
        north.append(dot(n, d)/h)
    normal = [[dot(a, b) for b in cols] for a in cols]
    de, dn = camera.solve(normal, east), camera.solve(normal, north)
    a, b, c = max(0., dot(east, de)), dot(east, dn), max(0., dot(north, dn))
    var = (a+c+m.hypot(a-c, 2*b))/2
    dof = len(fit.residuals)-len(q)
    # 恰好够解时残差本应接近零。若焦距卡在边界，仍须标出明显冲突。
    scale = m.sqrt(max(1., fit.score/max(1, dof)))
    # 给本地垂线偏差和 UTC 代 UT1 的误差合计留出 30 角秒。
    radius = min(m.pi, m.sqrt(-2*m.log(.1)*var)*scale+30*SEC)
    half = m.degrees(radius)
    clock = min(180., sky.RATE*time_error/3600)
    if half+abs(lat) >= 90:
        spread = 180.
    else:
        spread = min(180., m.degrees(m.asin(m.sin(radius)/m.cos(lat*RAD)))+clock)
    f_sigma = None
    if len(q) == 6:
        f_sigma = fit.f*m.sqrt(max(0., camera.solve(normal, [0.]*5+[1.])[-1]))*scale
    # 经度变化沿纬圈移动，距离取两个端点之间的球面角距。
    drift = 2*m.asin(m.cos(lat*RAD)*m.sin(clock*RAD/2))
    return dict(star_sigma_px=star_sigma, line_sigma_px=line_sigma, time_error_s=time_error,
                clock_half_lon_deg=round(clock, 7), focal_sigma_px=None if f_sigma is None else round(f_sigma, 4),
                lat_range_deg=[round(max(-90., lat-half), 7), round(min(90., lat+half), 7)],
                lon_range_deg=lon_interval(lon, spread),
                radius90_km=round(min(m.pi, radius+drift)*geo.R/1000, 3) if lon is not None else None,
                angular_radius90_deg=round(half, 7), residual_scale=round(scale, 4))


def family(field, par, timed):
    """仅展示几何可能性，未作天文改正和像面精修。"""
    samples, extrema = [], []
    # 可见天体应高于当地地平线，给折射和量点留一点余量。
    # 即使没有地面参照，这也限制了可能的纬度。
    floor = -.02
    limit = m.degrees(m.acos(floor))
    dec = [sky.angles(s.vec)[1] for s in field.bodies]
    bounds = [max(-90., max(dec)-limit), min(90., min(dec)+limit)]
    unknown_scale = field.focals == [None]
    lo, hi = field.frame.bounds
    focals = [lo, m.sqrt(lo*hi), hi] if unknown_scale else field.focals
    for parity in par:
        level = Level(field.frame, field.verticals, field.horizon, parity)
        for f in focals:
            rays = [field.frame.ray(xy, f, parity) for xy in field.xy]
            if len(rays) == 1:
                z = level.fit(f, rays)
                if z is None:
                    continue
                # 已知一颗星的高度时，天顶落在围绕该星的小圆上。
                center = field.bodies[0].vec
                c = max(-1., min(1., dot(z, rays[0])))
                s = m.sqrt(1-c*c)
                a, b, _ = sky.basis(center)
                anchor = tuple(x*c for x in center)
            else:
                normals = level.constraints(f)
                if not normals or level.initial(f, rays) is not None:
                    continue
                # 只有一个地面约束时，天顶可以沿大圆移动。
                a, b, _ = sky.basis(normals[0])
                transform = transpose(field.initial(rays))
                a, b = apply(transform, a), apply(transform, b)
                anchor, s = (0., 0., 0.), 1.
            # 可见弧的纬度极值在天顶 z 分量的极值或可见边界上。
            # 显式检查这些角，避免短弧落在两个取样点之间。
            peak = m.atan2(b[2], a[2])
            angles = [peak, peak+m.pi]
            for star in field.bodies:
                x, y = s*dot(a, star.vec), s*dot(b, star.vec)
                norm, cut = m.hypot(x, y), floor-dot(anchor, star.vec)
                if 0 < norm and abs(cut) <= norm:
                    mid, span = m.atan2(y, x), m.acos(cut/norm)
                    angles.extend((mid-span, mid+span))
            for angle in angles+[k*RAD for k in range(0, 360, 10)]:
                up = add(add(anchor, a, s*m.cos(angle)), b, s*m.sin(angle))
                if any(dot(up, star.vec) < floor-1.e-10 for star in field.bodies):
                    continue
                lst, lat = sky.angles(up)
                extrema.append(lat)
                samples.append(dict(lat=round(lat, 2), lst_deg=round(lst, 2),
                                    lon=round(shift_lon(lst, field.epoch), 2) if timed else None,
                                    mirrored=parity < 0, focal_px=round(f, 2)))
    if extrema and not unknown_scale:
        bounds = [min(extrema), max(extrema)]
    return dict(lat_range_deg=[m.floor(bounds[0]*100)/100, m.ceil(bounds[1]*100)/100],
                lon_range_deg=[-180., 180.], examples=samples)


def epoch_for(time, date):
    from datetime import datetime, timezone
    if time is not None:
        if date is not None:
            raise ValueError("给了拍摄时刻就不需要另给日期")
        return sky.Epoch(time)
    instant = datetime(2025, 1, 1, 12, tzinfo=timezone.utc)
    if date is not None:
        instant = datetime(date.year, date.month, date.day, 12, tzinfo=timezone.utc)
    return sky.Epoch(instant)


def solve(frame, marks, verticals=(), horizon=(), time=None, date=None, mirror="auto",
          star_sigma=1., line_sigma=1., time_error=0., pressure=1010., temperature=10.):
    """用针孔相机照片估计位置。时间可空，填写时要带时区。误差单位为像素和秒。"""
    if not (0 < star_sigma < m.inf and 0 < line_sigma < m.inf and 0 <= time_error < m.inf):
        raise ValueError("星点与线端误差须为有限正数，时间误差须为非负的秒数")
    epoch = epoch_for(time, date)
    field = Field(frame, epoch, marks, verticals, horizon, pressure, temperature)
    moving = [b for b in field.bodies if not b.star]
    if not time and (moving or time_error):
        raise ValueError("月亮、行星和时间误差需要带时区的拍摄时刻")
    par = parities(mirror)
    warnings, fits, scores = [], [], {"normal": None, "flipped": None}
    output = dict(status="underdetermined", time=time.isoformat() if time else None,
                  epoch_utc=epoch.time.isoformat(), solutions=[], family=None,
                  mirror_rmse_px=scores, warnings=warnings)
    if not time:
        warnings.append("没有准确时间，只能给纬度。经度随格林尼治视恒星时变化，跨年要重新算岁差。")
        if date is None:
            warnings.append("未给日期，按 2025 年初星位近似。年份偏差会影响纬度。")
    if moving:
        warnings.append("月亮量圆心。行星用近似轨道，尤其木星与土星偏差较大，已降低权重。")
        if time_error:
            field.allow_motion(time_error)
    if len(marks) >= 2:
        for parity in par:
            for fit, model in field.fits(parity, star_sigma, line_sigma):
                name = "flipped" if parity < 0 else "normal"
                rms = rmse(field.xy, fit.pixels)
                if scores[name] is None or rms < scores[name]:
                    scores[name] = rms
                lst, lat = sky.angles(fit.up)
                lon = shift_lon(lst, epoch) if time and abs(lat) < 89.99999999 else None
                try:
                    errors = uncertainty(model, fit, lat, lon, star_sigma, line_sigma, time_error)
                except ValueError:
                    continue
                level = Level(frame, verticals, horizon, parity)
                errors["most_influential"] = level.influence(apply(fit.rotation, fit.up), fit.f)
                relation = dict(lst_deg=round(lst, 7) % 360, lon_deg="wrap180(lst_deg - GAST(UTC))",
                                deg_per_hour=round(-sky.RATE, 8))
                r = dict(lat=round(lat, 7), lon=round(lon, 7) if lon is not None else None, lon_model=relation,
                         mirrored=parity < 0, rmse_px=rms, level_rmse_px=round(camera.rms(fit.level_errors), 6),
                         stars=star_rows(field.bodies, field.xy, fit.pixels, fit.heights),
                         uncertainty=errors, **frame.lens(fit.f))
                fits.append((fit.score, r))
    if not fits:
        if len(marks) < 2:
            warnings.append("一颗星只给出天顶到它的角距，绕星的方向未定。")
        elif len(verticals) == 1 and not horizon:
            warnings.append("一条竖线只把天顶限制在一个平面内，还缺倾角。可再量另一处竖线或地平线。")
        elif len(verticals)+len(horizon) < 2:
            warnings.append("确定天顶至少需要两个独立约束，可量两处地平线点或两条分开的竖线。")
        else:
            warnings.append("参考线或星点的约束不独立，无法稳定求解。")
        warnings.append("这里只估几何范围，示例取自可能的圆弧。未计量点误差、折射和视差，不能当作定点。")
        output["family"] = family(field, par, time is not None)
        return output
    fits.sort(key=lambda pair: pair[0])
    solutions = output["solutions"]
    for score, row in fits:
        # 保留接近的解。只有两颗星时，镜像前后可能一样吻合。
        if score > fits[0][0]+9:
            break
        if any(r["mirrored"] == row["mirrored"] and abs(r["fov_deg"]-row["fov_deg"]) < .0001
               and abs(r["lat"]-row["lat"]) < .0001
               and abs(geo.delta(r["lon_model"]["lst_deg"], row["lon_model"]["lst_deg"])) < .0001
               for r in solutions):
            continue
        solutions.append(row)
    best = solutions[0]
    output["status"] = "ok" if best["lon"] is not None else "latitude_only"
    if time and best["lon"] is None:
        warnings.append("天顶几乎与天极重合，经度无法确定。")
    if len(solutions) > 1:
        output["status"] = "ambiguous"
        warnings.append("存在多解。可增加离原星群较远的星，或核对焦距和镜像。")
    elif best["mirrored"]:
        warnings.append("左右翻转后更吻合。" if mirror == "auto" else "已按镜像照片处理。")
    if len(marks) == 2:
        warnings.append("两颗星不能可靠区分镜像，即使零残差也缺少独立检验。")
    influence = best["uncertainty"]["most_influential"]
    if influence is None:
        warnings.append("地面参照刚好够解算，无法独立检查竖线倾斜或地平线偏移。")
    else:
        kind = "条竖线" if influence["kind"] == "vertical" else "个地平线点"
        label = f"第 {influence['index']} {kind}"
        if influence["shift_km"] is None:
            warnings.append(f"去掉{label}后天顶约束不足，请核实该参照。")
        elif influence["shift_km"] > best["uncertainty"]["angular_radius90_deg"]*RAD*geo.R/1000:
            warnings.append(f"去掉{label}可能造成很大偏移，请核实该参照。误差圈不含这种系统偏差。")
    if best["fov_deg"] > 80:
        warnings.append("广角边缘易受畸变影响，宜先校正镜头或选靠近中心的星。")
    if not frame.focal and min(abs(best["focal_px"]/b-1) for b in frame.bounds) < 1.e-5:
        warnings.append("焦距落在搜索边界，请核对搜索范围。")
    low = min(s["altitude_deg"] for s in best["stars"])
    if low < 10:
        warnings.append("低空折射受天气影响大，尽量用更高的星。" if pressure else "已关闭折射，低空星可能有较大偏差。")
    if low < -1 or best["uncertainty"]["residual_scale"] > 4:
        output["status"] = "inconsistent"
        warnings.append("星点在地平线下或残差显著过大，请核对星名、主点、地平线和镜头，勿采用此位置。")
    if best["uncertainty"]["angular_radius90_deg"] > 5:
        warnings.append("量点误差会大幅改变位置，线性误差估计也可能失效。")
    return output


def check(site, time, frame, marks, verticals=(), horizon=(), mirror="auto", pressure=1010., temperature=10.):
    """固定观测到的天顶和候选地点，只拟合绕天顶的旋转。"""
    epoch = sky.Epoch(time)
    field = Field(frame, epoch, marks, verticals, horizon, pressure, temperature)
    up = epoch.zenith(site)
    east, north, _ = sky.basis(up)
    obs = [sky.sight(b, up, *field.air) for b in field.bodies]
    vectors, heights = [o[0] for o in obs], [o[2] for o in obs]
    results = []
    if not frame.focal and len(marks) < 2:
        raise ValueError("未知焦距时请至少给出两颗星")
    for parity in parities(mirror):
        level = Level(frame, verticals, horizon, parity)
        focals = [frame.focal]
        if not frame.focal:
            focals = [fit.f for fit, _ in field.fits(parity, 1., 1.)]
        for f in focals:
            rays = [frame.ray(xy, f, parity) for xy in field.xy]
            z = level.fit(f, rays)
            if z is None:
                continue
            a, b, _ = sky.basis(z)
            # 用复数相关对齐水平投影，先把高度差的影响分开。
            turn = sum(complex(dot(a, ray), dot(b, ray))*complex(dot(east, v), -dot(north, v))
                       for ray, v in zip(rays, vectors))
            if abs(turn) < 1.e-12:
                continue

            def model(q):
                c, s = m.cos(q[0]), m.sin(q[0])
                x = tuple(c*u+s*v for u, v in zip(a, b))
                axes = align((east, north, up), (x, cross(z, x), z))
                pixels = project(frame, axes, vectors, f, parity)
                err = []
                for p, xy in zip(pixels, field.xy):
                    err.extend((p[0]-xy[0], p[1]-xy[1]) if p is not None else (1.e10, 1.e10))
                return err, pixels
            q = [m.atan2(turn.imag, turn.real)]
            try:
                pixels = camera.refine(model, q, None)[1]
            except ValueError:
                pixels = model(q)[1]
            results.append(dict(**frame.lens(f), mirrored=parity < 0, rmse_px=rmse(field.xy, pixels),
                                stars=star_rows(field.bodies, field.xy, pixels, heights)))
    if not results:
        raise ValueError("无法固定天顶，请给出两条分开的竖线或两个相距较远的地平线点")
    results.sort(key=lambda r: (r["rmse_px"] is None, r["rmse_px"]))
    warnings = []
    if min(heights) < 0:
        warnings.append("此地有标注的星在地平线以下。")
    if results[0]["rmse_px"] is None:
        warnings.append("部分星位于镜头背面，没有正向投影。")
    elif mirror == "auto" and results[0]["mirrored"]:
        ordinary = [r["rmse_px"] for r in results if not r["mirrored"] and r["rmse_px"] is not None]
        if ordinary and min(ordinary) > results[0]["rmse_px"]+1.:
            warnings.append("左右翻转后更吻合。")
    return dict(geo.coords(site), time=time.isoformat(), solutions=results, warnings=warnings)
