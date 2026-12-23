# SPDX-FileCopyrightText: 2025 adamws <adamws@users.noreply.github.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

import pytest

from kbplacer.element_position import Side
from kbplacer.template_copier import copy_from_template_to_board

from .board_api import Layer, Point, create_board, point_mm
from .conftest import add_switch_footprint, generate_render

TRACK_START = point_mm(0, 5)
TRACK_END = point_mm(19.05, 5)


def prepare_source_board(tmpdir, request) -> str:
    source_board_path = f"{tmpdir}/source.kicad_pcb"
    source_board = create_board()

    for i in range(0, 2):
        sw = add_switch_footprint(source_board, request, i)
        sw.position = point_mm(i * 19.05, 0)
        sw.orientation = 45 * i

    source_board.add_track(TRACK_START, TRACK_END, Layer.B_CU)

    source_board.save(source_board_path)
    return source_board_path


def prepare_target_board(request):
    target_board = create_board()
    footprints = []
    for i in range(0, 2):
        sw = add_switch_footprint(target_board, request, i)
        assert sw.position == Point(0, 0)
        footprints.append(sw)

    # change side of one footprint and rotate the other
    # to test if template copier properly handle it
    footprints[0].side = Side.BACK
    footprints[1].orientation = 30

    return target_board, footprints


@pytest.mark.parametrize("copy_tracks", [True, False])
def test_template_copy(copy_tracks, tmpdir, request) -> None:
    source_board_path = prepare_source_board(tmpdir, request)
    target_board, footprints = prepare_target_board(request)

    generate_render(request, source_board_path)

    with target_board.kbplacer() as kb:
        copy_from_template_to_board(kb.board, source_board_path, copy_tracks)

    pcb_path = f"{tmpdir}/test.kicad_pcb"
    target_board.save(pcb_path)
    generate_render(request, pcb_path)

    for i, f in enumerate(footprints):
        assert f.position == point_mm(i * 19.05, 0)
        assert f.side == Side.FRONT
        assert f.orientation == 45 * i
    expected_tracks_count = 1 if copy_tracks else 0
    tracks = [(t.start, t.end) for t in target_board.tracks]
    assert tracks == [(TRACK_START, TRACK_END)] * expected_tracks_count
