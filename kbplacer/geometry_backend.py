# SPDX-FileCopyrightText: 2026 adamws <adamws@users.noreply.github.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Geometry and connectivity used by the router and the board outline, chosen
by KiCad version.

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
from .connectivity import PAD, TRACK_KINDS, Connectivity
from .geometry import Point
from .kicad_version import KICAD_VERSION
from .swig_geometry import (
    connectivity_items,
    footprint_hull,
    pad_shape,
    track_shape,
)

PYTHON_GEOMETRY_SINCE = (10, 0, 0)

Shape = Any  # pcbnew.SHAPE / SHAPE_POLY_SET or geometry.Shape, per implementation


def _effective_shape(item: pcbnew.BOARD_ITEM) -> pcbnew.SHAPE:
    if KICAD_VERSION < (9, 0, 0):
        return item.GetEffectiveShape()
    return item.GetEffectiveShape(item.GetLayer())


class KicadConnectivity:
    """KiCad's ``CONNECTIVITY_DATA`` of the board as it is now."""

    def __init__(self, board: pcbnew.BOARD) -> None:
        # also gives nets to the tracks and vias connected to pads
        board.BuildConnectivity()
        self._data = board.GetConnectivity()

    def connected_tracks(self, item: pcbnew.BOARD_CONNECTED_ITEM) -> List[Any]:
        return list(self._data.GetConnectedTracks(item))

    def connected_pads(self, item: pcbnew.BOARD_CONNECTED_ITEM) -> List[Any]:
        return list(self._data.GetConnectedPads(item))

    def is_dangling(self, track: pcbnew.PCB_TRACK) -> bool:
        if KICAD_VERSION >= (7, 0, 7):
            return self._data.TestTrackEndpointDangling(track, False)
        return self._data.TestTrackEndpointDangling(track)


class PythonConnectivity:
    """:mod:`kbplacer.connectivity` of the board as it is now. Answers with the
    board's objects, as ``CONNECTIVITY_DATA`` does, and like KiCad's gives
    nets to the tracks and vias it connects to pads."""

    def __init__(self, board: pcbnew.BOARD) -> None:
        self._data = Connectivity(connectivity_items(board))
        for key, net in self._data.propagate_nets().items():
            self._data.items[key].obj.SetNetCode(net)

    def _connected(self, item: pcbnew.BOARD_CONNECTED_ITEM) -> List[Any]:
        # items connectivity leaves out (not on enabled copper) touch nothing
        own = self._data.items.get(int(item.this))
        return [] if own is None else self._data.connected(own)

    def connected_tracks(self, item: pcbnew.BOARD_CONNECTED_ITEM) -> List[Any]:
        return [c.obj for c in self._connected(item) if c.kind in TRACK_KINDS]

    def connected_pads(self, item: pcbnew.BOARD_CONNECTED_ITEM) -> List[Any]:
        return [c.obj for c in self._connected(item) if c.kind == PAD]

    def is_dangling(self, track: pcbnew.PCB_TRACK) -> bool:
        own = self._data.items.get(int(track.this))
        return False if own is None else self._data.is_dangling(own)


class KicadGeometry:
    """KiCad's own geometry through SWIG."""

    name = "kicad"

    def track(self, track: pcbnew.PCB_TRACK) -> Shape:
        return _effective_shape(track)

    def pad(self, pad: pcbnew.PAD) -> Shape:
        return _effective_shape(pad)

    def footprint_hull(self, footprint: pcbnew.FOOTPRINT) -> Optional[Shape]:
        return footprint.GetBoundingHull()

    def collide(self, s1: Shape, s2: Shape, clearance: int = 0) -> bool:
        return s1.Collide(s2, clearance)

    def pad_hit_test(
        self, pad: pcbnew.PAD, shape: Shape, point: pcbnew.VECTOR2I
    ) -> bool:
        return pad.HitTest(point)

    def connectivity(self, board: pcbnew.BOARD) -> KicadConnectivity:
        return KicadConnectivity(board)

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

    def footprint_hull(self, footprint: pcbnew.FOOTPRINT) -> Optional[Shape]:
        return footprint_hull(footprint)

    def collide(self, s1: Shape, s2: Shape, clearance: int = 0) -> bool:
        return geometry.collide(s1, s2, clearance)

    def pad_hit_test(
        self, pad: pcbnew.PAD, shape: Shape, point: pcbnew.VECTOR2I
    ) -> bool:
        return geometry.hit_test(shape, (point.x, point.y))

    def connectivity(self, board: pcbnew.BOARD) -> PythonConnectivity:
        return PythonConnectivity(board)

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
