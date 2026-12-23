# SPDX-FileCopyrightText: 2025 adamws <adamws@users.noreply.github.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

from __future__ import annotations

import logging
import re
from typing import List, Optional

from . import backend
from .board_modifier import Board, Footprint
from .geometry import convex_hull, round_half_away
from .geometry_backend import GEOMETRY, Geometry
from .units import from_mm

__all__ = [
    "build_board_outline",
    "build_board_outline_around_footprints",
    "convex_hull",
]

logger = logging.getLogger(__name__)


def build_board_outline_around_footprints(
    board: Board,
    outline_delta: float,
    footprints: List[Footprint],
    geometry: Optional[Geometry] = None,
) -> None:
    if not footprints:
        msg = "Footprints for generating board edge not set"
        raise Exception(msg)
    if geometry is None:
        geometry = GEOMETRY

    hull = convex_hull(p for f in footprints for p in backend.footprint_hull_points(f))
    delta = round_half_away(outline_delta * 1_000_000)  # like pcbnew.FromMM
    points = geometry.offset_outline(hull, delta)
    if len(points) < 3:  # noqa: PLR2004
        msg = f"Board outline vanishes with outline delta {outline_delta} mm"
        raise Exception(msg)

    # add first point to the end, easier zip iterate for closed shape:
    points.append(points[0])
    for start, end in zip(points, points[1:]):
        backend.add_edge_segment(board, start, end, from_mm(0.4))


def build_board_outline(
    board: Board, outline_delta: float, footprint_annotation_format: str
) -> None:
    selected_footprints = backend.get_selected_footprints(board)
    if selected_footprints:
        logger.info("Running board edge generation around selected footprints")
    else:
        # if nothing selected use all switches
        logger.info(
            "Running board edge generation around footprints with annotation "
            f"matching '{footprint_annotation_format}' format"
        )
        pattern = re.compile(footprint_annotation_format.format("(\\d)+"))
        selected_footprints = [
            f
            for f in backend.get_footprints(board)
            if re.match(pattern, backend.get_reference(f))
        ]

    build_board_outline_around_footprints(board, outline_delta, selected_footprints)
