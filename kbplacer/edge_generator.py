# SPDX-FileCopyrightText: 2025 adamws <adamws@users.noreply.github.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

from __future__ import annotations

import logging
import re
from typing import List, Optional

import pcbnew

from .board_modifier import KICAD_VERSION
from .geometry import convex_hull, round_half_away
from .geometry_backend import GEOMETRY, Geometry
from .swig_geometry import footprint_hull_points

__all__ = [
    "build_board_outline",
    "build_board_outline_around_footprints",
    "convex_hull",
]

logger = logging.getLogger(__name__)


def build_board_outline_around_footprints(
    board: pcbnew.BOARD,
    outline_delta: float,
    footprints: List[pcbnew.FOOTPRINT],
    geometry: Optional[Geometry] = None,
) -> None:
    if not footprints:
        msg = "Footprints for generating board edge not set"
        raise Exception(msg)
    if geometry is None:
        geometry = GEOMETRY

    hull = convex_hull(p for f in footprints for p in footprint_hull_points(f))
    delta = round_half_away(outline_delta * 1_000_000)  # like pcbnew.FromMM
    points = geometry.offset_outline(hull, delta)
    if len(points) < 3:  # noqa: PLR2004
        msg = f"Board outline vanishes with outline delta {outline_delta} mm"
        raise Exception(msg)

    # add first point to the end, easier zip iterate for closed shape:
    points.append(points[0])
    for start, end in zip(points, points[1:]):
        segment = pcbnew.PCB_SHAPE(board)
        segment.SetShape(pcbnew.SHAPE_T_SEGMENT)
        segment.SetLayer(pcbnew.Edge_Cuts)
        if KICAD_VERSION < (7, 0, 0):
            segment.SetStart(pcbnew.wxPoint(*start))
            segment.SetEnd(pcbnew.wxPoint(*end))
        else:
            segment.SetStart(pcbnew.VECTOR2I(*start))
            segment.SetEnd(pcbnew.VECTOR2I(*end))
        segment.SetWidth(pcbnew.FromMM(0.4))
        board.Add(segment)


def build_board_outline(
    board: pcbnew.BOARD, outline_delta: float, footprint_annotation_format: str
) -> None:
    selected_footprints = []
    if KICAD_VERSION >= (7, 0, 0):
        selection: pcbnew.DRAWINGS = pcbnew.GetCurrentSelection()
        if len(selection) != 0:
            # else use only selected footprints
            logger.info("Running board edge generation around selected footprints")
            selected_footprints = [
                f.Cast() for f in selection if isinstance(f.Cast(), pcbnew.FOOTPRINT)
            ]
            if not selected_footprints:
                logger.info("No footprints selected")

    if not selected_footprints:
        # if nothing selected use all switches
        logger.info(
            "Running board edge generation around footprints with annotation "
            f"matching '{footprint_annotation_format}' format"
        )
        footprints = board.GetFootprints()
        pattern = re.compile(footprint_annotation_format.format("(\\d)+"))
        selected_footprints = [
            f for f in footprints if re.match(pattern, f.GetReference())
        ]

    build_board_outline_around_footprints(board, outline_delta, selected_footprints)
