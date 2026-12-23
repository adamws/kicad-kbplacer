# SPDX-FileCopyrightText: 2025 adamws <adamws@users.noreply.github.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

from __future__ import annotations

import logging
from typing import List, Tuple

import pytest

from kbplacer.edge_generator import build_board_outline, convex_hull

from .board_api import Board, Footprint, Layer, create_board, point_mm
from .conftest import KICAD_VERSION, add_switch_footprint, save_and_render

logger = logging.getLogger(__name__)

KEY_DISTANCE = 20


def get_board_with_switch_array(
    request, count: int = 1
) -> Tuple[Board, List[Footprint]]:
    board = create_board()

    switches = []
    for i in range(count):
        switch = add_switch_footprint(board, request, i + 1)
        switch.position = point_mm(KEY_DISTANCE * (i + 1), 0)
        switches.append(switch)

    return board, switches


def test_edge_generator_around_switches(request, tmpdir) -> None:
    board, switches = get_board_with_switch_array(request, count=5)

    assert board.edges_bounding_box() is None

    with board.kbplacer() as kb:
        build_board_outline(kb.board, 0, "SW{}")

    bbox = board.edges_bounding_box()
    assert bbox is not None
    assert bbox.area != 0
    for s in switches:
        assert bbox.contains(s.position)

    save_and_render(board, tmpdir, request)


@pytest.mark.skipif(
    KICAD_VERSION < (7, 0, 0), reason="GetCurrentSelection API not available"
)
def test_edge_generator_around_selection(request, tmpdir) -> None:
    board, switches = get_board_with_switch_array(request, count=5)

    assert board.edges_bounding_box() is None

    bounded = switches[0:2]
    not_bounded = switches[2:]
    with board.kbplacer() as kb, kb.selection(bounded):
        build_board_outline(kb.board, 0, "SW{}")

    bbox = board.edges_bounding_box()
    assert bbox is not None
    assert bbox.area != 0
    for s in bounded:
        assert bbox.contains(s.position)
    for s in not_bounded:
        assert not bbox.contains(s.position)

    save_and_render(board, tmpdir, request)


@pytest.mark.skipif(
    KICAD_VERSION < (7, 0, 0), reason="GetCurrentSelection API not available"
)
def test_edge_generator_around_invalid_selection(request) -> None:
    board, _ = get_board_with_switch_array(request, count=5)

    track = board.add_track(point_mm(0, 0), point_mm(10, 10), Layer.F_CU)

    # selection of wrong type and nothing match defined annotation, should raise exception
    with board.kbplacer() as kb, kb.selection([track]):
        with pytest.raises(
            Exception, match="Footprints for generating board edge not set"
        ):
            build_board_outline(kb.board, 0, "D{}")


def test_edge_generator_around_empty_list(request) -> None:
    board, _ = get_board_with_switch_array(request, count=5)

    # nothing selected and nothing match defined annotation, should raise exception
    with board.kbplacer() as kb:
        with pytest.raises(
            Exception, match="Footprints for generating board edge not set"
        ):
            build_board_outline(kb.board, 0, "D{}")


class TestConvexHull:
    def test_empty_input(self):
        assert convex_hull([]) == []

    def test_single_point(self):
        assert convex_hull([(1, 1)]) == [(1, 1)]

    def test_duplicate_points(self):
        assert convex_hull([(1, 1), (1, 1), (1, 1)]) == [(1, 1)]

    def test_two_points(self):
        assert convex_hull([(0, 0), (1, 1)]) == [(0, 0), (1, 1)]

    def test_three_points_triangle(self):
        points = [(0, 0), (1, 1), (1, 0)]
        expected = [(0, 0), (1, 0), (1, 1)]
        assert convex_hull(points) == expected

    def test_square(self):
        points = [(0, 0), (1, 0), (1, 1), (0, 1)]
        expected = [(0, 0), (1, 0), (1, 1), (0, 1)]
        assert convex_hull(points) == expected

    def test_collinear_points(self):
        points = [(0, 0), (1, 1), (2, 2), (3, 3)]
        expected = [(0, 0), (3, 3)]
        assert convex_hull(points) == expected

    def test_complex_shape(self):
        points = [(0, 3), (1, 1), (2, 2), (4, 4), (0, 0), (1, 2), (3, 1), (3, 3)]
        expected = [(0, 0), (3, 1), (4, 4), (0, 3)]
        assert convex_hull(points) == expected

    def test_concave_shape(self):
        points = [(0, 0), (2, 0), (2, 2), (0, 2), (1, 1)]
        expected = [(0, 0), (2, 0), (2, 2), (0, 2)]
        assert convex_hull(points) == expected

    def test_points_with_negative_coords(self):
        points = [(-1, -1), (-2, -3), (4, 5), (3, 1), (-3, 0)]
        expected = [(-3, 0), (-2, -3), (3, 1), (4, 5)]
        assert convex_hull(points) == expected
