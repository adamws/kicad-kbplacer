# SPDX-FileCopyrightText: 2026 adamws <adamws@users.noreply.github.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Tests of the test helpers: every implementation of `board_api` must do the same.

Expected values are numbers and not results of another implementation, so they hold on
KiCad versions which have only one of them.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from kbplacer.element_position import Side

from .board_api import Box, Layer, Point, TrackKind, from_mm, get_board_api, point_mm
from .board_snapshot import snapshot_board

SWITCH = "SW_Cherry_MX_PCB_1.00u"
DIODE = "D_SOD-323"
LIBRARY = Path(__file__).parent / "data/footprints/tests.pretty"
EXAMPLES = Path(__file__).parents[1] / "examples"
MM = 1_000_000


@pytest.fixture
def api():
    return get_board_api()


def numbered_pads(footprint):
    return {p.number: p.position for p in footprint.pads if p.number}


@pytest.mark.parametrize(
    "value,expected",
    [(0, 0), (19.05, 19050000), (22.222, 22222000), (-0.4, -400000), (1e-7, 0)],
)
def test_from_mm(value, expected) -> None:
    assert from_mm(value) == expected


def test_point() -> None:
    assert point_mm(1, 2) + Point(5, -5) == Point(MM + 5, 2 * MM - 5)
    assert point_mm(1, 2) - point_mm(1, 1) == Point(0, MM)


def test_box() -> None:
    box = Box(0, 0, 4, 2)
    assert box.area == 8
    assert box.contains(Point(4, 1))
    assert not box.contains(Point(5, 1))


def test_empty_board(api) -> None:
    board = api.create_board()
    assert board.footprints == []
    assert board.tracks == []
    assert [n.name for n in board.nets] == [""]
    assert board.edges_bounding_box() is None


def test_add_footprint(api) -> None:
    board = api.create_board()
    switch = board.add_footprint(LIBRARY, SWITCH, "SW1")
    diode = board.add_footprint(LIBRARY, DIODE, "D1")

    assert [f.reference for f in (switch, diode)] == ["SW1", "D1"]
    assert sorted(f.reference for f in board.footprints) == ["D1", "SW1"]
    # nickname is unknown when footprint is loaded from a path
    assert (switch.lib_id, switch.name) == (SWITCH, SWITCH)
    assert switch.value == SWITCH
    assert switch.position == Point(0, 0)
    assert switch.orientation == 0
    assert switch.side == Side.FRONT
    assert numbered_pads(switch) == {
        "1": Point(-3810000, -2540000),
        "2": Point(2540000, -5080000),
    }
    # mounting holes have no number
    assert sorted(p.number for p in switch.pads) == ["", "", "", "1", "2"]
    assert board.footprint("D1").reference == "D1"
    assert board.find_footprint("D2") is None
    with pytest.raises(KeyError):
        board.footprint("D2")


def test_footprint_reference(api) -> None:
    board = api.create_board()
    footprint = board.add_footprint(LIBRARY, DIODE, "D1")
    footprint.reference = "D7"
    assert footprint.reference == "D7"
    assert [f.reference for f in board.footprints] == ["D7"]


def test_pads(api) -> None:
    board = api.create_board()
    pad = board.add_footprint(LIBRARY, DIODE, "D1").pad("2")
    assert pad.position == Point(1050000, 0)
    assert pad.size == Point(600000, 450000)
    assert pad.is_on_layer(Layer.F_CU)
    assert not pad.is_on_layer(Layer.B_CU)
    assert pad.contains(pad.position)
    assert pad.contains(pad.position + Point(290000, 0))
    assert not pad.contains(pad.position + Point(310000, 0))
    with pytest.raises(KeyError):
        board.footprint("D1").pad("3")


def test_footprint_position(api) -> None:
    board = api.create_board()
    switch = board.add_footprint(LIBRARY, SWITCH, "SW1")
    switch.position = point_mm(10, 20)
    switch.move(point_mm(1, -1))
    assert switch.position == point_mm(11, 19)
    assert numbered_pads(switch) == {
        "1": Point(7190000, 16460000),
        "2": Point(13540000, 13920000),
    }


def test_footprint_orientation(api) -> None:
    board = api.create_board()
    switch = board.add_footprint(LIBRARY, SWITCH, "SW1")
    switch.position = point_mm(10, 20)
    switch.orientation = 90
    assert switch.orientation == 90
    assert switch.position == point_mm(10, 20)
    # counter-clockwise on screen
    assert numbered_pads(switch) == {
        "1": Point(7460000, 23810000),
        "2": Point(4920000, 17460000),
    }
    # absolute, not relative to the current one
    switch.orientation = -30
    assert switch.orientation == -30
    switch.orientation = 0
    assert numbered_pads(switch) == {
        "1": Point(6190000, 17460000),
        "2": Point(12540000, 14920000),
    }


def test_footprint_side(api) -> None:
    board = api.create_board()
    diode = board.add_footprint(LIBRARY, DIODE, "D1")
    switch = board.add_footprint(LIBRARY, SWITCH, "SW1")
    switch.position = point_mm(10, 20)
    switch.side = Side.BACK
    diode.side = Side.BACK

    # mirrored top-bottom, so the orientation does not change
    assert switch.side == Side.BACK
    assert switch.orientation == 0
    assert switch.position == point_mm(10, 20)
    assert numbered_pads(switch) == {
        "1": Point(6190000, 22540000),
        "2": Point(12540000, 25080000),
    }
    assert diode.pad("2").is_on_layer(Layer.B_CU)
    assert not diode.pad("2").is_on_layer(Layer.F_CU)

    switch.side = Side.BACK  # no change
    assert switch.side == Side.BACK
    switch.side = Side.FRONT
    assert switch.side == Side.FRONT
    assert numbered_pads(switch)["1"] == Point(6190000, 17460000)


def test_all_transforms_together(api) -> None:
    board = api.create_board()
    diode = board.add_footprint(LIBRARY, DIODE, "D1")
    diode.position = point_mm(10, 20)
    diode.side = Side.BACK
    diode.orientation = 90
    assert (diode.position, diode.side, diode.orientation) == (
        point_mm(10, 20),
        Side.BACK,
        90,
    )
    assert numbered_pads(diode) == {
        "1": Point(10000000, 21050000),
        "2": Point(10000000, 18950000),
    }


@pytest.mark.parametrize(
    "angle,position,pad_position",
    [
        # positive is clockwise on screen, as in layout editors
        (90, Point(0, 10 * MM), Point(0, 11050000)),
        (180, Point(-10 * MM, 0), Point(-11050000, 0)),
        (30, Point(8660254, 5 * MM), Point(9569581, 5525000)),
    ],
)
def test_footprint_rotate(api, angle, position, pad_position) -> None:
    board = api.create_board()
    diode = board.add_footprint(LIBRARY, DIODE, "D1")
    diode.position = point_mm(10, 0)
    diode.rotate(Point(0, 0), angle)
    assert diode.position == position
    assert diode.orientation % 360 == pytest.approx(-angle % 360)
    pad = diode.pad("2").position
    # KiCad versions round intermediate results differently
    assert abs(pad.x - pad_position.x) <= 1
    assert abs(pad.y - pad_position.y) <= 1


def test_nets(api) -> None:
    board = api.create_board()
    diode = board.add_footprint(LIBRARY, DIODE, "D1")
    switch = board.add_footprint(LIBRARY, SWITCH, "SW1")
    track = board.add_track(Point(0, 0), point_mm(1, 0), Layer.F_CU)
    assert (diode.pad("1").net, track.net) == ("", "")

    diode.pad("1").net = "ROW1"
    diode.pad("2").net = "Net-(D1-A)"
    switch.pad("2").net = "Net-(D1-A)"
    track.net = "COL1"
    assert {p.number: p.net for p in diode.pads} == {"1": "ROW1", "2": "Net-(D1-A)"}
    assert switch.pad("1").net == ""
    assert switch.pad("2").net == "Net-(D1-A)"
    assert track.net == "COL1"
    assert sorted(n.name for n in board.nets) == ["", "COL1", "Net-(D1-A)", "ROW1"]

    diode.pad("2").net = ""
    assert diode.pad("2").net == ""
    assert diode.pad("1").net == "ROW1"


def test_tracks(api) -> None:
    board = api.create_board()
    track = board.add_track(point_mm(1, 2), point_mm(3, 4), Layer.B_CU)
    arc = board.add_arc(Point(0, 0), point_mm(1, 1), point_mm(2, 0), Layer.F_CU)
    assert track.kind == TrackKind.SEGMENT
    assert (track.start, track.end) == (point_mm(1, 2), point_mm(3, 4))
    assert (track.layer, track.width) == (Layer.B_CU, 250000)
    assert arc.kind == TrackKind.ARC
    assert (arc.start, arc.end) == (Point(0, 0), point_mm(2, 0))
    assert len(board.tracks) == 2

    track.move(point_mm(1, 0))
    assert (track.start, track.end) == (point_mm(2, 2), point_mm(4, 4))
    track.rotate(Point(0, 0), 90)
    assert (track.start, track.end) == (point_mm(-2, 2), point_mm(-4, 4))
    track.rotate(Point(0, 0), 30)
    assert track.start == Point(-2732051, 732051)


def test_remove(api) -> None:
    board = api.create_board()
    diode = board.add_footprint(LIBRARY, DIODE, "D1")
    board.add_footprint(LIBRARY, DIODE, "D2")
    track = board.add_track(Point(0, 0), point_mm(1, 0), Layer.F_CU)
    board.remove(diode)
    assert [f.reference for f in board.footprints] == ["D2"]
    board.remove(track)
    assert board.tracks == []


def test_save_and_load(api, tmpdir) -> None:
    board = api.create_board()
    diode = board.add_footprint(LIBRARY, DIODE, "D1")
    diode.position = point_mm(10, 20)
    diode.side = Side.BACK
    diode.orientation = 90
    diode.pad("1").net = "ROW1"
    board.add_track(point_mm(1, 2), point_mm(3, 4), Layer.B_CU).net = "ROW1"
    path = Path(tmpdir) / "test.kicad_pcb"
    board.save(path)

    snapshot = snapshot_board(path)
    (footprint,) = snapshot["footprints"]
    assert footprint["reference"] == "D1"
    assert footprint["lib_id"] == DIODE
    assert footprint["side"] == "BACK"
    assert footprint["position"] == [10000000, 20000000]
    assert footprint["orientation"] == 90
    assert footprint["pads"] == [
        ["1", 10000000, 21050000, "ROW1"],
        ["2", 10000000, 18950000, ""],
    ]
    assert snapshot["tracks"] == [
        ["B.Cu", 250000, "ROW1", [1000000, 2000000], [3000000, 4000000]]
    ]

    # changes after saving do not touch the file
    diode.position = Point(0, 0)
    loaded = api.load_board(path)
    assert loaded.footprint("D1").position == point_mm(10, 20)
    assert loaded.footprint("D1").pad("1").net == "ROW1"
    assert [t.net for t in loaded.tracks] == ["ROW1"]
    assert board.footprint("D1").position == Point(0, 0)


def test_load_example(api) -> None:
    board = api.load_board(EXAMPLES / "2x2/keyboard-before.kicad_pcb")
    assert len(board.footprints) == 8
    assert board.footprint("SW1").position == Point(0, -20150000)
    assert "ROW0" in {n.name for n in board.nets}


def test_boards_are_independent(api) -> None:
    first, second = api.create_board(), api.create_board()
    diode1 = first.add_footprint(LIBRARY, DIODE, "D1")
    diode2 = second.add_footprint(LIBRARY, DIODE, "D2")
    diode1.position = point_mm(1, 1)
    diode2.position = point_mm(2, 2)
    assert diode1.position == point_mm(1, 1)
    assert [f.reference for f in first.footprints] == ["D1"]
    assert [f.reference for f in second.footprints] == ["D2"]


def test_unsaved_changes_survive_use_of_other_board(api) -> None:
    board = api.create_board()
    diode = board.add_footprint(LIBRARY, DIODE, "D1")
    diode.pad("2").net = "A"
    track = board.add_track(point_mm(9, 9), point_mm(8, 8), Layer.B_CU)
    other = api.create_board()
    other.add_footprint(LIBRARY, DIODE, "D1").position = point_mm(1, 1)
    assert (diode.position, diode.pad("2").net) == (Point(0, 0), "A")
    assert (track.start, track.net) == (point_mm(9, 9), "")
    assert other.footprint("D1").position == point_mm(1, 1)
    assert other.tracks == []


def test_kbplacer_view(api) -> None:
    board = api.create_board()
    diode = board.add_footprint(LIBRARY, DIODE, "D1")
    diode.pad("2").net = "A"
    track = board.add_track(point_mm(9, 9), point_mm(8, 8), Layer.B_CU)
    with board.kbplacer() as kb:
        view = kb.footprint(kb.item(diode))
        assert view.reference == "D1"
        view.position = point_mm(1, 2)
        assert kb.track(kb.item(track)).start == point_mm(9, 9)
        new = kb.track(
            kb.new_track(point_mm(0, 0), point_mm(1, 0), Layer.F_CU, net="A")
        )
        assert (new.start, new.end) == (point_mm(0, 0), point_mm(1, 0))
        assert (new.layer, new.net) == (Layer.F_CU, "A")
    # changes are visible in items obtained before
    assert diode.position == point_mm(1, 2)
    assert diode.pad("2").position == Point(2050000, 2000000)
    assert len(board.tracks) == 1


def test_edges_bounding_box(api, tmpdir) -> None:
    path = Path(tmpdir) / "test.kicad_pcb"
    api.create_board().save(path)
    lines = "".join(
        f"(gr_line (start {a} {b}) (end {c} {d}) (layer Edge.Cuts) (width 0.1))"
        for a, b, c, d in [(0, 0, 10, 0), (10, 0, 10, 5), (10, 5, 0, 0)]
    )
    content = path.read_text().rstrip()
    assert content.endswith(")")
    path.write_text(f"{content[:-1]}{lines})")
    box = api.load_board(path).edges_bounding_box()
    assert box is not None
    # with line width
    assert box.contains(point_mm(10, 5))
    assert 10 * 5 * MM * MM < box.area < 10.2 * 5.2 * MM * MM
