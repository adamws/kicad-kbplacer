# SPDX-FileCopyrightText: 2026 adamws <adamws@users.noreply.github.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Geometry used by the router and the board outline, chosen by KiCad version.

- KiCad < 10: :class:`KicadGeometry`, KiCad's own shapes through SWIG
  (``GetEffectiveShape``, ``SHAPE::Collide``, ``SHAPE_POLY_SET``). It is C++ and
  faster, and these versions will never lose SWIG.
- KiCad >= 10: :class:`PythonGeometry`, :mod:`kbplacer.geometry` on shapes read
  from the board. SWIG ``pcbnew`` goes away in KiCad 11, so this is the only
  option there; KiCad 10 is where it gets used and tested while SWIG still
  exists to compare against.

Both expose the same operations, so callers are written once.
"""

from __future__ import annotations

from typing import Any, List, Optional, Sequence, Tuple, Union

import pcbnew

from . import geometry
from .geometry import Point
from .swig_geometry import (
    KICAD_VERSION,
    footprint_hull,
    item_shape,
    pad_shape,
    track_shape,
)

PYTHON_GEOMETRY_SINCE = (10, 0, 0)

Shape = Any  # pcbnew.SHAPE / SHAPE_POLY_SET or geometry.Shape, per implementation


def _effective_shape(item: pcbnew.BOARD_ITEM) -> pcbnew.SHAPE:
    if KICAD_VERSION < (9, 0, 0):
        return item.GetEffectiveShape()
    return item.GetEffectiveShape(item.GetLayer())


def _collides_with_tracks(item: pcbnew.BOARD_ITEM) -> bool:
    return item.Type() in (
        pcbnew.PCB_PAD_T,
        pcbnew.PCB_TRACE_T,
        pcbnew.PCB_ARC_T,
        pcbnew.PCB_VIA_T,
    )


class KicadGeometry:
    """KiCad's own geometry through SWIG."""

    name = "kicad"

    def track(self, track: pcbnew.PCB_TRACK) -> Shape:
        return _effective_shape(track)

    def pad(self, pad: pcbnew.PAD) -> Shape:
        return _effective_shape(pad)

    def item(self, item: pcbnew.BOARD_ITEM) -> Optional[Shape]:
        """Shape of a pad, track, arc or via; ``None`` for anything else."""
        return _effective_shape(item) if _collides_with_tracks(item) else None

    def footprint_hull(self, footprint: pcbnew.FOOTPRINT) -> Optional[Shape]:
        return footprint.GetBoundingHull()

    def collide(self, s1: Shape, s2: Shape, clearance: int = 0) -> bool:
        return s1.Collide(s2, clearance)

    def pad_hit_test(
        self, pad: pcbnew.PAD, shape: Shape, point: pcbnew.VECTOR2I
    ) -> bool:
        return pad.HitTest(point)

    def offset_outline(
        self, points: Sequence[Point], delta: int
    ) -> List[Tuple[int, int]]:
        """Grow (``delta`` > 0) or shrink a closed polygon, corners chamfered."""
        line = pcbnew.SHAPE_LINE_CHAIN()
        for x, y in points:
            line.Append(int(x), int(y))
        line.SetClosed(True)
        outline = pcbnew.SHAPE_POLY_SET()
        outline.AddOutline(line)
        if delta > 0:
            if KICAD_VERSION < (8, 0, 0):
                outline.Inflate(delta, 10, pcbnew.SHAPE_POLY_SET.CHAMFER_ALL_CORNERS)
            else:
                outline.Inflate(delta, pcbnew.CORNER_STRATEGY_CHAMFER_ALL_CORNERS, 0)
        elif delta < 0:
            if KICAD_VERSION < (8, 0, 0):
                outline.Deflate(-delta, 10, pcbnew.SHAPE_POLY_SET.CHAMFER_ALL_CORNERS)
            else:
                outline.Deflate(-delta, pcbnew.CORNER_STRATEGY_CHAMFER_ALL_CORNERS, 0)
        result: List[Tuple[int, int]] = []
        for i in range(outline.OutlineCount()):
            result.extend((p.x, p.y) for p in outline.Outline(i).CPoints())
        return result


class PythonGeometry:
    """Backend-independent geometry (:mod:`kbplacer.geometry`)."""

    name = "python"

    def track(self, track: pcbnew.PCB_TRACK) -> Shape:
        return track_shape(track)

    def pad(self, pad: pcbnew.PAD) -> Shape:
        return pad_shape(pad)

    def item(self, item: pcbnew.BOARD_ITEM) -> Optional[Shape]:
        """Shape of a pad, track, arc or via; ``None`` for anything else."""
        return item_shape(item)

    def footprint_hull(self, footprint: pcbnew.FOOTPRINT) -> Optional[Shape]:
        return footprint_hull(footprint)

    def collide(self, s1: Shape, s2: Shape, clearance: int = 0) -> bool:
        return geometry.collide(s1, s2, clearance)

    def pad_hit_test(
        self, pad: pcbnew.PAD, shape: Shape, point: pcbnew.VECTOR2I
    ) -> bool:
        return geometry.hit_test(shape, (point.x, point.y))

    def offset_outline(
        self, points: Sequence[Point], delta: int
    ) -> List[Tuple[int, int]]:
        """Grow (``delta`` > 0) or shrink a closed convex polygon, corners
        chamfered."""
        if delta > 0:
            return geometry.inflate_convex_chamfer(points, delta)
        if delta < 0:
            return geometry.deflate_convex(points, -delta)
        return [(int(x), int(y)) for x, y in points]


Geometry = Union[KicadGeometry, PythonGeometry]


def geometry_for(version: Tuple[int, ...]) -> Geometry:
    if version >= PYTHON_GEOMETRY_SINCE:
        return PythonGeometry()
    return KicadGeometry()


GEOMETRY: Geometry = geometry_for(KICAD_VERSION)
