# SPDX-FileCopyrightText: 2026 adamws <adamws@users.noreply.github.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Conversion of ``pcbnew`` items into :mod:`kbplacer.geometry` shapes.

This is the only module that knows how SWIG objects map to geometry. With the
IPC migration it moves into the SWIG backend, and the IPC backend gets its
own counterpart.

The shapes are only used on KiCad >= 10 (see ``geometry_backend``), so the
pad accessors assume per-layer padstacks (KiCad >= 9). Only
``footprint_hull_points`` runs on every version.
"""

from __future__ import annotations

import re
from typing import List, Optional, Tuple

import pcbnew

from .geometry import (
    Capsule,
    Compound,
    Polygon,
    Shape,
    arc_points,
    circle,
    polyline,
    rectangle,
    rotate_point,
)

# not `board_modifier.KICAD_VERSION`: board_modifier imports this module
# (through geometry_backend)
_version_match = re.search(r"(\d+)\.(\d+)\.(\d+)", pcbnew.Version())
KICAD_VERSION = tuple(map(int, _version_match.groups())) if _version_match else ()


def footprint_hull_points(footprint: pcbnew.FOOTPRINT) -> List[Tuple[int, int]]:
    """Vertices of the footprint's bounding hull (``GetBoundingHull``)."""
    hull = footprint.GetBoundingHull()
    points: List[Tuple[int, int]] = []
    for i in range(hull.OutlineCount()):
        points.extend((p.x, p.y) for p in hull.Outline(i).CPoints())
    return points


def footprint_hull(footprint: pcbnew.FOOTPRINT) -> Optional[Polygon]:
    points = footprint_hull_points(footprint)
    if len(points) < 3:  # noqa: PLR2004
        return None
    return Polygon(tuple(points))


def _unfractured(poly_set: pcbnew.SHAPE_POLY_SET) -> pcbnew.SHAPE_POLY_SET:
    """Copy with holes as holes. Pad polygons come fractured: each hole is
    joined to the outline by a zero-width slit, which would count as copper."""
    copy = pcbnew.SHAPE_POLY_SET(poly_set)
    copy.Unfracture()
    return copy


def _poly_set_shapes(poly_set: pcbnew.SHAPE_POLY_SET) -> List[Polygon]:
    poly_set = _unfractured(poly_set)
    shapes = []
    for i in range(poly_set.OutlineCount()):
        outline = tuple((p.x, p.y) for p in poly_set.Outline(i).CPoints())
        holes = tuple(
            tuple((p.x, p.y) for p in poly_set.Hole(i, h).CPoints())
            for h in range(poly_set.HoleCount(i))
        )
        if len(outline) >= 3:  # noqa: PLR2004
            shapes.append(Polygon(outline, holes))
    return shapes


def pad_shape(pad: pcbnew.PAD, layer: Optional[int] = None) -> Shape:
    """Copper shape of ``pad`` on ``layer`` (default: the pad's layer), the
    pure-Python counterpart of ``GetEffectiveShape``."""
    if layer is None:
        layer = pad.GetLayer()
    kind = pad.GetShape(layer)
    size = pad.GetSize(layer)
    offset = pad.GetOffset(layer)
    pos = pad.GetPosition()
    angle = pad.GetOrientationDegrees()
    center = rotate_point((offset.x, offset.y), angle, (pos.x, pos.y))
    w, h = size.x, size.y

    shapes: List[Shape] = []
    if kind == pcbnew.PAD_SHAPE_CIRCLE:
        shapes.append(circle(center, w / 2))
    elif kind == pcbnew.PAD_SHAPE_OVAL:
        shapes.append(_oval(center, w, h, angle))
    elif kind == pcbnew.PAD_SHAPE_RECT:
        shapes.append(rectangle(center, (w, h), angle))
    elif kind == pcbnew.PAD_SHAPE_ROUNDRECT:
        r = min(pad.GetRoundRectCornerRadius(layer), w / 2, h / 2)
        shapes.append(rectangle(center, (w, h), angle, corner_radius=r))
    else:
        # trapezoid, chamfered rectangle, custom: polygons from KiCad
        polygon = pad.GetEffectivePolygon(layer, pcbnew.ERROR_INSIDE)
        shapes.extend(_poly_set_shapes(polygon))

    # SMD and connector pads can keep a stale drill size, only these have holes
    has_hole = pad.GetAttribute() in (pcbnew.PAD_ATTRIB_PTH, pcbnew.PAD_ATTRIB_NPTH)
    drill = pad.GetDrillSize()
    if has_hole and drill.x > 0 and drill.y > 0:
        shapes.append(_oval((pos.x, pos.y), drill.x, drill.y, angle))

    primitives = [
        p for s in shapes for p in (s.shapes if isinstance(s, Compound) else (s,))
    ]
    if len(primitives) == 1:
        return primitives[0]
    return Compound(tuple(primitives))


def _oval(center: Tuple[float, float], w: float, h: float, angle: float) -> Capsule:
    if w == h:
        return circle(center, w / 2)
    if w > h:
        half = (w - h) / 2
        a, b, r = (-half, 0.0), (half, 0.0), h / 2
    else:
        half = (h - w) / 2
        a, b, r = (0.0, -half), (0.0, half), w / 2
    return Capsule(rotate_point(a, angle, center), rotate_point(b, angle, center), r)


def track_shape(track: pcbnew.PCB_TRACK, layer: Optional[int] = None) -> Shape:
    """Shape of a track, arc or via, the pure-Python counterpart of
    ``GetEffectiveShape``."""
    kind = track.Type()
    if kind == pcbnew.PCB_VIA_T:
        via = track.Cast()
        if layer is None:
            layer = via.GetLayer()
        width = via.GetWidth(layer)
        pos = via.GetPosition()
        return circle((pos.x, pos.y), width / 2)
    start, end = track.GetStart(), track.GetEnd()
    radius = track.GetWidth() / 2
    if kind == pcbnew.PCB_ARC_T:
        arc = track.Cast()
        mid = arc.GetMid()
        return polyline(
            arc_points((start.x, start.y), (mid.x, mid.y), (end.x, end.y)), radius
        )
    return Capsule((start.x, start.y), (end.x, end.y), radius)


def item_shape(item: pcbnew.BOARD_ITEM) -> Optional[Shape]:
    """Shape of a pad, track, arc or via on its own layer; ``None`` for items
    kbplacer doesn't collide with (zones)."""
    kind = item.Type()
    if kind == pcbnew.PCB_PAD_T:
        return pad_shape(pcbnew.Cast_to_PAD(item))
    if kind in (pcbnew.PCB_TRACE_T, pcbnew.PCB_ARC_T, pcbnew.PCB_VIA_T):
        return track_shape(item.Cast())
    return None
