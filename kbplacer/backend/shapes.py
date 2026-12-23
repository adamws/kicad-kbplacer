# SPDX-FileCopyrightText: 2026 adamws <adamws@users.noreply.github.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Shapes of items of the in-memory board, for checking collisions and connectivity.
The counterpart of ``swig_geometry``."""

from __future__ import annotations

from typing import List, Optional

from .. import connectivity
from ..geometry import (
    Capsule,
    Compound,
    Polygon,
    Shape,
    arc_points,
    circle,
    hit_test,
    polyline,
    rectangle,
    rotate_point,
)
from .model import (
    ARC,
    BEZIER,
    CIRCLE,
    NPTH,
    PTH,
    SEGMENT,
    VIA,
    Board,
    Graphic,
    Pad,
    PadShape,
    Track,
    Vector,
    get_net_code,
)
from .polygons import bezier_points, pad_corners


def _oval(center: Vector, w: float, h: float, angle: float) -> Capsule:
    half = abs(w - h) / 2
    end = (half, 0.0) if w > h else (0.0, half)
    return Capsule(
        rotate_point((-end[0], -end[1]), angle, center),
        rotate_point(end, angle, center),
        min(w, h) / 2,
    )


def _graphic_shape(graphic: Graphic) -> Shape:
    """Of a custom pad"""
    points, radius = graphic.points, graphic.width / 2
    if graphic.kind == SEGMENT:
        return Capsule(points[0], points[1], radius)
    if graphic.kind == ARC:
        return polyline(arc_points(points[0], points[1], points[2]), radius)
    if graphic.kind == BEZIER:
        return polyline(bezier_points(points), radius)
    if graphic.kind == CIRCLE:
        to_edge = points[1] - points[0]
        size = (to_edge.x**2 + to_edge.y**2) ** 0.5
        if graphic.filled:
            return circle(points[0], size + radius)
        (x, y), r = points[0], size
        half = [arc_points((x - r, y), (x, y + s * r), (x + r, y)) for s in (1, -1)]
        return polyline([*half[0], *reversed(half[1])], radius)
    if graphic.filled:
        return Polygon(tuple(points), radius=radius)
    return polyline([*points, points[0]], radius)


def _place(shape: Shape, angle: float, position: Vector) -> Shape:
    if isinstance(shape, Compound):
        parts = tuple(_place(s, angle, position) for s in shape.shapes)
        return Compound(parts)  # type: ignore[arg-type]
    if isinstance(shape, Capsule):
        a, b = (rotate_point(p, angle, position) for p in (shape.a, shape.b))
        return Capsule(a, b, shape.radius)
    points = tuple(rotate_point(p, angle, position) for p in shape.outline)
    return Polygon(points, radius=shape.radius)


def _copper_shape(pad: Pad, shape: PadShape) -> List[Shape]:
    x, y = rotate_point(shape.offset, pad.angle, pad.position)
    # as in KiCad, where it is rounded only for coordinates to be integers
    center = Vector(x, y)  # type: ignore[arg-type]
    w, h = shape.size
    if shape.kind == "circle":
        return [circle(center, w / 2)]
    if shape.kind == "oval":
        return [_oval(center, w, h, pad.angle)]
    if shape.kind == "rect":
        return [rectangle(center, (w, h), pad.angle)]
    if shape.kind == "roundrect":
        radius = min(shape.corner_radius, w / 2, h / 2)
        return [rectangle(center, (w, h), pad.angle, corner_radius=radius)]
    if shape.kind == "custom":
        anchor: Shape = rectangle((0, 0), (w, h))
        if shape.anchor == CIRCLE:
            anchor = circle((0, 0), w / 2)
        parts = [anchor, *map(_graphic_shape, shape.primitives)]
    else:
        # Trapezoid and chamfered rectangle. Corners which are not chamfered can be
        # rounded, that is ignored so the shape is a bit bigger than in KiCad
        parts = [Polygon(tuple(corner for corner, _ in pad_corners(shape)))]
    return [_place(part, pad.angle, center) for part in parts]


def pad_shape(pad: Pad, layer: Optional[int] = None) -> Shape:
    """Copper shape of ``pad`` on ``layer`` (default: the pad's layer), with its hole"""
    shapes = _copper_shape(pad, pad.shape(pad.main_layer if layer is None else layer))
    # SMD and connector pads can keep a stale drill size, only these have holes
    w, h = pad.drill
    if pad.attribute in (PTH, NPTH) and w > 0 and h > 0:
        shapes.append(_oval(pad.position, w, h, pad.angle))
    primitives = [
        p for s in shapes for p in (s.shapes if isinstance(s, Compound) else (s,))
    ]
    if len(primitives) == 1:
        return primitives[0]
    return Compound(tuple(primitives))


def track_shape(track: Track, layer: Optional[int] = None) -> Shape:
    """Shape of a track, arc or via"""
    if track.kind == VIA:
        layer = track.layer if layer is None else layer
        return circle(track.start, track.widths.get(layer, track.width) / 2)
    if track.kind == ARC:
        points = arc_points(track.start, track.mid, track.end)
        return polyline(points, track.width / 2)
    return Capsule(track.start, track.end, track.width / 2)


def is_inside_pad(pad: Pad, point: Vector) -> bool:
    return hit_test(pad_shape(pad), point)


def _is_on_copper_layer(pad: Pad) -> bool:
    """False for NPTH pad without annular ring, a bare hole"""
    if pad.attribute != NPTH:
        return bool(pad.layers)
    for shape in pad.shapes.values():
        if (
            shape.kind in ("circle", "oval")
            and shape.offset == (0, 0)
            and shape.size[0] <= pad.drill[0]
            and shape.size[1] <= pad.drill[1]
        ):
            return False
    return bool(pad.layers)


def connectivity_items(board: Board) -> List[connectivity.Item]:
    """The board's pads, tracks, arcs and vias, for :class:`Connectivity`."""
    kinds = {
        SEGMENT: connectivity.TRACK,
        ARC: connectivity.ARC,
        VIA: connectivity.VIA,
    }
    items: List[connectivity.Item] = []
    for track in board.tracks:
        layers = [track.layer]
        if track.kind == VIA:
            layers = list(range(track.layer, track.bottom_layer + 1))
        layers = [x for x in layers if x in board.copper_layers]
        if not layers:
            continue
        items.append(
            connectivity.Item(
                key=track.serial,
                kind=kinds[track.kind],
                net=get_net_code(track),
                shapes={layer: track_shape(track, layer) for layer in layers},
                layer=track.layer,
                start=track.start,
                end=(0, 0) if track.kind == VIA else track.end,
                width=0 if track.kind == VIA else track.width,
                fixed_net=track.is_free,
                obj=track,
            )
        )
    for footprint in board.footprints:
        for pad in footprint.pads:
            layers = [x for x in pad.layers if x in board.copper_layers]
            if not layers or not _is_on_copper_layer(pad):
                continue
            items.append(
                connectivity.Item(
                    key=pad.serial,
                    kind=connectivity.PAD,
                    net=get_net_code(pad),
                    shapes={layer: pad_shape(pad, layer) for layer in layers},
                    layer=pad.main_layer if pad.attribute == PTH else pad.layers[0],
                    start=pad.position,
                    fixed_net=True,
                    free_pad=pad.net.startswith("unconnected-(") and pad.pin_is_free,
                    obj=pad,
                )
            )
    return items


def _own_clearance(item: object) -> int:
    if not isinstance(item, Pad):
        assert isinstance(item, Track)
        board = item.board
        return max(board.netclass(item.net).clearance, board.rules.min_clearance)
    board = item.footprint.board
    is_hole = item.attribute == NPTH
    minimum = board.rules.hole_clearance if is_hole else board.rules.min_clearance
    override = item.clearance
    if override is None:
        override = item.footprint.clearance
    if override:
        return max(override, minimum)
    return minimum if is_hole else max(board.netclass(item.net).clearance, minimum)


def get_clearance(i1: object, i2: object) -> int:
    return max(_own_clearance(i1), _own_clearance(i2))


def get_track_width(board: Board, item: object) -> int:
    """Width of tracks according to the netclass of `item`"""
    assert isinstance(item, (Pad, Track))
    return board.netclass(item.net).track_width
