"""真赤道、真春分点坐标。对外角度用度，向量均在右手系中。"""
import csv
import math as m
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import NamedTuple, Optional

import geo

RAD = m.pi/180
SEC = RAD/3600
AU_KM = 149597870.7  # IAU 2012 B2
J2000 = datetime(2000, 1, 1, 12, tzinfo=timezone.utc)
RATE = 360.98564736629/24  # UTC 每过一小时，同一片星空所对应的经度向西移动的度数。
PLANETS = {"Moon": "月亮", "Mercury": "水星", "Venus": "金星", "Mars": "火星",
           "Jupiter": "木星", "Saturn": "土星", "Uranus": "天王星", "Neptune": "海王星"}
# 天体位置模型的权重余量，单位为角秒，不能当成严格上界。
MODEL_ERROR = dict(Moon=30, Mercury=30, Venus=60, Mars=90, Jupiter=400,
                   Saturn=600, Uranus=80, Neptune=25)


def unit(v):
    length = m.hypot(*v)
    if length < 1.e-13:
        raise ValueError("方向重合或几何退化，请改用分散的星点与参考线")
    return tuple(x/length for x in v)


def add(a, b, factor=1.):
    return (a[0]+factor*b[0], a[1]+factor*b[1], a[2]+factor*b[2])


def rx(p, a):
    x, y, z = p
    s, c = m.sin(a), m.cos(a)
    return x, c*y-s*z, s*y+c*z


def rz(p, a):
    x, y, z = p
    s, c = m.sin(a), m.cos(a)
    return c*x-s*y, s*x+c*y, z


def sphere(ra, dec):
    a, d = ra*RAD, dec*RAD
    return m.cos(d)*m.cos(a), m.cos(d)*m.sin(a), m.sin(d)


def angles(p):
    x, y, z = p
    return m.degrees(m.atan2(y, x)) % 360, m.degrees(m.atan2(z, m.hypot(x, y)))


def basis(z):
    """给定铅垂线在赤道系中的方向，求当地东、北和天顶。"""
    x, y, _ = z
    e = unit((-y, x, 0)) if m.hypot(x, y) > 1.e-12 else (0., 1., 0.)
    return e, geo.cross(z, e), z


class Star(NamedTuple):
    name: str
    zh: str
    hr: str
    hip: str
    mag: float
    ra: float
    dec: float
    pmra: float
    pmdec: float


class Body(NamedTuple):
    name: str
    zh: str
    vec: tuple
    distance_km: Optional[float] = None
    star: Optional[Star] = None

    def label(self):
        s = self.star
        return dict(name=self.name, zh=self.zh or None, hr=s.hr if s and s.hr else None,
                    hip=s.hip if s and s.hip else None, mag=s.mag if s else None)


def key(name):
    return "".join(str(name).casefold().split())


@lru_cache(maxsize=1)
def catalog():
    """Wikidata 结构化陈述（CC0）。J2000 坐标用度，pmRA* 和 pmDec 用毫角秒每年。"""
    rows = []
    with Path(__file__).with_name("bright_stars.csv").open(encoding="utf-8", newline="") as f:
        for _, hr, hip, mag, ra, dec, px, py, name, zh in list(csv.reader(f))[1:]:
            label = name or ("HR "+hr if hr else "HIP "+hip)
            # 直接读带符号的十进制度，保留 −1° 到 0° 之间的负号。
            rows.append(Star(label, zh, hr, hip, *map(float, (mag, ra, dec, px, py))))
    return tuple(rows)


@lru_cache(maxsize=1)
def index():
    lookup = {}
    for s in catalog():
        for name in (s.name, s.zh, "HR"+s.hr if s.hr else "", "HIP"+s.hip if s.hip else ""):
            if name:
                lookup[key(name)] = s
    for en, zh in PLANETS.items():
        lookup[key(en)] = lookup[zh] = en
    for alias, name in {"织女星": "Vega", "牛郎星": "Altair", "牛郎": "Altair", "勾陈一": "Polaris",
                        "瑶光": "Alkaid", "大角": "Arcturus", "天狼": "Sirius", "老人": "Canopus",
                        "Alpha Centauri": "Rigil Kentaurus", "月球": "Moon", "月": "Moon"}.items():
        lookup[key(alias)] = lookup[key(name)]
    return lookup


def lookup(name):
    obj = index().get(key(name))
    if obj is None:
        raise ValueError(f"离线星表里找不到“{name}”，可换常用星名、HR 或 HIP 编号（须带前缀）")
    return obj


# 轨道根数取自 JPL SSD《Approximate Positions of the Planets》表 1。
# https://ssd.jpl.nasa.gov/planets/approx_pos.html 用 J2000 黄道系、天文单位和度。
# 半长轴、偏心率、倾角、平黄经、近日点黄经和升交点黄经，每对依次为初值及每儒略世纪变化率。
ELEMENTS = {
    "Mercury": ((.38709927, .00000037), (.20563593, .00001906), (7.00497902, -.00594749),
                (252.25032350, 149472.67411175), (77.45779628, .16047689), (48.33076593, -.12534081)),
    "Venus": ((.72333566, .00000390), (.00677672, -.00004107), (3.39467605, -.00078890),
              (181.97909950, 58517.81538729), (131.60246718, .00268329), (76.67984255, -.27769418)),
    "EMB": ((1.00000261, .00000562), (.01671123, -.00004392), (-.00001531, -.01294668),
            (100.46457166, 35999.37244981), (102.93768193, .32327364), (0., 0.)),
    "Mars": ((1.52371034, .00001847), (.09339410, .00007882), (1.84969142, -.00813131),
             (-4.55343205, 19140.30268499), (-23.94362959, .44441088), (49.55953891, -.29257343)),
    "Jupiter": ((5.20288700, -.00011607), (.04838624, -.00013253), (1.30439695, -.00183714),
                (34.39644051, 3034.74612775), (14.72847983, .21252668), (100.47390909, .20469106)),
    "Saturn": ((9.53667594, -.00125060), (.05386179, -.00050991), (2.48599187, .00193609),
               (49.95424423, 1222.49362201), (92.59887831, -.41897216), (113.66242448, -.28867794)),
    "Uranus": ((19.18916464, -.00196176), (.04725744, -.00004397), (.77263783, -.00242939),
               (313.23810451, 428.48202785), (170.95427630, .40805281), (74.01692503, .04240589)),
    "Neptune": ((30.06992276, .00026291), (.00859048, .00005105), (1.77004347, .00035372),
                (-55.12002969, 218.45945325), (44.96476227, -.32241464), (131.78422574, -.00508664)),
}


def orbit(name, t):
    a, e, inc, lon, peri, node = (v+r*t for v, r in ELEMENTS[name])
    mean = ((lon-peri) % 360)*RAD
    anomaly = mean
    for _ in range(7):
        step = (anomaly-e*m.sin(anomaly)-mean)/(1-e*m.cos(anomaly))
        anomaly -= step
        if abs(step) < 1.e-12:
            break
    p = a*(m.cos(anomaly)-e), a*m.sqrt(1-e*e)*m.sin(anomaly), 0.
    return rx(rz(rx(rz(p, (peri-node)*RAD), inc*RAD), node*RAD), 23.43928*RAD)


def lunar(t):
    """月球截短级数，见 Meeus《Astronomical Algorithms》第二版第 47 章。
    取当日黄道和平春分点，保留主要项，单位为度和千米。
    """
    lon = 218.3164477+481267.88123421*t-.0015786*t*t
    d = RAD*(297.8501921+445267.1114034*t-.0018819*t*t)  # 月日平距角
    s = RAD*(357.5291092+35999.0502909*t-.0001536*t*t)  # 太阳平近点角
    a = RAD*(134.9633964+477198.8675055*t+.0087414*t*t)  # 月球平近点角
    f = RAD*(93.2720950+483202.0175233*t-.0036539*t*t)  # 月球纬度参数
    e = 1-.002516*t-.0000074*t*t
    sin, cos = m.sin, m.cos
    lon += (6.288774*sin(a) + 1.274027*sin(2*d-a) + .658314*sin(2*d) + .213618*sin(2*a)
            - .185116*e*sin(s) - .114332*sin(2*f) + .058793*sin(2*d-2*a) + .057066*e*sin(2*d-s-a)
            + .053322*sin(2*d+a) + .045758*e*sin(2*d-s) - .040923*e*sin(s-a) - .034720*sin(d)
            - .030383*e*sin(s+a) + .015327*sin(2*d-2*f) - .012528*sin(a+2*f) + .010980*sin(a-2*f)
            + .010675*sin(4*d-a) + .010034*sin(3*a) + .008548*sin(4*d-2*a) - .007888*e*sin(2*d+s-a)
            - .006766*e*sin(2*d+s) - .005163*sin(d-a) + .004987*e*sin(d+s) + .004036*e*sin(2*d-s+a)
            + .003994*sin(2*d+2*a) + .003861*sin(4*d) + .003665*sin(2*d-3*a)
            + .003958*sin(RAD*(119.75+131.849*t)) + .001962*sin(lon*RAD-f)
            + .000318*sin(RAD*(53.09+479264.29*t)))
    lat = (5.128122*sin(f) + .280602*sin(a+f) + .277693*sin(a-f) + .173237*sin(2*d-f)
           + .055413*sin(2*d-a+f) + .046271*sin(2*d-a-f) + .032573*sin(2*d+f)
           + .017198*sin(2*a+f) + .009266*sin(2*d+a-f) + .008822*sin(2*a-f)
           + .008216*e*sin(2*d-s-f) + .004324*sin(2*d-2*a-f) + .004200*sin(2*d+a+f)
           - .003359*e*sin(2*d+s-f) + .002463*e*sin(2*d-s-a+f) + .002211*e*sin(2*d-s+f)
           + .002065*e*sin(2*d-s-a-f) - .002235*sin(lon*RAD))
    km = (385000.56 - 20905.36*cos(a) - 3699.11*cos(2*d-a) - 2955.97*cos(2*d)
          - 569.93*cos(2*a) + 48.89*e*cos(s) - 3.15*cos(2*f) + 246.16*cos(2*d-2*a)
          - 152.14*e*cos(2*d-s-a) - 170.73*cos(2*d+a) - 204.59*e*cos(2*d-s)
          - 129.62*e*cos(s-a) + 108.74*cos(d) + 104.76*e*cos(s+a) + 79.66*cos(a-2*f))
    return lon, lat, km


class Epoch:
    """单次曝光的时刻。UTC 代 UT1，现代 TT 比 UTC 约快 69 秒。"""

    def __init__(self, time):
        if time.utcoffset() is None:
            raise ValueError("拍摄时间须带时区")
        self.time = time.astimezone(timezone.utc)
        if not 1900 <= self.time.year <= 2050:
            raise ValueError("此近似模型只支持 1900–2050 年")
        days = (self.time-J2000).total_seconds()/86400
        self.t = t = (days+69.184/86400)/36525
        # Meeus 第 12 章恒星时、第 21 章 IAU 1976 岁差和第 22 章短式章动。
        self.zeta = SEC*t*(2306.2181+t*(.30188+t*.017998))
        self.z = SEC*t*(2306.2181+t*(1.09468+t*.018203))
        self.theta = SEC*t*(2004.3109-t*(.42665+t*.041833))
        self.eps = SEC*(84381.448-t*(46.8150+t*(.00059-.001813*t)))
        node = RAD*(125.04452-1934.136261*t)
        a, b = 2*RAD*(280.4665+36000.7698*t), 2*RAD*(218.3165+481267.8813*t)
        self.psi = SEC*(-17.20*m.sin(node)-1.32*m.sin(a)-.23*m.sin(b)+.21*m.sin(2*node))
        self.tilt = self.eps+SEC*(9.20*m.cos(node)+.57*m.cos(a)+.10*m.cos(b)-.09*m.cos(2*node))
        self.gmst = (280.46061837+360.98564736629*days+t*t*(.000387933-t/38710000)) % 360
        self.gast = (self.gmst+m.degrees(self.psi)*m.cos(self.tilt)) % 360
        # 一阶周年光行差，取 u + v_earth/c 的单位向量。以一天为间隔做中心差分。
        v = add(orbit("EMB", t+.5/36525), orbit("EMB", t-.5/36525), -1)
        self.beta = tuple(x/173.144632674 for x in v)  # 光速，单位为天文单位每天。

    def apparent(self, u):
        x, y, z = rz(unit(add(u, self.beta)), self.zeta)
        c, s = m.cos(self.theta), m.sin(self.theta)
        mean = rz((c*x-s*z, y, s*x+c*z), self.z)
        return rx(rz(rx(mean, -self.eps), self.psi), self.tilt)

    def star(self, s):
        # 星表的 pmRA* 已含 cos δ，沿切平面推进，在天极附近也不用除 cos δ。
        v = sphere(s.ra, s.dec)
        e, n, _ = basis(v)
        k = SEC*self.t/10
        return Body(s.name, s.zh, self.apparent(unit(add(add(v, e, s.pmra*k), n, s.pmdec*k))), star=s)

    def planet(self, name):
        lon, lat, km = lunar(self.t)
        moon = rx(sphere(lon+m.degrees(self.psi), lat), self.tilt)
        if name == "Moon":
            return Body(name, PLANETS[name], moon, km)
        emb = orbit("EMB", self.t)
        t = self.t
        for _ in range(3):
            p = add(orbit(name, t), emb, -1)
            distance = m.hypot(*p)*AU_KM
            t = self.t-distance/(299792.458*86400*36525)  # 单程光行时
        # 由地月质心换到地心。地月质量比约 81.30，见 JPL 天文常数。
        u = add(self.apparent(unit(p)), moon, km/(82.30*distance))
        return Body(name, PLANETS[name], unit(u), distance*m.hypot(*u))

    def body(self, name):
        s = lookup(name)
        return self.star(s) if isinstance(s, Star) else self.planet(s)

    def zenith(self, site):
        lat, lon = geo.point(*site)
        return sphere(self.gast+lon, lat)


def refraction(alt, pressure=1010., temperature=10.):
    """Meeus 第 16 章的 Sæmundsson 折射公式。由真高度求视高度增量，单位为度。"""
    if not 0 <= pressure <= 1100 or not -90 <= temperature <= 60:
        raise ValueError("气压须为 0–1100 hPa，气温须为 −90 至 60 °C")
    h = max(-1., alt)  # 低于 −1° 时只为保持迭代稳定，不能据此外推可见性。
    change = 1.02/m.tan(RAD*(h+10.3/(h+5.11)))
    return max(0., change/60)*(pressure/1010)*(283/(273+temperature))


def sight(body, up, pressure=1010., temperature=10.):
    """返回站心视线、几何高度和折射后高度。"""
    v = body.vec
    if body.distance_km is not None:
        # 取 WGS 84 海拔零处的测站位置。椭球法线与地心半径的差别只用于视差。
        # 用铅垂线求得的纬度不再做地心纬度换算。
        x, y, z = up
        e2 = .00669437999014
        radius = 6378.137/m.sqrt(1-e2*z*z)
        v = unit(add(v, (x, y, (1-e2)*z), -radius/body.distance_km))
    s = max(-1., min(1., geo.dot(v, up)))
    h = m.degrees(m.asin(s))
    r = refraction(h, pressure, temperature)
    if r:
        # 沿天顶方向加一分量，保持方位不变。其大小由正弦定理得到。
        v = unit(add(v, up, m.sin(r*RAD)/m.cos((h+r)*RAD)))
    return v, h, h+r


def altaz(body, up, pressure=1010., temperature=10.):
    e, n, _ = basis(up)
    v, true, alt = sight(body, up, pressure, temperature)
    east, north = geo.dot(e, v), geo.dot(n, v)
    az = m.degrees(m.atan2(east, north)) % 360 if m.hypot(east, north) > 1.e-10 else None
    return dict(body.label(), azimuth_deg=round(az, 6) % 360 if az is not None else None,
                altitude_deg=round(alt, 6), geometric_altitude_deg=round(true, 6))
