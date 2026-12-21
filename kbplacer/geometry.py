# SPDX-FileCopyrightText: 2026 adamws <adamws@users.noreply.github.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Backend-neutral 2D geometry: collision with clearance, hit tests, convex hull
and offsetting of convex polygons.

Nothing here imports ``pcbnew`` or ``kipy``. Coordinates are plain numbers in
KiCad internal units (nanometres).

Every shape is a *core* (a point, a segment or a polygon with holes) grown by
a ``radius`` (Minkowski sum with a disc). That covers what kbplacer needs exactly:

- circle (via, round pad): a point with radius,
- capsule (track, oval pad or hole): a segment with radius,
- rectangle, polygon: a polygon with radius 0,
- rounded rectangle: the inner rectangle with the corner radius.

Collision follows KiCad's ``SHAPE::Collide(shape, clearance)``: two shapes
collide when the distance between their outlines is strictly less than the
clearance, or when they overlap.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Iterable, List, Sequence, Tuple, Union

Point = Tuple[float, float]
BBox = Tuple[float, float, float, float]  # min x, min y, max x, max y


@dataclass(frozen=True)
class Capsule:
    """Segment ``a``–``b`` grown by ``radius``. ``a == b`` is a circle."""

    a: Point
    b: Point
    radius: float = 0.0

    @property
    def bbox(self) -> BBox:
        r = self.radius
        return (
            min(self.a[0], self.b[0]) - r,
            min(self.a[1], self.b[1]) - r,
            max(self.a[0], self.b[0]) + r,
            max(self.a[1], self.b[1]) + r,
        )


@dataclass(frozen=True)
class Polygon:
    """Simple polygon (any winding) with optional holes, grown by ``radius``."""

    outline: Tuple[Point, ...]
    holes: Tuple[Tuple[Point, ...], ...] = ()
    radius: float = 0.0
    bbox: BBox = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        if len(self.outline) < 3:
            msg = "Polygon needs at least 3 points"
            raise ValueError(msg)
        xs = [p[0] for p in self.outline]
        ys = [p[1] for p in self.outline]
        r = self.radius
        object.__setattr__(
            self, "bbox", (min(xs) - r, min(ys) - r, max(xs) + r, max(ys) + r)
        )

    def rings(self) -> Iterable[Tuple[Point, ...]]:
        yield self.outline
        yield from self.holes

    def edges(self) -> Iterable[Tuple[Point, Point]]:
        for ring in self.rings():
            n = len(ring)
            for i in range(n):
                yield ring[i], ring[(i + 1) % n]


Primitive = Union[Capsule, Polygon]


@dataclass(frozen=True)
class Compound:
    """Union of primitives, e.g. a pad and its hole."""

    shapes: Tuple[Primitive, ...]
    bbox: BBox = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        if not self.shapes:
            msg = "Compound needs at least one shape"
            raise ValueError(msg)
        boxes = [s.bbox for s in self.shapes]
        object.__setattr__(
            self,
            "bbox",
            (
                min(b[0] for b in boxes),
                min(b[1] for b in boxes),
                max(b[2] for b in boxes),
                max(b[3] for b in boxes),
            ),
        )


Shape = Union[Capsule, Polygon, Compound]


def circle(center: Point, radius: float) -> Capsule:
    return Capsule(center, center, radius)


def rectangle(
    center: Point,
    size: Tuple[float, float],
    angle_deg: float = 0.0,
    corner_radius: float = 0.0,
) -> Polygon:
    """Rectangle of ``size`` centred at ``center`` and rotated counter-clockwise
    by ``angle_deg`` as seen on screen (KiCad's y axis points down), optionally
    with rounded corners."""
    hw = size[0] / 2 - corner_radius
    hh = size[1] / 2 - corner_radius
    corners = [(-hw, -hh), (hw, -hh), (hw, hh), (-hw, hh)]
    return Polygon(
        tuple(rotate_point(c, angle_deg, center) for c in corners),
        radius=corner_radius,
    )


def rotate_point(p: Point, angle_deg: float, origin: Point = (0.0, 0.0)) -> Point:
    """Rotate ``p`` around ``origin``, counter-clockwise on screen (y down), like
    KiCad's ``RotatePoint`` with a positive angle. ``p`` is relative to ``origin``
    when ``origin`` is not given."""
    angle_deg %= 360
    if angle_deg == 0:
        c, s = 1.0, 0.0
    elif angle_deg == 90:
        c, s = 0.0, 1.0
    elif angle_deg == 180:
        c, s = -1.0, 0.0
    elif angle_deg == 270:
        c, s = 0.0, -1.0
    else:
        rad = math.radians(angle_deg)
        c, s = math.cos(rad), math.sin(rad)
    x, y = p
    return (origin[0] + x * c + y * s, origin[1] - x * s + y * c)


def arc_points(
    start: Point, mid: Point, end: Point, max_error: float = 100
) -> List[Point]:
    """Polyline through an arc given by three points, with chords no further
    than ``max_error`` from the arc. Collinear points give the straight line."""
    ax, ay = start
    bx, by = mid
    cx, cy = end
    d = 2 * (ax * (by - cy) + bx * (cy - ay) + cx * (ay - by))
    if d == 0:
        return [start, end]
    ux = (
        (ax * ax + ay * ay) * (by - cy)
        + (bx * bx + by * by) * (cy - ay)
        + (cx * cx + cy * cy) * (ay - by)
    ) / d
    uy = (
        (ax * ax + ay * ay) * (cx - bx)
        + (bx * bx + by * by) * (ax - cx)
        + (cx * cx + cy * cy) * (bx - ax)
    ) / d
    radius = math.hypot(ax - ux, ay - uy)
    a0 = math.atan2(ay - uy, ax - ux)
    am = math.atan2(by - uy, bx - ux)
    a1 = math.atan2(cy - uy, cx - ux)
    # sweep from start to end through mid
    sweep = (a1 - a0) % (2 * math.pi)
    if (am - a0) % (2 * math.pi) > sweep:
        sweep -= 2 * math.pi
    if radius <= max_error:
        step_count = 1
    else:
        max_step = 2 * math.acos(1 - max_error / radius)
        step_count = max(1, math.ceil(abs(sweep) / max_step))
    points = [start]
    for i in range(1, step_count):
        a = a0 + sweep * i / step_count
        points.append((ux + radius * math.cos(a), uy + radius * math.sin(a)))
    points.append(end)
    return points


def polyline(points: Sequence[Point], radius: float) -> Shape:
    """Chain of capsules, e.g. a track arc."""
    if len(points) == 2:  # noqa: PLR2004
        return Capsule(points[0], points[1], radius)
    return Compound(tuple(Capsule(a, b, radius) for a, b in zip(points, points[1:])))


# --- distances -----------------------------------------------------------------


def _cross(o: Point, a: Point, b: Point) -> float:
    return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])


def _on_segment(p: Point, a: Point, b: Point) -> bool:
    return min(a[0], b[0]) <= p[0] <= max(a[0], b[0]) and min(a[1], b[1]) <= p[
        1
    ] <= max(a[1], b[1])


def segments_intersect(a1: Point, a2: Point, b1: Point, b2: Point) -> bool:
    d1 = _cross(b1, b2, a1)
    d2 = _cross(b1, b2, a2)
    d3 = _cross(a1, a2, b1)
    d4 = _cross(a1, a2, b2)
    if ((d1 > 0 and d2 < 0) or (d1 < 0 and d2 > 0)) and (
        (d3 > 0 and d4 < 0) or (d3 < 0 and d4 > 0)
    ):
        return True
    return (
        (d1 == 0 and _on_segment(a1, b1, b2))
        or (d2 == 0 and _on_segment(a2, b1, b2))
        or (d3 == 0 and _on_segment(b1, a1, a2))
        or (d4 == 0 and _on_segment(b2, a1, a2))
    )


def point_segment_distance(p: Point, a: Point, b: Point) -> float:
    dx, dy = b[0] - a[0], b[1] - a[1]
    length_sq = dx * dx + dy * dy
    if length_sq == 0:
        return math.hypot(p[0] - a[0], p[1] - a[1])
    t = ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / length_sq
    t = max(0.0, min(1.0, t))
    return math.hypot(p[0] - (a[0] + t * dx), p[1] - (a[1] + t * dy))


def segment_segment_distance(a1: Point, a2: Point, b1: Point, b2: Point) -> float:
    if segments_intersect(a1, a2, b1, b2):
        return 0.0
    return min(
        point_segment_distance(a1, b1, b2),
        point_segment_distance(a2, b1, b2),
        point_segment_distance(b1, a1, a2),
        point_segment_distance(b2, a1, a2),
    )


def _point_in_ring(p: Point, ring: Sequence[Point]) -> bool:
    """Even-odd rule. Points on the boundary may go either way; callers that
    care also check the boundary distance."""
    x, y = p
    inside = False
    n = len(ring)
    for i in range(n):
        x1, y1 = ring[i]
        x2, y2 = ring[(i + 1) % n]
        if (y1 > y) != (y2 > y):
            xi = x1 + (y - y1) * (x2 - x1) / (y2 - y1)
            if x < xi:
                inside = not inside
    return inside


def point_in_polygon_core(p: Point, polygon: Polygon) -> bool:
    if not _point_in_ring(p, polygon.outline):
        return False
    return not any(_point_in_ring(p, h) for h in polygon.holes)


def _core_distance(s1: Primitive, s2: Primitive) -> float:
    """Distance between the cores of two primitives, ignoring their radius;
    0 when they overlap."""
    if isinstance(s1, Capsule) and isinstance(s2, Capsule):
        return segment_segment_distance(s1.a, s1.b, s2.a, s2.b)
    if isinstance(s1, Capsule):
        s1, s2 = s2, s1
    assert isinstance(s1, Polygon)
    if isinstance(s2, Capsule):
        if point_in_polygon_core(s2.a, s1) or point_in_polygon_core(s2.b, s1):
            return 0.0
        return min(
            segment_segment_distance(s2.a, s2.b, e1, e2) for e1, e2 in s1.edges()
        )
    if point_in_polygon_core(s2.outline[0], s1) or point_in_polygon_core(
        s1.outline[0], s2
    ):
        return 0.0
    return min(
        segment_segment_distance(a1, a2, b1, b2)
        for a1, a2 in s1.edges()
        for b1, b2 in s2.edges()
    )


def _primitives(shape: Shape) -> Tuple[Primitive, ...]:
    return shape.shapes if isinstance(shape, Compound) else (shape,)


def _bbox_gap(b1: BBox, b2: BBox) -> float:
    dx = max(b1[0] - b2[2], b2[0] - b1[2], 0.0)
    dy = max(b1[1] - b2[3], b2[1] - b1[3], 0.0)
    return max(dx, dy)


def distance(s1: Shape, s2: Shape) -> float:
    """Distance between the outlines of two shapes, 0 when they overlap."""
    best = math.inf
    for p1 in _primitives(s1):
        for p2 in _primitives(s2):
            d = _core_distance(p1, p2) - p1.radius - p2.radius
            best = min(best, max(d, 0.0))
            if best == 0.0:
                return best
    return best


def _within(d: float, clearance: float) -> bool:
    # KiCad: closer than the clearance collides, exactly at it doesn't;
    # with no clearance, touching collides
    return d < clearance if clearance > 0 else d <= 0


def collide(s1: Shape, s2: Shape, clearance: float = 0) -> bool:
    """True when ``s1`` and ``s2`` overlap or are closer than ``clearance``."""
    if not _within(_bbox_gap(s1.bbox, s2.bbox), clearance):
        return False
    for p1 in _primitives(s1):
        for p2 in _primitives(s2):
            if not _within(_bbox_gap(p1.bbox, p2.bbox), clearance):
                continue
            if _within(_core_distance(p1, p2) - p1.radius - p2.radius, clearance):
                return True
    return False


def hit_test(shape: Shape, point: Point, accuracy: float = 0) -> bool:
    """True when ``point`` is inside ``shape`` or within ``accuracy`` of it."""
    return collide(shape, Capsule(point, point), accuracy)


# --- polygons --------------------------------------------------------------------


def convex_hull(points: Iterable[Point]) -> List[Point]:
    """Convex hull of a set of 2D points.

    Returns the vertices of the hull in counter-clockwise order (in a y-up
    frame), starting from the lexicographically smallest point. Collinear
    points are dropped. Andrew's monotone chain, O(n log n).

    Source: https://algorithmist.com/wiki/Monotone_chain_convex_hull.py
    """
    pts = sorted(set(points))
    if len(pts) <= 1:
        return pts

    lower: List[Point] = []
    for p in pts:
        while len(lower) >= 2 and _cross(lower[-2], lower[-1], p) <= 0:
            lower.pop()
        lower.append(p)

    upper: List[Point] = []
    for p in reversed(pts):
        while len(upper) >= 2 and _cross(upper[-2], upper[-1], p) <= 0:
            upper.pop()
        upper.append(p)

    return lower[:-1] + upper[:-1]


def round_half_away(v: float) -> int:
    return int(math.floor(v + 0.5)) if v >= 0 else -int(math.floor(-v + 0.5))


def _line_intersection(
    p1: Point, d1: Point, p2: Point, d2: Point
) -> Tuple[float, float]:
    """Intersection of lines ``p1 + t*d1`` and ``p2 + s*d2``."""
    denom = d1[0] * d2[1] - d1[1] * d2[0]
    t = ((p2[0] - p1[0]) * d2[1] - (p2[1] - p1[1]) * d2[0]) / denom
    return (p1[0] + t * d1[0], p1[1] + t * d1[1])


def _signed_area(points: Sequence[Point]) -> float:
    n = len(points)
    return (
        sum(
            points[i][0] * points[(i + 1) % n][1]
            - points[(i + 1) % n][0] * points[i][1]
            for i in range(n)
        )
        / 2
    )


def inflate_convex_chamfer(
    points: Sequence[Point], delta: float
) -> List[Tuple[int, int]]:
    """Grow a convex polygon by ``delta`` with every corner chamfered.

    Matches KiCad's ``SHAPE_POLY_SET::Inflate`` with
    ``CORNER_STRATEGY_CHAMFER_ALL_CORNERS``, which is Clipper's square join: each
    corner is cut by the line perpendicular to its bisector at ``delta`` from the
    original vertex. Like Clipper2 (KiCad >= 8), turns under ~2.5 degrees get a
    mitre instead. Output points are rounded to integers, in the input's winding
    order, starting at the first input vertex.
    """
    n = len(points)
    if n < 3 or delta == 0:
        return [(round_half_away(x), round_half_away(y)) for x, y in points]
    if delta < 0:
        msg = "Use deflate_convex for negative offsets"
        raise ValueError(msg)
    # outward normals: for a positively oriented ring (signed area > 0) in this
    # x/y frame, the outward normal of edge (dx, dy) is (dy, -dx)
    sign = 1.0 if _signed_area(points) > 0 else -1.0
    normals = []
    for i in range(n):
        a, b = points[i], points[(i + 1) % n]
        dx, dy = b[0] - a[0], b[1] - a[1]
        length = math.hypot(dx, dy)
        normals.append((sign * dy / length, -sign * dx / length))

    result: List[Tuple[int, int]] = []
    for j in range(n):
        k = j - 1  # previous edge ends at vertex j, edge j starts there
        nk, nj = normals[k], normals[j]
        v = points[j]
        cos_a = nk[0] * nj[0] + nk[1] * nj[1]
        if cos_a > 0.999:  # noqa: PLR2004
            # nearly straight: miter, i.e. intersection of the two offset edges
            bis = (nk[0] + nj[0], nk[1] + nj[1])
            scale = delta / (1 + cos_a)
            p = (v[0] + bis[0] * scale, v[1] + bis[1] * scale)
            result.append((round_half_away(p[0]), round_half_away(p[1])))
            continue
        bx, by = nk[0] + nj[0], nk[1] + nj[1]
        bl = math.hypot(bx, by)
        bx, by = bx / bl, by / bl
        q = (v[0] + bx * delta, v[1] + by * delta)
        chamfer_dir = (-by, bx)
        p1 = _line_intersection(
            q,
            chamfer_dir,
            (v[0] + nk[0] * delta, v[1] + nk[1] * delta),
            (-nk[1], nk[0]),
        )
        p2 = _line_intersection(
            q,
            chamfer_dir,
            (v[0] + nj[0] * delta, v[1] + nj[1] * delta),
            (-nj[1], nj[0]),
        )
        result.append((round_half_away(p1[0]), round_half_away(p1[1])))
        result.append((round_half_away(p2[0]), round_half_away(p2[1])))
    return result


def deflate_convex(points: Sequence[Point], delta: float) -> List[Tuple[int, int]]:
    """Shrink a convex polygon by ``delta`` (> 0).

    Every edge moves inward by ``delta``, corners are where adjacent moved
    edges meet, and edges that vanish are dropped: the exact half-plane
    intersection. KiCad's ``SHAPE_POLY_SET::Deflate`` goes through Clipper, which
    rounds the moved edges to integers first; where edges are nearly parallel
    that moves its corners by up to ~100 nm and can keep or drop a tiny edge.
    This doesn't try to reproduce that. Returns an empty list when nothing is
    left; otherwise integer points in the input's winding order.
    """
    if delta < 0:
        msg = "Use inflate_convex_chamfer for positive offsets"
        raise ValueError(msg)
    pts = list(points)
    reversed_input = _signed_area(pts) < 0
    if reversed_input:
        pts.reverse()

    # clip the polygon by each edge moved inward (interior is on the left
    # of every edge of a positively oriented ring)
    poly: List[Point] = list(pts)
    n = len(pts)
    for i in range(n):
        a, b = pts[i], pts[(i + 1) % n]
        dx, dy = b[0] - a[0], b[1] - a[1]
        length = math.hypot(dx, dy)
        origin = (a[0] - dy / length * delta, a[1] + dx / length * delta)
        tip = (origin[0] + dx, origin[1] + dy)
        clipped: List[Point] = []
        m = len(poly)
        for j in range(m):
            cur, nxt = poly[j], poly[(j + 1) % m]
            cur_in = _cross(origin, tip, cur) >= 0
            nxt_in = _cross(origin, tip, nxt) >= 0
            if cur_in:
                clipped.append(cur)
            if cur_in != nxt_in:
                clipped.append(
                    _line_intersection(
                        origin, (dx, dy), cur, (nxt[0] - cur[0], nxt[1] - cur[1])
                    )
                )
        poly = clipped
        if len(poly) < 3:
            return []

    result: List[Tuple[int, int]] = []
    for x, y in poly:
        q = (round_half_away(x), round_half_away(y))
        if not result or result[-1] != q:
            result.append(q)
    while len(result) > 1 and result[0] == result[-1]:
        result.pop()
    if len(result) < 3:
        return []
    if reversed_input:
        result.reverse()
    return result
