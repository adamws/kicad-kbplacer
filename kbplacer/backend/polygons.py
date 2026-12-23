# SPDX-FileCopyrightText: 2026 adamws <adamws@users.noreply.github.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""How KiCad turns drawings and pads into polygons (`convert_basic_shapes_to_polygon`).

The board outline is made of vertices of these polygons, so to get the same outline as
with older versions arcs must have the same number of segments in the same places.
Polygons are always outside of the real shape (`ERROR_OUTSIDE`).
"""

from __future__ import annotations

import math
from typing import List, Optional, Sequence, Tuple

from ..geometry import round_half_away
from .model import (
    ARC,
    BEZIER,
    CIRCLE,
    ORIGIN,
    POLYGON,
    RECTANGLE,
    SEGMENT,
    Graphic,
    Pad,
    PadShape,
    Vector,
    rotate_vector,
)

# `ARC_LOW_DEF`, allowed distance between the polygon and the shape
ERROR = 20_000

Polygon = List[Vector]


def _segment_count(radius: int, angle: float = 360) -> int:
    radius = max(1, radius)
    # `acos` is not defined for circles smaller than the error
    relative_error = min(ERROR / radius, 2.0)
    increment = min(360 / 8, math.degrees(math.acos(1 - relative_error)) * 2)
    return max(2, round_half_away(abs(angle) / increment))


def _circle_segment_count(radius: int, minimum: int) -> int:
    # multiple of 8 to have vertices symmetric at 45 degrees
    return (max(minimum, _segment_count(radius)) + 7) // 8 * 8


def _radius_correction(radius: int, segments: int) -> int:
    """How much farther than middles of segments are their ends"""
    segments = max(3, segments)
    return round_half_away(abs(radius * (1 - 1 / math.cos(math.pi / segments))))


def circle_polygon(center: Vector, radius: int, min_segments: int = 0) -> Polygon:
    count = _circle_segment_count(radius, min_segments)
    delta = 360 / count
    corner = Vector(radius + _radius_correction(radius, count), 0)
    return [center + rotate_vector(corner, delta * (i + 0.5)) for i in range(count)]


def _clip(polygon: Polygon, limit: int, sign: int) -> Polygon:
    """Part of convex polygon where `sign * y <= limit`"""
    result: Polygon = []
    for i, current in enumerate(polygon):
        previous = polygon[i - 1]
        inside, was_inside = (sign * p.y <= limit for p in (current, previous))
        if inside != was_inside:
            ratio = (sign * limit - previous.y) / (current.y - previous.y)
            x = previous.x + ratio * (current.x - previous.x)
            result.append(Vector(round_half_away(x), sign * limit))
        if inside:
            result.append(current)
    return result


def oval_polygon(
    start: Vector, end: Vector, width: int, min_segments: int = 0
) -> Polygon:
    """Track-like shape"""
    radius = width // 2
    count = _circle_segment_count(radius, min_segments)
    delta = 360 / count
    radius += _radius_correction(radius, count)

    # `start` to the left
    if end.x < start.x:
        start, end = end, start
    length = round_half_away(math.hypot(*(end - start)))
    angles = [delta * (i + 0.5) for i in range(count // 2)]

    # horizontal one, starting at (0, 0)
    points = [Vector(length, radius)]
    for angle in angles:
        points.append(rotate_vector(Vector(0, radius), angle) + Vector(length, 0))
    points += [Vector(length, -radius), Vector(0, -radius)]
    points += [rotate_vector(Vector(0, -radius), angle) for angle in angles]
    points.append(Vector(0, radius))
    # sides must be exactly in distance of the half of the width
    points = _clip(_clip(points, width // 2, 1), width // 2, -1)

    rotation = -math.degrees(math.atan2(end.y - start.y, end.x - start.x))
    return [rotate_vector(p, rotation) + start for p in points]


def _arc_points(
    center: Tuple[float, float], radius: float, start_angle: float, angle: float
) -> Polygon:
    """Points outside of an arc, angles in radians"""
    segments = 2
    if radius >= ERROR:
        segments = _segment_count(round_half_away(radius), math.degrees(angle)) + 1
    in_circle = abs(round_half_away(segments * 2 * math.pi / angle))
    outer = radius + _radius_correction(round_half_away(radius), in_circle)
    delta = angle / segments
    steps = [(0.0, radius)]
    steps += [(i + 0.5, outer) for i in range(segments)]
    steps.append((segments, radius))
    return [
        Vector(
            round_half_away(center[0] + r * math.cos(start_angle + i * delta)),
            round_half_away(center[1] + r * math.sin(start_angle + i * delta)),
        )
        for i, r in steps
    ]


def _arc_center(
    start: Vector, mid: Vector, end: Vector
) -> Optional[Tuple[float, float]]:
    (ax, ay), (bx, by) = mid - start, end - start
    d = 2 * (ax * by - ay * bx)
    if d == 0:
        return None
    a, b = ax * ax + ay * ay, bx * bx + by * by
    return (start.x + (by * a - ay * b) / d, start.y + (ax * b - bx * a) / d)


def arc_polygon(start: Vector, mid: Vector, end: Vector, width: int) -> Polygon:
    """Without the inner side, it does not matter for a hull"""
    center = _arc_center(start, mid, end)
    chord = math.hypot(*(end - start))
    if center is None or chord == 0:
        return oval_polygon(start, end, width)
    distance = abs(
        (end.x - start.x) * (mid.y - start.y) - (end.y - start.y) * (mid.x - start.x)
    )
    if distance / chord <= 1:
        return oval_polygon(start, end, width)

    start_to_mid, start_to_end = mid - start, end - start
    if start_to_mid.x * start_to_end.y - start_to_mid.y * start_to_end.x < 0:
        start, end = end, start
    radius = math.hypot(start.x - center[0], start.y - center[1])
    start_angle = math.atan2(start.y - center[1], start.x - center[0])
    angle = math.atan2(end.y - center[1], end.x - center[0]) - start_angle
    angle %= 2 * math.pi
    half = width // 2
    return [
        *_arc_points(start, half, start_angle - math.pi, math.pi),
        *_arc_points(center, radius + half, start_angle, angle),
        *_arc_points(end, half, start_angle + angle, math.pi),
    ]


def _resize(vector: Vector, length: float) -> Vector:
    ratio = length / math.hypot(*vector)
    return Vector(round_half_away(vector.x * ratio), round_half_away(vector.y * ratio))


def _cross(a: Vector, b: Vector) -> int:
    return a.x * b.y - a.y * b.x


def _reflect(point: Vector, a: Vector, b: Vector) -> Vector:
    """Reflection in the line through `a` and `b`"""
    d = b - a
    t = ((point.x - a.x) * d.x + (point.y - a.y) * d.y) / (d.x * d.x + d.y * d.y)
    return Vector(
        round_half_away(2 * (a.x + t * d.x) - point.x),
        round_half_away(2 * (a.y + t * d.y) - point.y),
    )


def _corners_polygon(corners: Sequence[Tuple[Vector, int]]) -> Polygon:
    """Convex polygon with rounded corners, these are clockwise and with their radius.
    `CornerListToPolygon`"""
    result: Polygon = []
    for i, (corner, radius) in enumerate(corners):
        if not radius:
            result.append(corner)
            continue
        incoming = corner - corners[i - 1][0]
        outgoing = corners[(i + 1) % len(corners)][0] - corner
        to_center = Vector(-incoming.y, incoming.x)
        end_angle = math.degrees(
            math.atan2(
                _cross(incoming, outgoing),
                incoming.x * outgoing.x + incoming.y * outgoing.y,
            )
        )
        distance = radius * math.tan(math.radians(end_angle) / 2)
        start = corner - _resize(incoming, distance)
        center = start + _resize(to_center, radius)

        count = max(16, _segment_count(radius))
        delta = 360 / count
        last = end_angle
        while last > delta:
            last -= delta
        angle = (delta + last) / 2

        previous = start + _resize(to_center, -_radius_correction(radius, count))
        arm = previous - center
        end = corner
        # vertices are outside of the arc, so the first ones may be outside of the side
        while angle < end_angle:
            point = rotate_vector(arm, -angle) + center
            angle += delta
            if _cross(incoming, point - corner) > 0:
                step = point - previous
                t = _cross(corner - previous, incoming) / _cross(step, incoming)
                crossing = previous + Vector(
                    round_half_away(step.x * t), round_half_away(step.y * t)
                )
                result += [crossing, point]
                end = _reflect(crossing, corner, center)
                break
            end_angle -= delta
            previous = point
        while angle < end_angle:
            result.append(rotate_vector(arm, -angle) + center)
            angle += delta
        result.append(end)
    return result


def rounded_rectangle_polygon(
    center: Vector, size: Tuple[int, int], radius: int, angle: float = 0
) -> Polygon:
    w, h = size[0] // 2, size[1] // 2
    radius = min(radius, w, h)
    corners = [Vector(-w, -h), Vector(w, -h), Vector(w, h), Vector(-w, h)]
    polygon = _corners_polygon([(c, radius) for c in corners])
    return [rotate_vector(p, angle) + center for p in polygon]


def bezier_points(points: Sequence[Vector]) -> Polygon:
    count = 32
    result = []
    for i in range(count + 1):
        t = i / count
        weights = ((1 - t) ** 3, 3 * t * (1 - t) ** 2, 3 * t * t * (1 - t), t**3)
        x, y = (sum(w * p[axis] for w, p in zip(weights, points)) for axis in range(2))
        result.append(Vector(round_half_away(x), round_half_away(y)))
    return result


def _outline(points: Sequence[Vector], width: int) -> Polygon:
    return [
        p
        for i, corner in enumerate(points)
        for p in oval_polygon(points[i - 1], corner, width)
    ]


def graphic_points(graphic: Graphic) -> Polygon:
    """Vertices of all polygons of a drawing"""
    points, width = graphic.points, graphic.width
    if graphic.kind == SEGMENT:
        return oval_polygon(points[0], points[1], width)
    if graphic.kind == ARC:
        return arc_polygon(points[0], points[1], points[2], width)
    if graphic.kind == CIRCLE:
        # it does not matter that a ring has a hole
        radius = round_half_away(math.hypot(*(points[1] - points[0])))
        return circle_polygon(points[0], radius + width // 2)
    if graphic.kind == BEZIER:
        return _path(bezier_points(points), width)
    if graphic.kind == RECTANGLE and graphic.corner_radius:
        xs, ys = [p.x for p in points], [p.y for p in points]
        size = (max(xs) - min(xs) + width, max(ys) - min(ys) + width)
        center = Vector((max(xs) + min(xs)) // 2, (max(ys) + min(ys)) // 2)
        radius = graphic.corner_radius + width // 2
        return rounded_rectangle_polygon(center, size, radius)
    if graphic.kind in (RECTANGLE, POLYGON):
        # filled polygons are inflated by KiCad, that makes the same shape
        return _outline(points, width) if width or not graphic.filled else points
    msg = f"Unexpected graphic: {graphic.kind}"
    raise ValueError(msg)


def _path(points: Sequence[Vector], width: int) -> Polygon:
    return [p for a, b in zip(points, points[1:]) for p in oval_polygon(a, b, width)]


def pad_points(pad: Pad) -> Polygon:
    """Vertices of all polygons of a pad, including its hole"""
    result: Polygon = []
    for shape in pad.shapes.values():
        result += _pad_shape_points(pad, shape)
    w, h = pad.drill
    if w and h:
        result += _pad_oval(pad.position, w, h, pad.angle, 0)
    return result


def _pad_oval(
    position: Vector, w: int, h: int, angle: float, min_segments: int
) -> Polygon:
    half = min(w, h) // 2
    delta = rotate_vector(Vector(w // 2 - half, h // 2 - half), angle)
    return oval_polygon(position - delta, position + delta, half * 2, min_segments)


def _pad_shape_points(pad: Pad, shape: PadShape) -> Polygon:
    position = pad.position + rotate_vector(shape.offset, pad.angle)
    w, h = shape.size

    def _place(points: Sequence[Vector]) -> Polygon:
        return [rotate_vector(p, pad.angle) + position for p in points]

    if shape.kind in ("circle", "oval"):
        min_segments = 16
        if shape.kind == "circle" or w == h:
            return circle_polygon(position, w // 2, min_segments)
        return _pad_oval(position, w, h, pad.angle, min_segments)
    if shape.kind == "custom":
        points = rectangle_points(w, h)
        if shape.anchor == CIRCLE:
            points = circle_polygon(ORIGIN, w // 2)
        for primitive in shape.primitives:
            points = points + graphic_points(primitive)
        return _place(points)
    return _place(_corners_polygon(pad_corners(shape)))


def rectangle_points(w: int, h: int) -> Polygon:
    w, h = w // 2, h // 2
    return [Vector(-w, -h), Vector(w, -h), Vector(w, h), Vector(-w, h)]


def pad_corners(shape: PadShape) -> List[Tuple[Vector, int]]:
    """Corners, with radiuses, of not rotated pad which is a kind of rectangle"""
    corners = rectangle_points(*shape.size)
    if shape.kind == "trapezoid":
        dx, dy = (int(d / 2) for d in shape.trapezoid_delta)
        shifts = [Vector(dy, -dx), Vector(-dy, dx), Vector(dy, -dx), Vector(-dy, dx)]
        return [(c + s, 0) for c, s in zip(corners, shifts)]
    if shape.kind == "rect":
        return [(c, 0) for c in corners]
    radius = min(shape.corner_radius, *(s // 2 for s in shape.size))
    if shape.kind == "roundrect":
        return [(c, radius) for c in corners]
    # chamfered, corners which are not cut are rounded
    chamfer = round_half_away(shape.chamfer_ratio * min(shape.size))
    result: List[Tuple[Vector, int]] = []
    for i, corner in enumerate(corners):
        if not shape.chamfered[i]:
            result.append((corner, radius))
            continue
        for neighbour in (corners[i - 1], corners[(i + 1) % 4]):
            result.append((corner + _resize(neighbour - corner, chamfer), 0))
    return result
