"""不用模型的办法：按颜色和简单形状打分，一格一个数，越大越像。"""
import math
import re

from terrain import optional

LOOKS = {
    "track": "红色跑道围成的长圆环，长约 80–200 米",
    "blue-roof": "大片蓝色屋顶，蓝色水面可能混进来",
    "circle": "圆形水池、储罐、环岛一类边缘清楚的圆，用 --diameter-m 给直径范围",
}
# A value this large is a clear case and counts as five points, about what a clear match by words gets.
CLEAR = {"track": .8, "blue-roof": .3, "circle": 15., "color": .5}


def hsv(np, rgb):
    """Hue in degrees, saturation and value in 0–1."""
    x = np.asarray(rgb, dtype=np.float32)/255
    top, low = x.max(axis=-1), x.min(axis=-1)
    span = np.maximum(top-low, 1.e-6)
    r, g, b = x[..., 0], x[..., 1], x[..., 2]
    hue = np.where(top == r, (g-b)/span % 6, np.where(top == g, (b-r)/span+2, (r-g)/span+4))*60
    return hue, (top-low)/np.maximum(top, 1.e-6), top


def lab(np, rgb):
    """CIE L*a*b* for sRGB under D65."""
    x = np.asarray(rgb, dtype=np.float32)/255
    x = np.where(x <= .04045, x/12.92, ((x+.055)/1.055)**2.4)
    x = x @ np.array([[.4124, .2126, .0193], [.3576, .7152, .1192], [.1805, .0722, .9505]], dtype=np.float32)
    x /= np.array([.9505, 1., 1.089], dtype=np.float32)
    f = np.where(x > (6/29)**3, np.cbrt(x), x/(3*(6/29)**2)+4/29)
    return np.stack((116*f[..., 1]-16, 500*(f[..., 0]-f[..., 1]), 200*(f[..., 1]-f[..., 2])), axis=-1)


def widen(np, mask, times):
    """Grow a mask by one pixel in the four directions, repeatedly."""
    for _ in range(times):
        m = mask.copy()
        m[1:] |= mask[:-1]
        m[:-1] |= mask[1:]
        m[:, 1:] |= mask[:, :-1]
        m[:, :-1] |= mask[:, 1:]
        mask = m
    return mask


def pieces(np, mask, smallest):
    """Pixel rows and columns of each connected patch, biggest first. Joins runs of neighbouring rows."""
    edge = np.diff(np.pad(mask.astype(np.int8), ((0, 0), (1, 1))), axis=1)
    row, start = np.nonzero(edge == 1)
    stop = np.nonzero(edge == -1)[1]
    parent = list(range(len(row)))

    def root(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    first = np.searchsorted(row, np.arange(len(mask)+1)).tolist()
    s, e = start.tolist(), stop.tolist()
    for y in range(1, len(mask)):
        i, j = first[y-1], first[y]
        while i < first[y] and j < first[y+1]:
            if s[i] < e[j] and s[j] < e[i]:
                parent[root(i)] = root(j)
            if e[i] < e[j]:
                i += 1
            else:
                j += 1
    groups = {}
    for i in range(len(row)):
        groups.setdefault(root(i), []).append(i)
    out = []
    for runs in groups.values():
        size = sum(e[i]-s[i] for i in runs)
        if size >= smallest:
            out.append((np.concatenate([np.full(e[i]-s[i], row[i]) for i in runs]),
                        np.concatenate([np.arange(s[i], e[i]) for i in runs])))
    return sorted(out, key=lambda p: -len(p[0]))


def within(value, low, best_low, best_high, high):
    """One inside the best range, falling to zero at the outer limits."""
    if value <= low or value >= high:
        return 0.
    if value < best_low:
        return (value-low)/(best_low-low)
    return 1. if value <= best_high else (high-value)/(high-best_high)


def track(np, rgb, metres):
    hue, sat, val = hsv(np, rgb)
    red = ((hue < 24) | (hue > 330)) & (sat > .16) & (val > .2)
    red = widen(np, red, max(1, round(1.5/metres)))
    best = 0.
    for ys, xs in pieces(np, red, 700/metres**2)[:4]:
        x, y = xs*metres, ys*metres
        x, y = x-(x.min()+x.max())/2, y-(y.min()+y.max())/2
        # The narrowest of a set of bounding boxes gives the long axis even for a broken ring.
        turn = np.radians(np.arange(0, 180, 6))[:, None]
        far = np.abs(x[None]*np.cos(turn)+y[None]*np.sin(turn))
        spans = 2*np.percentile(far, 98, axis=1)
        k = int(spans.argmin())
        wide, long = float(spans[k]), float(spans[(k+15) % 30])
        u = x*math.sin(turn[k, 0])-y*math.cos(turn[k, 0])
        v = x*math.cos(turn[k, 0])+y*math.sin(turn[k, 0])
        if long < 1 or wide < 1:
            continue
        # Straight sides closed by half circles. Distance from the spine, as a share of the half width.
        spine = max(0., (long-wide)/2)
        ring = np.hypot(np.maximum(np.abs(u)-spine, 0), v)/(wide/2)
        rim = ring > .72
        seen = np.unique((np.degrees(np.arctan2(v[rim]/wide, u[rim]/long)) // 15).astype(int))
        area = long*wide-(1-math.pi/4)*wide*wide
        full = len(xs)*metres**2/area
        score = (within(long, 60, 90, 200, 260)*within(wide/long, .3, .4, .75, .95)*(len(seen)/24)**2
                 * within(full, .05, .15, .5, .95)*float(rim.mean()))
        best = max(best, score)
    return best


def blue_roof(np, rgb, metres):
    """Share of the cell under blue patches. Patches reaching two sides of the cell are taken for water or shade."""
    hue, sat, val = hsv(np, rgb)
    blue = (hue > 188) & (hue < 245) & (sat > .28) & (val > .35)
    h, w = blue.shape
    return sum(len(y) for y, x in pieces(np, blue, 200/metres**2)
               if [y.min() == 0, x.min() == 0, y.max() == h-1, x.max() == w-1].count(True) < 2)/blue.size


def circle(np, rgb, metres, low, high):
    """Edges vote along their gradient for a centre. The best few are then checked all the way round."""
    grey = np.asarray(rgb, dtype=np.float32).mean(axis=-1)
    grey = (grey+np.roll(grey, 1, 0)+np.roll(grey, 1, 1)+np.roll(np.roll(grey, 1, 0), 1, 1))/4
    gx, gy = np.zeros_like(grey), np.zeros_like(grey)
    gx[:, 1:-1], gy[1:-1] = (grey[:, 2:]-grey[:, :-2])/2, (grey[2:]-grey[:-2])/2
    gx[:2] = gy[:, :2] = 0
    size = np.hypot(gx, gy)
    ys, xs = np.nonzero(size > max(4., float(np.percentile(size, 70))))
    if not len(ys):
        return 0.
    s = size[ys, xs]
    ux, uy = gx[ys, xs]/s, gy[ys, xs]/s
    h, w = grey.shape
    best, radius = 0., low/2/metres
    while radius <= high/2/metres*1.001:
        if 3 <= radius < min(h, w)/2:
            for sign in (1, -1):
                cx, cy = np.rint(xs+sign*radius*ux).astype(int), np.rint(ys+sign*radius*uy).astype(int)
                ok = (cx >= 0) & (cx < w) & (cy >= 0) & (cy < h)
                pad = np.pad(np.bincount(cy[ok]*w+cx[ok], minlength=h*w).reshape(h, w), 1)
                near = sum(pad[1+i:h+1+i, 1+j:w+1+j] for i in (-1, 0, 1) for j in (-1, 0, 1)).ravel()
                for spot in np.argpartition(near, -4)[-4:]:
                    best = max(best, roundness(np, grey, gx, gy, spot//w, spot % w, radius, sign))
        radius = max(radius*1.12, radius+.5)
    return best


def roundness(np, grey, gx, gy, y, x, radius, sign):
    """How far the ring of edges around a point stands out from chance, with an even inside.

    Tree crowns and driveways close small rings by accident, so the test grows with the length of the rim
    and with how rare edges are elsewhere in the cell.
    """
    h, w = grey.shape
    if not (radius+2 <= y < h-radius-2 and radius+2 <= x < w-radius-2):
        return 0.
    count = max(12, round(math.pi*radius))
    turn = np.arange(count)*2*math.pi/count
    c, s = np.cos(turn), np.sin(turn)

    def at(r):
        return np.rint(y+r*s).astype(int), np.rint(x+r*c).astype(int)
    # sign +1 means that brightness rises towards the centre.
    rise = np.max([-sign*(gx[at(radius+d)]*c+gy[at(radius+d)]*s) for d in (-1, 0, 1)], axis=0)
    step = float(np.median(rise))
    if step <= 4:
        return 0.
    # Chance that a random direction shows an edge half this strong within three pixels.
    chance = min(.9, 1.5*float((np.hypot(gx, gy) > step/2).mean())+.1)
    cover = float((rise > step/2).mean())
    inside = np.stack([grey[at(radius*k)] for k in (.2, .35, .5, .65)])
    noise = 1.4826*float(np.median(np.abs(inside-np.median(inside))))
    return max(0., cover-chance)*math.sqrt(count/(chance*(1-chance)))*step/(step+noise)


def near_colour(np, rgb, wanted):
    """Share of the cell within about fifteen Lab units of one colour. Brightness counts half."""
    d = lab(np, rgb)-lab(np, np.array([[wanted]]))
    return float((np.sqrt((d[..., 0]/2)**2+d[..., 1]**2+d[..., 2]**2) < 15).mean())


def parse_colour(text):
    if not re.fullmatch("#?[0-9a-fA-F]{6}", text):
        raise ValueError("--color 写成六位十六进制，如 '#b5483a'")
    text = text.lstrip("#")
    return tuple(int(text[k:k+2], 16) for k in (0, 2, 4))


def judge(look, diameter):
    """(cache name, function of a picture and its metres per pixel)."""
    np = optional("numpy")
    if look.startswith("color:"):
        wanted = parse_colour(look[6:])
        return look.lower(), lambda rgb, _: near_colour(np, rgb, wanted)
    if look == "circle":
        low, high = diameter
        if not 4 <= low <= high <= 1000:
            raise ValueError("--diameter-m 写成 最小 最大，在 4–1000 米之间，如 --diameter-m 20 45")
        return f"circle:{low:g}-{high:g}", lambda rgb, metres: circle(np, rgb, metres, low, high)
    return look, {"track": lambda rgb, m: track(np, rgb, m), "blue-roof": lambda rgb, m: blue_roof(np, rgb, m)}[look]
