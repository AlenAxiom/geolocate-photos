"""盲认星。用两个点的角距找种子，用其余点排除巧合，再在像面上拟合。"""
import math as m
from itertools import combinations, islice, product

import camera
from terrain import optional
from . import sky, fit


class Neighbors:
    """在单位球上分格，查询同格和相邻格的星。"""
    def __init__(self, np, vectors, radius):
        self.np, self.v = np, vectors
        self.factor = min(85, max(5, int(1/radius)))
        n = self.size = 2*self.factor+5
        cells = self.keys(vectors)
        offsets = np.array([x*n*n+y*n+z for x, y, z in product((-1, 0, 1), repeat=3)])
        keys = (cells[:, None]+offsets).ravel()
        order = keys.argsort()
        self.keys_sorted = keys[order]
        self.ids = order//len(offsets)
        self.occupied = np.zeros(n**3, dtype=bool)
        self.occupied[keys] = True

    def keys(self, xyz):
        p = ((self.np.clip(xyz, -1., 1.)+1)*self.factor).astype(self.np.int32)+2
        return (p[:, 0]*self.size+p[:, 1])*self.size+p[:, 2]

    def nearest(self, predicted, radius):
        np = self.np
        at = self.keys(predicted)
        idx = np.flatnonzero(self.occupied[at])
        winners = np.full(len(at), -1, dtype=np.int32)
        distances = np.zeros(len(at))
        if len(idx):
            left = np.searchsorted(self.keys_sorted, at[idx])
            count = np.searchsorted(self.keys_sorted, at[idx], side="right")-left
            rows = np.repeat(idx, count)
            star = self.ids[np.repeat(left-count.cumsum()+count, count)+np.arange(len(rows))]
            d = predicted[rows]-self.v[star]
            d2 = np.einsum("ij,ij->i", d, d)
            ok = d2 <= radius[rows]**2
            rows, star, d2 = rows[ok], star[ok], d2[ok]
            if len(rows):
                # 同一格里有多颗星时，先保留最近的一颗。
                order = np.lexsort((d2, rows))
                best = order[np.r_[True, rows[order[1:]] != rows[order[:-1]]]]
                winners[rows[best]], distances[rows[best]] = star[best], d2[best]
        return winners, distances


def baselines(xy, count):
    """优先选距离较远、互不重合的点对，一个假点最多污染其中一对。"""
    pairs = sorted(combinations(range(len(xy)), 2), key=lambda p: -m.dist(xy[p[0]], xy[p[1]]))
    used = set()
    for a, b in pairs:
        if not ({a, b} & used):
            yield a, b
            used.update((a, b))
            if len(used) >= 2*count:
                break


def anchors(np, frame, a, b, vectors, tol):
    """由星对间距反求焦距，平方后得到关于 f² 的二次方程。
    保留两个可能的正根，再检查原点积的符号。
    """
    u, v, w = a@a, b@b, a@b
    ii, jj = np.triu_indices(len(vectors), 1)
    c = np.clip(np.einsum("ij,ij->i", vectors[ii], vectors[jj]), -1., 1.)
    if frame.focal is not None:
        f = frame.focal
        angle = m.acos(max(-1., min(1., (w+f*f)/m.sqrt((u+f*f)*(v+f*f)))))
        keep = abs(np.arccos(c)-angle) < 2.5*tol/f+.001
        yield ii[keep], jj[keep], np.full(keep.sum(), float(f))
        return
    lo, hi = frame.bounds
    c2 = c*c
    a2, b2, c0 = 1-c2, 2*w-c2*(u+v), w*w-c2*u*v
    disc = b2*b2-4*a2*c0
    sqrt = np.sqrt(np.maximum(0., disc))
    for sign in (1., -1.):
        roots = (-b2+sign*sqrt)/(2*a2)
        ok = (disc >= 0) & (roots >= lo*lo) & (roots <= hi*hi) & ((w+roots)*c >= 0)
        yield ii[ok], jj[ok], np.sqrt(roots[ok])


def hypotheses(np, frame, xy, vectors, near, a, b, par, tol, missing):
    """用第三点与两锚点的夹角余弦、带符号混合积预测星位。
    交换锚点顺序和相机手性，覆盖原图与左右翻转。
    """
    u, v = xy[a], xy[b]
    rest = sorted((i for i in range(len(xy)) if i not in (a, b)),
                  key=lambda i: -min(m.dist(xy[i], u), m.dist(xy[i], v)))
    for left, right, f in anchors(np, frame, u, v, vectors, tol):
        for start in range(0, len(f), 50000):
            part = slice(start, start+50000)
            first, second = vectors[left[part]], vectors[right[part]]
            f0 = f[part]
            f2 = f0*f0
            du, dv = np.sqrt(f2+u@u), np.sqrt(f2+v@v)
            ci = (u@v+f2)/(du*dv)
            si = np.sqrt(np.maximum(1.e-18, 1-ci*ci))
            cw = np.einsum("ij,ij->i", first, second)
            sw = np.sqrt(np.maximum(1.e-18, 1-cw*cw))
            normal = np.cross(first, second)
            for flip, parity in product((False, True), par):
                indices = np.arange(len(f0))
                i, j = (right[part], left[part]) if flip else (left[part], right[part])
                miss = np.zeros(len(indices), dtype=int)
                cost = np.zeros(len(indices))
                ids = {a: i, b: j}
                for k in rest:
                    w = xy[k]
                    dw = np.sqrt(f2[indices]+w@w)
                    x = (u@w+f2[indices])/(du[indices]*dw)
                    y = (v@w+f2[indices])/(dv[indices]*dw)
                    det = (v[0]-u[0])*(w[1]-u[1])-(w[0]-u[0])*(v[1]-u[1])
                    z = det*f0[indices]/(du[indices]*dv[indices]*dw)
                    # 在星 i、星 j 及它们的叉积构成的基底中展开新视线。
                    h = 1/(si[indices]*sw[indices])
                    q = (y-x*ci[indices])*h
                    p = x-q*cw[indices]
                    if flip:
                        p, q, z = q, p, -z
                    predicted = (p[:, None]*first[indices]+q[:, None]*second[indices]
                                 + (parity*z*h)[:, None]*normal[indices])
                    radius = 3*tol/f0[indices]+.001
                    who, error = near.nearest(predicted, radius)
                    for used in ids.values():
                        who[who == used] = -1
                    ids[k] = who
                    miss += who < 0
                    cost += np.where(who < 0, 0., error*f2[indices])
                    keep = miss <= missing
                    indices, miss, cost = indices[keep], miss[keep], cost[keep]
                    if not len(indices):
                        break
                    ids = {key: val[keep] for key, val in ids.items()}
                if len(indices):
                    for pos in np.lexsort((cost, miss))[:40]:
                        yield (int(miss[pos]), float(cost[pos]), tuple(int(ids[k][pos]) for k in range(len(xy))),
                               parity, float(f0[indices[pos]]), a, b)


def refine(frame, points, bodies, seed, tolerance):
    missing, _, ids, parity, f0, a, b = seed
    stars = [bodies[i] for i in ids if i >= 0]
    xy = [p for p, i in zip(points, ids) if i >= 0]
    source = fit.triad(bodies[ids[a]].vec, bodies[ids[b]].vec)
    target = fit.triad(frame.ray(points[a], f0, parity), frame.ray(points[b], f0, parity))
    axes = fit.align(source, target)

    def model(q, vectors=None):
        f = frame.focal or m.exp(q[-1])
        rot = tuple(fit.spin(v, q[:3]) for v in axes)
        pixels = fit.project(frame, rot, vectors or [b.vec for b in stars], f, parity)
        if None in pixels:
            return [1.e10]*(2*len(stars)), f, pixels, q, rot
        return [c-d for p, r in zip(pixels, xy) for c, d in zip(p, r)], f, pixels, q, rot
    q, bounds = [0., 0., 0.], None
    if not frame.focal:
        bounds = tuple(map(m.log, frame.bounds))
        q.append(m.log(f0))
    _, f, pixels, params, rot = camera.refine(model, q, bounds)
    if None in pixels:
        return None
    bent = False
    worst = max(m.dist(p, r) for p, r in zip(pixels, xy))
    # 折射在窄视场里也可能造成数像素的相对形变。
    # 星点足够多时试几个可能的地平线方向，只用于认星。
    # 定位时仍须提供独立测得的地面参照。
    if len(stars) >= (4 if frame.focal else 5) and tolerance < worst < 3*tolerance+.004*f:
        inverse = fit.transpose(rot)
        rays = [frame.offset(p, parity) for p in xy]
        for angle in range(0, 360, 45):
            x, y = m.sin(angle*sky.RAD), -m.cos(angle*sky.RAD)
            z = max(-(x*i+y*j)/f for i, j in rays)+.10
            up = fit.apply(inverse, sky.unit((x, y, z)))
            corrected = [sky.sight(star, up)[0] for star in stars]
            _, f1, trial, _, _ = camera.refine(lambda v: model(v, corrected), params, bounds)
            if None not in trial:
                error = max(m.dist(p, r) for p, r in zip(trial, xy))
                if error < worst:
                    worst, f, pixels, bent = error, f1, trial, True
    rows = fit.star_rows(stars, xy, pixels, [0]*len(xy))
    for row in rows:
        del row["altitude_deg"]
    return dict(**frame.lens(f), mirrored=parity < 0, rmse_px=fit.rmse(xy, pixels), matched=len(rows),
                refraction_trial=bent,
                unmatched=[list(p) for p, i in zip(points, ids) if i < 0], stars=rows)


def alternatives(np, vectors, seed, focal, tolerance):
    """带噪声的锚点可能让最近邻盖过伴星。对相邻目标单独重试。"""
    miss, cost, ids, parity, _, a, b = seed
    limit = (2*tolerance/focal+.0002)**2
    for k, index in enumerate(ids):
        if index < 0:
            continue
        delta = vectors-vectors[index]
        square = np.einsum("ij,ij->i", delta, delta)
        candidates = np.flatnonzero(square <= limit)
        for j in candidates[square[candidates].argsort()]:
            if j not in ids:
                yield miss, cost, ids[:k]+(int(j),)+ids[k+1:], parity, focal, a, b


def coincidences(n, dots, hits, fixed, focal, tolerance, baselines, parities):
    """粗估巧合组合的预期数量，只用来降低把握。

    假设天球均匀，每个额外点落在一颗星附近的球冠面积占比至多为 (tol/f)²/4。
    已知焦距时按夹角限制点对，未知时计入两个焦距根。
    同时计入可能的漏点组合。
    """
    angle = tolerance/focal
    pairs = n*(n-1)*baselines*parities*(min(1., 2.5*angle+.001) if fixed else 2)
    return pairs*m.comb(dots-2, hits-2)*min(1., n*angle*angle/4)**(hits-2)


def distinct(rows, tolerance):
    """靠得太近的星（如昴星团）难以充当独立检查，按连通组计数。"""
    points = [(s["x_px"], s["y_px"]) for s in rows]
    groups = list(range(len(points)))
    for i, j in combinations(range(len(points)), 2):
        if groups[i] != groups[j] and m.dist(points[i], points[j]) < 4*tolerance:
            groups = [groups[i] if group == groups[j] else group for group in groups]
    return len(set(groups))


def identify(frame, points, time=None, date=None, mirror="auto", tolerance=3., missing=0,
             mag=4.5, top=5):
    """把亮点匹配到本地星表，不依赖地点或时刻。"""
    np = optional("numpy")
    if not (3 <= len(points) <= 60 and 0 <= missing <= min(5, len(points)-3, len(points)//2-1)):
        raise ValueError("认星需要 3–60 个亮点。可漏 0–5 个，扣除后需至少三点，且要有足够独立的点对")
    if not (.1 <= tolerance <= 30 and -1 <= mag <= 4.5 and 1 <= top <= 30):
        raise ValueError("容差须为 0.1–30 像素，星等上限 −1 至 4.5，候选数 1–30")
    points = frame.points(points)
    if len(set(points)) != len(points):
        raise ValueError("亮点不能重复")
    epoch = fit.epoch_for(time, date)
    bodies = [epoch.star(s) for s in sky.catalog() if s.mag <= mag]
    par = fit.parities(mirror)
    out = dict(status="unmatched", confidence="无", candidates=[], warnings=[])
    if time is None and date is None:
        out["warnings"].append("未给拍摄日期，按 2025 年初星位匹配。")
    if len(bodies) < len(points)-missing:
        out["warnings"].append("所选星等内没有足够多的星。")
        return out
    vectors = np.asarray([s.vec for s in bodies])
    xy = np.array([frame.offset(p, 1) for p in points])
    fmin = frame.focal or frame.bounds[0]
    near = Neighbors(np, vectors, 3*tolerance/fmin+.001)
    raw = []
    for a, b in baselines(xy, missing+1):
        if m.dist(xy[a], xy[b]) <= 3*tolerance:
            continue
        raw.extend(hypotheses(np, frame, xy, vectors, near, a, b, par, tolerance, missing))
    seen, found, nearby = set(), [], []
    # 为看似合理的匹配预留伴星复核次数。
    for followup in (False, True):
        for seed in (nearby if followup else sorted(raw)):
            label = seed[2:4]
            if label in seen:
                continue
            if len(seen) >= (100 if followup else 60):
                out["warnings"].append("候选太多，只精修了靠前的组合。可多量几颗星或缩小视场范围。")
                break
            seen.add(label)
            try:
                row = refine(frame, points, bodies, seed, tolerance)
            except ValueError:
                continue
            if not row:
                continue
            worst = max(s["residual_px"] for s in row["stars"])
            if not followup and worst <= 2*tolerance and len(nearby) < 200:
                extra = alternatives(np, vectors, seed, row["focal_px"], tolerance)
                nearby.extend(islice(extra, 200-len(nearby)))
            if worst <= tolerance:
                found.append(row)
    if not found:
        out["warnings"].append("没有可靠匹配。检查假亮点、视场范围和镜头畸变，暗星或行星可能不在表内。")
        return out
    found.sort(key=lambda r: (-r["matched"], r["rmse_px"]))
    out["candidates"] = found[:top]
    first = found[0]
    gap = (len(found) == 1 or first["matched"] > found[1]["matched"]
           or found[1]["rmse_px"] > max(first["rmse_px"]*2, first["rmse_px"]+tolerance/3))
    minimum = 4 if frame.focal else 5
    separate = distinct(first["stars"], tolerance)
    chance = coincidences(len(bodies), len(points), max(2, separate), frame.focal is not None,
                          first["focal_px"], tolerance, missing+1, len(par))
    if first["refraction_trial"]:
        chance *= 9  # 原始拟合之外还试了八个方向。
    if separate < first["matched"]:
        out["warnings"].append("有些亮点挨得很近，估计把握时按一组算。请补充相距较远的星。")
    if chance > .05:
        out["warnings"].append("按星表密度和搜索范围估计，容差内容易巧合。可补星点或减小容差。")
    if not gap or separate < minimum or chance > .05:
        out.update(status="ambiguous", confidence="低")
        out["warnings"].append("现有星点不能可靠排除其他组合，只列线索，需用更多星独立复核。")
    else:
        strong = separate >= minimum+1 and first["rmse_px"] < .6*tolerance and chance < .001
        out.update(status="matched", confidence="高" if strong else "中")
    if first["refraction_trial"]:
        out["warnings"].append("试了多种近地平线方向修正折射，仍需在 solve 中另给实测竖线或地平线。")
    if first["mirrored"]:
        out["warnings"].append("首选需要左右翻转。")
    return out


def detect(path, box=None, top=20, contrast=14, radius=4):
    """只在本地找候选亮点的质心，保留原图。"""
    np, image, ops = optional("numpy"), optional("PIL.Image"), optional("PIL.ImageOps")
    if not 1 <= top <= 500 or not 1 <= contrast <= 255 or not 2 <= radius <= 10:
        raise ValueError("亮点数须为 1–500，对比度 1–255，半径 2–10 像素")
    try:
        raw = image.open(path)
    except image.DecompressionBombError as exc:
        raise ValueError("图像过大，请先在本地缩小或裁切天空区域") from exc
    except image.UnidentifiedImageError as exc:
        raise ValueError("无法识别图片格式，请换用本地 JPEG 或 PNG 文件") from exc
    with raw:
        im = ops.exif_transpose(raw)
        w, h = im.size
        l, t, right, bottom = box or (0, 0, w, h)
        if not (0 <= l < right <= w and 0 <= t < bottom <= h and min(right-l, bottom-t) > 2*radius):
            raise ValueError("选区须在图内，宽和高都要大于两倍的亮点半径")
        pixels = np.asarray(im.crop((l, t, right, bottom)).convert("L"))
    r = radius
    mid = pixels[r:-r, r:-r]
    # 按窄条处理，避免明亮天空里数百万个并列的局部极大值占满内存。
    patches = np.empty((0, 3), dtype=np.int64)
    for start in range(0, len(mid), 128):
        rows = mid[start:start+128]
        local = rows >= contrast
        for dx, dy in product((-1, 0, 1), repeat=2):
            if dx or dy:
                local &= rows >= pixels[start+r+dy:start+r+dy+len(rows), r+dx:r+dx+rows.shape[1]]
        ys, xs = np.nonzero(local)
        ys, xs = ys+r+start, xs+r
        edges = (pixels[ys+r, xs].astype(np.int16)+pixels[ys-r, xs]+pixels[ys, xs+r]+pixels[ys, xs-r])
        strength = 4*pixels[ys, xs].astype(np.int16)-edges
        take = strength >= contrast*4
        patches = np.vstack((patches, np.column_stack((strength[take], ys[take], xs[take]))))
        if len(patches) > 10000:
            patches = patches[np.argpartition(patches[:, 0], -10000)[-10000:]]
    dy, dx = np.mgrid[-r:r+1, -r:r+1]
    ring = np.maximum(abs(dx), abs(dy)) == r
    scores = []
    for _, y, x in patches:
        patch = pixels[y+dy, x+dx].astype(float)
        background = np.median(patch[ring])
        peak = patch[r, r]-background
        if peak < contrast or np.count_nonzero(patch[ring]-background > .45*peak) > 3:
            continue
        light = np.maximum(patch-background-.12*peak, 0.)
        if np.count_nonzero(light) < 2:
            continue
        total = light.sum()
        cx, cy = (light*dx).sum()/total, (light*dy).sum()/total
        if m.hypot(cx, cy) <= r*.6:
            scores.append((float(total), float(l+x+cx+.5), float(t+y+cy+.5)))
    kept = []
    for flux, x, y in sorted(scores, reverse=True):
        if all(m.hypot(x-p["x_px"], y-p["y_px"]) > r for p in kept):
            kept.append(dict(x_px=round(x, 3), y_px=round(y, 3), contrast_sum=round(flux, 2)))
            if len(kept) >= top:
                break
    return dict(width=w, height=h, points=kept,
                warnings=["按 EXIF 方向显示后的坐标。亮点可能是灯、热像素或行星，请先看图核实。"])
