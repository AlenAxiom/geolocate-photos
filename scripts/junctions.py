#!/usr/bin/env python3
"""在路网里筛出形状相符的路口：岔路数、夹角、道路等级、单行、环岛、错位十字、铁路平交和附近地物。"""
import argparse
import json
import math
import sys
from collections import Counter, defaultdict, deque
from itertools import combinations
from pathlib import Path

import geo
import layout
import overpass

ROADS = ("motorway", "trunk", "primary", "secondary", "tertiary", "unclassified", "residential", "living_street", "road")
RANK = {"motorway": 0, "trunk": 0, "primary": 0, "secondary": 1, "tertiary": 1, "unclassified": 2, "residential": 2,
        "living_street": 2, "road": 2, "busway": 2, "pedestrian": 3, "service": 3, "track": 3, "footway": 4, "path": 4,
        "cycleway": 4, "steps": 4}
SIZES = {"major": 0, "medium": 1, "minor": 2, "lane": 3}
RAILS = ("rail", "light_rail", "narrow_gauge", "tram", "preserved")
SHAPES = {"tee": (90, 90, 180), "wye": (120, 120, 120), "cross": (90, 90, 90, 90), "offset-cross": None, "five": None,
          "roundabout": None, "level-crossing": None, "any": None}
LINES = ("highway", "railway", "barrier", "waterway", "power", "aerialway", "route")  # A closed line with these is no area.
FLOWS = ("any", "both", "in", "out", "dual", "oneway")


def turn(a, b):
    return (a-b+180) % 360-180


def spot_of(p):
    return round(p[0]*1e7), round(p[1]*1e7)


def related(a, b):
    """Same street, a side carriageway named after it, or a piece without a name."""
    return not a or not b or a in b or b in a


def oneway(tags):
    """1 along the drawn direction, -1 against it, 0 both ways."""
    v = str(tags.get("oneway", "")).lower()
    if v in ("yes", "1", "true"):
        return 1
    if v in ("-1", "reverse"):
        return -1
    if v in ("no", "0", "false"):
        return 0
    return int(tags.get("junction") in ("roundabout", "circular") or str(tags.get("highway")).startswith("motorway"))


class Network:
    """Streets joined where ways share a node. Bridges that merely pass over each other stay apart."""

    def __init__(self, features, roads, probe, stub, levels=None):
        self.probe, self.stub, self.levels = probe, stub, levels or {}
        self.index, self.lonlat, self.ways = {}, [], []
        self.next = defaultdict(list)  # node -> [(neighbour, way, +1 along the way or -1)]
        self.rails, self.others = [], []
        lats = []
        for f in features:
            tags, g = f.get("properties") or {}, f.get("geometry") or {}
            kind, xy = g.get("type"), g.get("coordinates")
            lines = {"LineString": lambda: [xy], "MultiLineString": lambda: xy}.get(kind, list)()
            highway = str(tags.get("highway", ""))
            road = highway.replace("_link", "") in roads and tags.get("area") != "yes"
            rail = tags.get("railway") in RAILS
            keyed = [[self.key(p, tags.get("osm_id")) for p in line] for line in lines] if road or rail else []
            if lines and road:
                for line, keys in zip(lines, keyed):
                    ids = [self.node(p, k) for p, k in zip(line, keys)]
                    w = len(self.ways)
                    self.ways.append(tags)
                    lats += [p[1] for p in line[:1]]
                    for a, b in zip(ids, ids[1:]):
                        if a != b:
                            self.next[a].append((b, w, 1))
                            self.next[b].append((a, w, -1))
            if rail:
                self.rails += [(tags, line, keys) for line, keys in zip(lines, keyed)]
            if kind:
                self.others.append((tags, kind, xy))
        if not self.ways:
            raise ValueError("没有读到道路。检查输入是否带 highway 标签的折线，或用 --roads 放宽等级")
        self.kx = layout.M*math.cos(math.radians(sum(lats)/len(lats)))
        self.slips = Counter()

    def key(self, p, way):
        """The place, and the OSM node too where a bridge has a vertex right above one of the road below."""
        spot = spot_of(p)
        refs = self.levels.get((spot, way))
        return (spot, refs.popleft()) if refs else spot

    def node(self, p, key):
        if key not in self.index:
            self.index[key] = len(self.lonlat)
            self.lonlat.append((p[0], p[1]))
        return self.index[key]

    def vector(self, a, b):
        (x, y), (u, v) = self.lonlat[a], self.lonlat[b]
        return (u-x)*self.kx, (v-y)*layout.M

    def gap(self, a, b):
        return math.hypot(*self.vector(a, b))

    def heading(self, a, b):
        x, y = self.vector(a, b)
        return math.degrees(math.atan2(x, y)) % 360

    def degree(self, n):
        return len(self.next[n])

    def walk(self, start, step):
        """Follow a street from one node to the next junction or dead end."""
        path, ways, prev = [start], [step[1:]], start
        node = step[0]
        length = self.gap(start, node)
        path.append(node)
        while self.degree(node) == 2 and node != start:
            onward = [s for s in self.next[node] if s[0] != prev] or self.next[node][:1]
            prev, (node, w, d) = node, onward[0]
            length += self.gap(prev, node)
            path.append(node)
            ways.append((w, d))
        return path, ways, length

    def flow(self, ways):
        """Traffic direction along a walked path: 1 outward, -1 inward, 0 both."""
        kinds = {oneway(self.ways[w])*d for w, d in ways}
        return kinds.pop() if len(kinds) == 1 else 0

    def drop(self, path):
        for a, b in zip(path, path[1:]):
            self.next[a] = [s for s in self.next[a] if s[0] != b]
            self.next[b] = [s for s in self.next[b] if s[0] != a]

    def remove_slip_lanes(self, longest=120):
        """Turning lanes cut the corner of a junction. They are noted, then left out of its shape."""
        hubs = [n for n in list(self.next) if self.degree(n) > 2]
        found = []
        for n in hubs:
            for s in self.next[n]:
                path, ways, length = self.walk(n, s)
                if n < path[-1] and self.degree(path[-1]) > 2 and length <= longest:
                    found.append((path, ways, length))
        near = defaultdict(list)
        for path, _, length in found:
            near[path[0]].append((path[-1], length, path))
            near[path[-1]].append((path[0], length, path))
        for path, ways, length in found:
            a, b = path[0], path[-1]
            link = all(str(self.ways[w].get("highway", "")).endswith("_link") for w, _ in ways)
            # Without a tag, only a short one-way lane that swings round the corner counts. Straight ones are streets.
            swing = abs(turn(self.heading(*path[:2]), self.heading(*path[-2:])))
            if not link and (not self.flow(ways) or length > 60 or swing < 35):
                continue
            if any(self.ways[w].get("junction") in ("roundabout", "circular") for w, _ in ways):
                continue
            limit = 60 if not link else longest
            for c, l1, p1 in near[a]:
                for d, l2, p2 in near[b]:
                    if c == d and c not in (a, b) and p1 is not path and p2 is not path and max(l1, l2) <= limit:
                        bend = abs(turn(self.heading(c, a), self.heading(c, b)))
                        # Two halves of a divided road also form thin triangles. Those are not corners.
                        if 30 < bend < 160 and length < l1+l2:
                            self.drop(path)
                            self.slips[c] += 1
                            break
                else:
                    continue
                break


class Sets:
    def __init__(self):
        self.up = {}

    def find(self, n):
        self.up.setdefault(n, n)
        while self.up[n] != n:
            self.up[n] = self.up[self.up[n]]
            n = self.up[n]
        return n

    def union(self, a, b):
        self.up[self.find(a)] = self.find(b)


def through(net, node, skip, axis):
    """One-way streets at a node, leaving out some ways: direction of travel, name, and side of the axis they lie on."""
    out = []
    for other, w, d in net.next[node]:
        kind = oneway(net.ways[w])*d
        if kind and w not in skip:
            # Outgoing traffic heads for the neighbour, incoming traffic comes from it.
            out.append((net.heading(node, other) if kind > 0 else net.heading(other, node), net.ways[w].get("name"),
                        turn(net.heading(node, other), axis)))
    return out


def cluster(net, merge, same):
    """One group of nodes per real junction: roundabouts, and crossings of divided roads."""
    sets, rings = Sets(), {}
    for n in list(net.next):
        for other, w, _ in net.next[n]:
            if net.ways[w].get("junction") in ("roundabout", "circular"):
                sets.union(n, other)
                rings[n] = rings[other] = True
    hubs = [n for n in net.next if net.degree(n) > 2]
    for n in hubs:
        sets.find(n)
        if n in rings:
            continue
        for s in net.next[n]:
            path, ways, length = net.walk(n, s)
            end = path[-1]
            if end <= n or net.degree(end) < 3 or end in rings or length > merge:
                continue
            if length <= same:
                sets.union(n, end)
                continue
            used = {w for w, _ in ways}
            axis = net.heading(n, end)
            for h1, name1, side1 in through(net, n, used, axis):
                for h2, name2, side2 in through(net, end, used, axis):
                    # Opposite traffic on both sides, or a side carriageway next to the main one. The link runs across.
                    # Halves of one road leave on the same side. On opposite sides they are two streets that miss each other.
                    apart = abs(turn(h1, h2))
                    if (35 < abs(turn(h1, axis)) < 145 and side1*side2 > 0 and related(name1, name2)
                            and (apart > 145 or apart < 35 and length < 30)):
                        sets.union(n, end)
    groups = defaultdict(set)
    for n in list(sets.up):
        groups[sets.find(n)].add(n)
    return groups, rings


def middle(net, nodes):
    xs, ys = zip(*(net.lonlat[n] for n in nodes))
    return ((min(xs)+max(xs))/2, (min(ys)+max(ys))/2)


def arms_of(net, group, ring):
    centre = middle(net, group)
    exits = []
    for n in group:
        for s in net.next[n]:
            if s[0] in group:
                continue
            path, ways, length = net.walk(n, s)
            if path[-1] in group and length < 3*net.probe:
                continue  # A lane that comes straight back.
            if net.degree(path[-1]) == 1 and length < net.stub:
                continue
            exits.append(measure(net, n, path, ways, length, centre if ring else None))
    exits.sort(key=lambda e: e["bearing"])
    # Put the two halves of a divided road back together.
    pairs = []
    for i, j in combinations(range(len(exits)), 2):
        a, b = exits[i], exits[j]
        angle = abs(turn(a["bearing"], b["bearing"]))
        named = related(a["name"], b["name"])
        opposite = a["flow"]*b["flow"] == -1
        rejoin = a["end"] == b["end"] and a["length"] < 150 and net.degree(a["end"]) > 2
        if opposite and (rejoin and angle < 90 or named and angle <= 35) or angle <= 15 and named and (a["name"] or b["name"]):
            pairs.append((angle, i, j))
    joined = Sets()
    done = Counter()
    for angle, i, j in sorted(pairs):
        if angle > 15 and (done[i] or done[j]):
            continue
        joined.union(i, j)
        done[i] += 1
        done[j] += 1
    halves = defaultdict(list)
    for i in range(len(exits)):
        halves[joined.find(i)].append(exits[i])
    arms = []
    for part in halves.values():
        x = sum(math.sin(math.radians(e["bearing"])) for e in part)
        y = sum(math.cos(math.radians(e["bearing"])) for e in part)
        lead = min(part, key=lambda e: RANK.get(e["class"], 2))
        flows = {e["flow"] for e in part}
        flow = "dual" if {1, -1} <= flows else {0: "both", 1: "out", -1: "in"}[max(flows, key=abs)]
        arms.append({"bearing_deg": round(math.degrees(math.atan2(x, y)) % 360, 1), "road": lead["name"], "class": lead["class"],
                     "flow": flow, "length_m": round(max(e["length"] for e in part), 1), "ends": {e["end"] for e in part}})
    return sorted(arms, key=lambda a: a["bearing_deg"]), centre


def measure(net, start, path, ways, length, centre):
    """Bearing towards a point some way down the street, carrying straight on through minor side turns."""
    end, route = path[-1], list(path)
    gone, seen = length, set(path)
    while gone < net.probe:
        last, prev = route[-1], route[-2]
        ahead = net.heading(prev, last)
        options = [(abs(turn(net.heading(last, s[0]), ahead)), s[0]) for s in net.next[last] if s[0] not in seen]
        if not options or min(options)[0] > 40:
            break
        node = min(options)[1]
        gone += net.gap(last, node)
        route.append(node)
        seen.add(node)
    x = y = far = 0.
    for a, b in zip(route, route[1:]):
        u, v = net.vector(a, b)
        size = math.hypot(u, v)
        part = min(1., (net.probe-far)/size) if size else 0.
        x, y, far = x+u*part, y+v*part, far+size
        if far >= net.probe:
            break
    if centre:
        lon, lat = net.lonlat[start]
        x, y = x+(lon-centre[0])*net.kx, y+(lat-centre[1])*layout.M
    tags = net.ways[ways[0][0]]
    return {"bearing": math.degrees(math.atan2(x, y)) % 360, "class": str(tags.get("highway", "")).replace("_link", ""),
            "name": tags.get("name") or tags.get("ref"), "flow": net.flow(ways[:1]), "length": length, "end": end}


def gaps(arms):
    b = [a["bearing_deg"] for a in arms]
    return [round((v-u) % 360 or 360., 1) for u, v in zip(b, b[1:]+b[:1])]


def find_junctions(net, merge, same):
    groups, rings = cluster(net, merge, same)
    out, home = [], {}
    for group in groups.values():
        ring = any(n in rings for n in group)
        if not ring and max(net.degree(n) for n in group) < 3:
            continue
        arms, centre = arms_of(net, group, ring)
        if len(arms) < (1 if ring else 3):
            continue
        for n in group:
            home[n] = len(out)
        j = {"lat": round(centre[1], 7), "lon": round(centre[0], 7), "arms": arms, "gaps_deg": gaps(arms), "nodes": len(group),
             "slip_lanes": sum(net.slips[n] for n in group), "kind": "roundabout" if ring else "junction"}
        if ring:
            j["diameter_m"] = round(2*max(math.hypot((net.lonlat[n][0]-centre[0])*net.kx, (net.lonlat[n][1]-centre[1])*layout.M)
                                          for n in group if n in rings), 1)
        out.append(j)
    return out, home


def offset_crosses(net, junctions, home, reach):
    """Two T junctions a few steps apart, with their side roads on opposite sides."""
    out = []
    for i, p in enumerate(junctions):
        if p["kind"] != "junction" or len(p["arms"]) != 3:
            continue
        for toward in p["arms"]:
            k = {home.get(e) for e in toward["ends"]}-{None, i}
            if len(k) != 1 or toward["length_m"] > reach[1]:
                continue
            k = k.pop()
            q = junctions[k]
            if k < i or q["kind"] != "junction" or len(q["arms"]) != 3:
                continue
            back = [a for a in q["arms"] if any(home.get(e) == i for e in a["ends"])]
            axis = geo.bearing((p["lat"], p["lon"]), (q["lat"], q["lon"]))
            away = geo.distance((p["lat"], p["lon"]), (q["lat"], q["lon"]))
            if len(back) != 1 or not reach[0] <= away <= reach[1]:
                continue
            ends = []
            for arms, skip, sense in ((p["arms"], toward, 180), (q["arms"], back[0], 0)):
                rest = sorted((a for a in arms if a is not skip), key=lambda a: abs(turn(a["bearing_deg"], axis+sense)))
                ends.append(rest)
            (main1, stem1), (main2, stem2) = ends
            if abs(turn(main1["bearing_deg"], axis+180)) > 45 or abs(turn(main2["bearing_deg"], axis)) > 45:
                continue
            s1, s2 = turn(stem1["bearing_deg"], axis), turn(stem2["bearing_deg"], axis)
            if s1*s2 >= 0 or min(abs(s1), abs(s2)) < 30 or max(abs(s1), abs(s2)) > 150:
                continue
            arms = sorted((main1, stem1, main2, stem2), key=lambda a: a["bearing_deg"])
            # Coming out of the first side road, the other one is on this hand. The same holds from the second.
            hand = "left" if s1 < 0 else "right"
            out.append({"lat": round((p["lat"]+q["lat"])/2, 7), "lon": round((p["lon"]+q["lon"])/2, 7), "arms": arms,
                        "gaps_deg": gaps(arms), "nodes": p["nodes"]+q["nodes"], "slip_lanes": p["slip_lanes"]+q["slip_lanes"],
                        "kind": "offset-cross", "offset_m": round(away, 1), "other_side_road": hand, "parts": (i, k)})
    return out


def level_crossings(net, merge):
    """Nodes shared by a road and a railway. Parallel tracks count as one crossing."""
    shared = {}
    for tags, line, keys in net.rails:
        for i, k in enumerate(keys):
            n = net.index.get(k)
            if n is not None and net.next[n]:
                a, b = line[max(i-1, 0)], line[min(i+1, len(line)-1)]
                axis = math.degrees(math.atan2((b[0]-a[0])*net.kx, (b[1]-a[1])*layout.M)) % 180
                shared.setdefault(n, []).append((axis, tags))
    sets = Sets()
    for n in shared:
        sets.find(n)
        for s in net.next[n]:
            prev, node, gone = n, s[0], net.gap(n, s[0])
            while gone <= merge:
                if node in shared:
                    sets.union(n, node)
                    break
                onward = [t[0] for t in net.next[node] if t[0] != prev]
                if len(onward) != 1:
                    break
                prev, node = node, onward[0]
                gone += net.gap(prev, node)
    groups = defaultdict(set)
    for n in shared:
        groups[sets.find(n)].add(n)
    out = []
    for group in groups.values():
        inner = set(group)
        # Nodes between two tracks belong to the crossing as well.
        for n in group:
            for s in net.next[n]:
                chain, prev, node = [], n, s[0]
                while net.degree(node) == 2 and node not in group and len(chain) < 20:
                    chain.append(node)
                    prev, node = node, next((t[0] for t in net.next[node] if t[0] != prev), node)
                if node in group and node != n:
                    inner.update(chain)
        arms, centre = arms_of(net, inner, False)
        if not arms:
            continue
        axis = shared[next(iter(group))][0][0]
        road = arms[0]["bearing_deg"]
        cut = abs(turn(road*2, axis*2))/2
        out.append({"lat": round(centre[1], 7), "lon": round(centre[0], 7), "arms": arms, "gaps_deg": gaps(arms),
                    "nodes": len(group), "slip_lanes": 0, "kind": "level-crossing", "rail_axis_deg": round(axis, 1),
                    "rail_angle_deg": round(cut, 1), "rail": sorted({t["railway"] for n in group for _, t in shared[n]})})
    return out


# Conditions.

def fit_angles(bearings, wanted, fixed=False):
    """Rotate the wanted pattern onto the arms. Returns the arms in the wanted order and what is left over."""
    n, best = len(wanted), None
    for r in range(n):
        order = [(r+i) % n for i in range(n)]
        delta = [turn(bearings[k], w) for k, w in zip(order, wanted)]
        if fixed:
            shift = 0.
        else:
            base = delta[0]
            shift = base+sum(turn(d, base) for d in delta)/n
        left = [turn(d, shift) for d in delta]
        score = math.sqrt(sum(v*v for v in left)/n)
        yield score, max(map(abs, left)), order
    return best


def road_cost(arm, wanted):
    """0 when it matches, 0.5 for a neighbouring size, 1 for anything else."""
    if wanted == "any":
        return 0.
    if wanted in SIZES:
        gap = abs(min(RANK.get(arm["class"], 2), 3)-SIZES[wanted])
        return min(1., gap/2)
    options = wanted.split(",")
    if arm["class"] in options:
        return 0.
    return .5 if min(abs(RANK.get(arm["class"], 2)-RANK.get(o, 2)) for o in options) == 0 else 1.


def flow_ok(arm, wanted):
    return (wanted == "any" or arm["flow"] == wanted or wanted == "both" and arm["flow"] == "dual"
            or wanted == "oneway" and arm["flow"] in ("in", "out"))


def score(j, q):
    """(penalty, failed conditions, arms in the order asked for)."""
    arms, total, fails = j["arms"], 0., []
    best = None
    want = q["count"]
    spare = len(arms)-want if want else 0
    if want and not 0 <= spare <= q["extra"]:
        return None
    subsets = combinations(range(len(arms)), want) if want else [range(len(arms))]
    for keep in subsets:
        mine = [arms[k] for k in keep]
        rounds = [(0., 0., list(range(len(mine))))]
        if q["pattern"]:
            rounds = fit_angles([a["bearing_deg"] for a in mine], q["pattern"], q["absolute"])
        elif want and (q["roads"] or q["flows"]):
            rounds = [(0., 0., [(r+i) % want for i in range(want)]) for r in range(want)]
        for rms, worst, order in rounds:
            ordered = [mine[k] for k in order]
            bad, cost = [], rms/q["tolerance"]
            if worst > q["tolerance"]:
                bad.append("夹角")
            if q["roads"]:
                each = [road_cost(a, w) for a, w in zip(ordered, q["roads"])]
                cost += sum(each)/len(each)*2
                if max(each) >= 1:
                    bad.append("道路等级")
            if q["flows"] and not all(flow_ok(a, w) for a, w in zip(ordered, q["flows"])):
                bad.append("单行")
                cost += 1
            key = len(bad), cost
            if best is None or key < best[0]:
                best = key, bad, ordered
    if best is None:
        return None
    fails += best[1]
    total += best[0][1]+.7*spare
    return total, fails, best[2]


def within(point, kind, xy):
    """Is the point inside the closed outlines? Holes count as outside."""
    if kind == "Polygon":
        rings = xy
    elif kind == "MultiPolygon":
        rings = [r for part in xy for r in part]
    else:
        # overpass.py leaves areas as lines, and relations in pieces.
        rings = layout.outlines({"building": "yes"}, {"type": kind, "coordinates": xy})[0]
    x, y = point
    return sum((a[1] > y) != (b[1] > y) and a[0]+(y-a[1])*(b[0]-a[0])/(b[1]-a[1]) > x
               for r in rings for a, b in zip(r, r[1:])) % 2 == 1


def line_gap(point, kind, xy, area=False):
    """Metres to a feature. Nothing inside an area is away from it."""
    if kind == "Point":
        return geo.distance((point[1], point[0]), (xy[1], xy[0]))
    if area and within(point, kind, xy):
        return 0.
    lines = {"LineString": lambda: [xy], "MultiLineString": lambda: xy, "Polygon": lambda: xy,
             "MultiPolygon": lambda: [r for part in xy for r in part]}.get(kind, list)()
    return min((overpass.segment_distance(point, a, b) for line in lines for a, b in zip(line, line[1:])), default=math.inf)


def parse_near(items):
    out = []
    for item in items or []:
        body, _, reach = item.rpartition(":")
        try:
            reach = float(reach)
        except ValueError:
            body, reach = item, 50.
        key, eq, values = body.partition("=")
        if not key or eq and not values or reach <= 0:
            raise ValueError("--near 写成 键=值:米数，如 amenity=fuel:80，省略米数按 50 米")
        out.append((key, set(values.split(",")) if eq else None, reach, item))
    return out


def query(a):
    pattern = None
    if a.shape and SHAPES[a.shape]:
        pattern = SHAPES[a.shape]
    if a.angles:
        if abs(sum(a.angles)-360) > 10 or min(a.angles) <= 0:
            raise ValueError("--angles 是从一条岔路起顺时针依次到下一条的夹角，都为正，加起来应为 360")
        pattern = a.angles
    count = a.arms or (len(pattern) if pattern else {"offset-cross": 4, "five": 5}.get(a.shape))
    absolute = a.bearings is not None
    if absolute:
        pattern = sorted(b % 360 for b in a.bearings)
        if a.roads_order or a.flow:
            pattern = [b % 360 for b in a.bearings]
            if sum((v-u) % 360 for u, v in zip(pattern, pattern[1:]+pattern[:1])) > 361:
                raise ValueError("同时给每条岔路的条件时，--bearings 要按顺时针顺序写")
        count = a.arms or len(pattern)
        wanted = pattern
    elif pattern:
        wanted, total = [], 0.
        for g in pattern:
            wanted.append(total)
            total += g*360/sum(pattern)
    else:
        wanted = None
    if wanted and count != len(wanted):
        raise ValueError(f"--arms {count} 和给出的角度个数 {len(wanted)} 不一致")
    for name, values in (("--class", a.roads_order), ("--flow", a.flow)):
        if values and len(values) != count:
            raise ValueError(f"{name} 要给 {count or '和岔路数相同的'} 个值，顺序和角度一致，不确定的写 any")
    for v in a.roads_order or []:
        if v != "any" and v not in SIZES and not all(o in RANK for o in v.split(",")):
            raise ValueError(f"--class 可用 any、{'、'.join(SIZES)} 或 OSM 道路等级，不认识 {v}")
    return {"pattern": wanted, "absolute": absolute, "count": count, "extra": a.extra, "tolerance": a.tolerance,
            "roads": a.roads_order, "flows": a.flow, "near": parse_near(a.near)}


def load(paths):
    """Features of all files once each, and the node numbers wherever different nodes lie at one place."""
    out, seen, refs = [], set(), defaultdict(list)
    for path in paths:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        if isinstance(data, dict) and isinstance(data.get("elements"), list):
            if data.get("remark"):
                raise ValueError(f"{path.name} 里 Overpass 报告异常，路网可能不全，请重新下载。{overpass.brief(str(data['remark']))}")
            rows = overpass.convert(data["elements"])
        elif isinstance(data, dict) and data.get("type") == "FeatureCollection":
            rows = data["features"]
        else:
            raise ValueError(f"{path.name} 需要 overpass.py 或 osm_extract.py 输出的 GeoJSON")
        fresh = set()
        for f in rows:
            ident = (f.get("properties") or {}).get("osm_id")
            # Files of neighbouring areas repeat the streets on their edge. Twice the same street hides the junction.
            mark = ident and (str(ident), json.dumps(f.get("geometry"), sort_keys=True))
            if not mark or mark not in seen:
                seen.add(mark)
                fresh.add(str(ident))
                out.append(f)
        for way in data.get("elements") or []:
            ident = f"way/{way.get('id')}" if isinstance(way, dict) and way.get("type") == "way" else None
            nodes, line = (way.get("nodes"), way.get("geometry") or []) if ident in fresh else (None, [])
            if isinstance(nodes, list) and len(nodes) == len(line):
                fresh.discard(ident)
                spots = [None, *map(overpass.coord, line), None]
                for i, ref in enumerate(nodes, 1):
                    if spots[i] and (spots[i-1] or spots[i+1]):  # Converting drops the others.
                        refs[spot_of(spots[i])].append((ident, ref))
    levels = defaultdict(deque)
    for spot, visits in refs.items():
        if len({ref for _, ref in visits}) > 1:
            for ident, ref in visits:
                levels[spot, ident].append(ref)
    return out, levels


def run(a):
    if not (0 < a.tolerance <= 90 and 5 <= a.probe <= 200 and 0 <= a.same <= a.merge <= 150 and 0 <= a.extra <= 2):
        raise ValueError("--tolerance 0–90，--probe 5–200，--same 不大于 --merge，--extra 0–2")
    for path in (a.out, a.geojson, a.kml):
        if path and path.exists():
            raise ValueError(f"输出文件已存在 {path}")
    q = query(a)
    roads = set(ROADS if a.roads is None else a.roads.split(","))
    roads |= set(a.include.split(",")) if a.include else set()
    rows, levels = load(a.network)
    net = Network(rows, roads, a.probe, a.stub, levels)
    net.remove_slip_lanes()
    junctions, home = find_junctions(net, a.merge, a.same)
    pool = [j for j in junctions if j["kind"] == "junction"]
    if a.shape == "roundabout":
        pool = [j for j in junctions if j["kind"] == "roundabout"]
    elif a.shape == "offset-cross":
        pool = offset_crosses(net, junctions, home, a.offset)
    elif a.shape == "level-crossing":
        pool = level_crossings(net, a.merge)
    elif a.shape in (None, "any"):
        pool = junctions
    if a.bbox:
        s, w, n, e = a.bbox
        pool = [j for j in pool if s <= j["lat"] <= n and w <= j["lon"] <= e]
    rows = []
    for j in pool:
        got = score(j, q)
        if got is None:
            continue
        total, fails, ordered = got
        here = j["lon"], j["lat"]
        near = []
        for key, values, reach, text in q["near"]:
            gaps_m = [(line_gap(here, kind, xy, key not in LINES or tags.get("area") == "yes"), tags) for tags, kind, xy in net.others
                      if key in tags and (values is None or str(tags[key]) in values)]
            d, tags = min(gaps_m, key=lambda g: g[0], default=(math.inf, {}))
            if d > reach:
                fails.append(f"附近 {text}")
                total += 1
            else:
                near.append({"tag": text, "name": tags.get("name"), "distance_m": round(d, 1)})
                total += .3*d/reach
        reach = max(.003, a.second[1]/layout.M*1.01 if a.second else 0)
        others = sorted((geo.distance((j["lat"], j["lon"]), (o["lat"], o["lon"])), i) for i, o in enumerate(junctions)
                        if o is not j and i not in j.get("parts", ()) and abs(o["lat"]-j["lat"]) < reach)
        others = [v for v in others if v[0] > .5]
        second = None
        if others:
            pick = others[0]
            if a.second:
                pick = next((v for v in others if a.second[0] <= v[0] <= a.second[1]), None)
            if pick:
                o = junctions[pick[1]]
                second = {"distance_m": round(pick[0], 1), "arms": len(o["arms"]), "lat": o["lat"], "lon": o["lon"],
                          "bearing_deg": round(geo.bearing((j["lat"], j["lon"]), (o["lat"], o["lon"])), 1)}
        if a.second and second is None:
            fails.append("附近第二个路口")
            total += 1
        if a.side and j["kind"] == "offset-cross" and j["other_side_road"] != a.side:
            fails.append("错开方向")
            total += 1
        if a.diameter and j["kind"] == "roundabout" and not a.diameter[0] <= j["diameter_m"] <= a.diameter[1]:
            fails.append("环岛直径")
            total += 1
        if a.rail_angle is not None and j["kind"] == "level-crossing":
            miss = abs(j["rail_angle_deg"]-a.rail_angle)
            total += miss/a.tolerance
            if miss > a.tolerance:
                fails.append("道路与铁轨夹角")
        if len(fails) > 1:
            continue
        clean = [{k: v for k, v in arm.items() if k != "ends"} for arm in ordered]
        row = {k: v for k, v in j.items() if k not in ("arms", "parts")}
        rows.append(dict(row, score=round(total, 3), ok=not fails, fails=fails, arms=clean, near=near, next_junction=second))
    rows.sort(key=lambda r: (not r["ok"], r["score"]))
    matched = sum(r["ok"] for r in rows)
    shown = rows[:a.top] if a.near_miss else rows[:min(a.top, matched)]
    for i, r in enumerate(shown, 1):
        r["rank"] = i
    result = {"junctions": len(pool), "matched": matched, "one_condition_off": len(rows)-matched, "results": shown,
              "note": "地图漏画、画错都会漏掉正确路口，没有结果不能排除这片区域。方位为真北顺时针，角度顺时针。"}
    if a.out:
        layout.save(a.out, lambda f: f.write(json.dumps(result, ensure_ascii=False, indent=1).encode()))
    shapes = shapes_of(shown)
    if a.geojson:
        data = {"type": "FeatureCollection", "attribution": overpass.COPYRIGHT, "features": shapes}
        layout.save(a.geojson, lambda f: f.write(json.dumps(data, ensure_ascii=False).encode()))
    if a.kml:
        layout.save(a.kml, lambda f: f.write(overpass.as_kml(shapes, "路口候选").encode()))
    return result


def shapes_of(rows):
    out = []
    for r in rows:
        roads = " / ".join(dict.fromkeys(str(a["road"]) for a in r["arms"] if a["road"]))
        out.append(overpass.feature("Point", [r["lon"], r["lat"]], {
            "name": f"{r['rank']} {roads}".strip(), "score": r["score"], "ok": r["ok"], "kind": r["kind"],
            "bearings": " ".join(f"{a['bearing_deg']:.0f}" for a in r["arms"])}))
        for a in r["arms"]:
            lat, lon = geo.project((r["lat"], r["lon"]), a["bearing_deg"], 40)
            out.append(overpass.feature("LineString", [[r["lon"], r["lat"]], [round(lon, 7), round(lat, 7)]], {
                "name": f"{r['rank']} {a['road'] or a['class']}", "class": a["class"], "flow": a["flow"]}))
    return out


def main():
    p = argparse.ArgumentParser(description=__doc__+" 离线运行。坐标 WGS84，先纬度后经度。")
    p.add_argument("network", type=Path, nargs="+", help="overpass.py 或 osm_extract.py 输出的路网 GeoJSON，可多个")
    p.add_argument("--shape", choices=list(SHAPES), help="tee 丁字，wye 三岔，cross 十字，offset-cross 错位十字，five 五岔，"
                   "roundabout 环岛，level-crossing 铁路平交")
    p.add_argument("--arms", type=int, help="岔路数。双向分离的一条路算一条")
    p.add_argument("--angles", type=float, nargs="+", help="从任一条岔路起，顺时针依次到下一条的夹角，合计 360")
    p.add_argument("--bearings", type=float, nargs="+", help="已知朝向时直接给各条岔路离开路口的真方位")
    p.add_argument("--tolerance", type=float, default=20, help="每条岔路允许偏多少度，默认 20")
    p.add_argument("--class", dest="roads_order", nargs="+", metavar="CLASS",
                   help="每条岔路的大小，顺序同角度：any、major、medium、minor、lane，或 primary,secondary 这样的 OSM 等级")
    p.add_argument("--flow", nargs="+", choices=FLOWS, help="每条岔路的通行：both 双向，in 只进路口，out 只出，"
                   "oneway 单行，dual 中间有隔离，any 不限")
    p.add_argument("--extra", type=int, default=0, help="允许地图上比照片多几条岔路，默认 0，如照片里被挡住的小路")
    p.add_argument("--near", action="append", metavar="KEY=VALUE:METRES", help="附近要有的地物，如 amenity=fuel:80，可重复。"
                   "地物要在输入文件里")
    p.add_argument("--second", type=float, nargs=2, metavar=("LO", "HI"), help="多少米内还有另一个路口，如 5 40")
    p.add_argument("--offset", type=float, nargs=2, default=[5, 60], metavar=("LO", "HI"), help="错位十字的两口相距几米，默认 5 60")
    p.add_argument("--side", choices=("left", "right"), help="错位十字：从一条支路开出来，对面支路在左边还是右边")
    p.add_argument("--diameter", type=float, nargs=2, metavar=("LO", "HI"), help="环岛直径，米")
    p.add_argument("--rail-angle", type=float, help="铁路平交时道路与铁轨的夹角，0–90 度")
    p.add_argument("--bbox", type=float, nargs=4, metavar=("S", "W", "N", "E"), help="只看这个范围内的路口，避开路网边缘被截断的路")
    p.add_argument("--roads", help=f"算作道路的 OSM 等级，逗号分隔，默认 {','.join(ROADS)}")
    p.add_argument("--include", help="在默认之外再加哪些，如 service,pedestrian")
    p.add_argument("--merge", type=float, default=45, help="双向分离道路的两个节点最远相距几米，默认 45")
    p.add_argument("--same", type=float, default=5, help="相距几米以内的节点直接算一个路口，默认 5")
    p.add_argument("--probe", type=float, default=30, help="用离路口几米处的位置定岔路方向，默认 30")
    p.add_argument("--stub", type=float, default=10, help="短于几米的断头路不算岔路，默认 10")
    p.add_argument("--near-miss", action="store_true", help="一并列出只差一个条件的路口，排在相符的后面")
    p.add_argument("--top", type=int, default=30, help="最多列几个，默认 30")
    p.add_argument("-o", "--out", type=Path, help="另存 JSON")
    p.add_argument("--geojson", type=Path, help="另存路口点和每条岔路的短线")
    p.add_argument("--kml", type=Path, help="同上，供 Google Earth 使用")
    a = p.parse_args()
    try:
        print(json.dumps(run(a), ensure_ascii=False, allow_nan=False, indent=1))
    except (ValueError, OSError, KeyError, TypeError, ArithmeticError) as exc:
        p.error(str(exc))


if __name__ == "__main__":
    sys.exit(main())
