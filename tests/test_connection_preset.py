# SPDX-FileCopyrightText: 2026 adamws <adamws@users.noreply.github.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

import json
from pathlib import Path

import pytest

from kbplacer.connection_preset import (
    ConnectionPreset,
    connection_preset_to_switch_preset,
    is_json_preset,
    main,
    normalize_template_tracks,
    preset_diode_positions,
    preset_items_to_tracks,
)
from kbplacer.element_position import ElementPosition, Side
from kbplacer.key_placer import KeyPlacer
from kbplacer.preset_format import (
    TrackSegment,
    Via,
    load_switch_preset,
    parse_switch_preset,
)

from .board_api import Layer, Point, TrackKind, create_board, load_board, point_mm

EXAMPLE_DIR = (
    Path(__file__).parent.parent
    / "examples"
    / "2x3-rotations-custom-diode-with-track-and-complex-footprint"
)
KICAD_PCB_TEMPLATE = EXAMPLE_DIR / "diode_template.kicad_pcb"
JSON_TEMPLATE = EXAMPLE_DIR / "diode_template.json"

PRESET = {
    "version": 1,
    "diodes": [
        {
            "position": {"x_nm": 5080000, "y_nm": 4000000},
            "orientation_deg": 90,
            "layer": "B.Cu",
        }
    ],
    "items": [
        {
            "type": "track",
            "start": {"x_nm": 2540000, "y_nm": -5080000},
            "end": {"x_nm": 5080000, "y_nm": -2540000},
            "width_nm": 250000,
            "layer": "B.Cu",
        },
        {
            "type": "via",
            "position": {"x_nm": 0, "y_nm": 1000000},
            "diameter_nm": 600000,
            "drill_diameter_nm": 300000,
        },
    ],
}


@pytest.mark.parametrize(
    "path,expected",
    [("a.json", True), ("a.JSON", True), ("a.kicad_pcb", False), ("json", False)],
)
def test_is_json_preset(path, expected) -> None:
    assert is_json_preset(path) == expected


def test_preset_items_to_tracks() -> None:
    board = create_board()
    preset = parse_switch_preset(PRESET)
    with board.kbplacer() as kb:
        track, via = [kb.track(t) for t in preset_items_to_tracks(kb.board, preset)]

        assert track.kind == TrackKind.SEGMENT
        assert track.start == Point(2540000, -5080000)
        assert track.end == Point(5080000, -2540000)
        assert track.width == 250000
        assert track.layer == Layer.B_CU
        assert track.net == ""

        assert via.kind == TrackKind.VIA
        assert via.position == Point(0, 1000000)
        assert via.width == 600000
        assert via.drill == 300000
        assert via.is_through
        assert via.net == ""

    # items are templates, they must not be added to the board:
    assert len(board.tracks) == 0


def test_preset_diode_positions() -> None:
    preset = parse_switch_preset(PRESET)
    assert preset_diode_positions(preset) == [
        ElementPosition(5.08, 4.0, 90.0, Side.BACK)
    ]
    tracks_only = {k: v for k, v in PRESET.items() if k != "diodes"}
    assert preset_diode_positions(parse_switch_preset(tracks_only)) is None


def test_connection_preset_to_switch_preset_round_trip() -> None:
    preset = parse_switch_preset(PRESET)
    with create_board().kbplacer() as kb:
        loaded = ConnectionPreset(
            preset_diode_positions(preset), preset_items_to_tracks(kb.board, preset)
        )
        result = connection_preset_to_switch_preset(loaded)
    assert result.diodes == preset.diodes
    assert result.items == preset.items


def test_connection_preset_to_switch_preset_rejects_arc() -> None:
    board = create_board()
    arc = board.add_arc(point_mm(0, 0), point_mm(1, 1), point_mm(2, 0), Layer.F_CU)
    with board.kbplacer() as kb:
        with pytest.raises(ValueError, match="Arc tracks are not supported"):
            connection_preset_to_switch_preset(ConnectionPreset(None, [kb.item(arc)]))


def test_kicad_pcb_and_json_presets_are_equivalent() -> None:
    with create_board().kbplacer() as kb:
        placer = KeyPlacer(kb.board)
        from_kicad_pcb = placer.load_kicad_pcb_preset(
            str(KICAD_PCB_TEMPLATE), "SW{}", "D{}"
        )
        from_json = placer.load_json_preset(str(JSON_TEMPLATE))

        result1 = connection_preset_to_switch_preset(from_kicad_pcb)
        result2 = connection_preset_to_switch_preset(from_json)
    assert result1.diodes == result2.diodes
    assert result1.items == result2.items
    assert result1.diodes == load_switch_preset(str(JSON_TEMPLATE)).diodes


def test_kicad_pcb_preset_tracks_are_normalized(tmpdir) -> None:
    # move and rotate whole template, loaded preset must not change
    board = load_board(KICAD_PCB_TEMPLATE)
    center = point_mm(50, 30)
    for item in [*board.footprints, *board.tracks]:
        item.move(center)
        item.rotate(center, 30)
    moved_path = f"{tmpdir}/moved_template.kicad_pcb"
    board.save(moved_path)

    with create_board().kbplacer() as kb:
        placer = KeyPlacer(kb.board)
        moved = placer.load_kicad_pcb_preset(moved_path, "SW{}", "D{}")
        moved_items = connection_preset_to_switch_preset(moved).items
    expected = load_switch_preset(str(JSON_TEMPLATE))

    assert moved.diode_positions is not None
    assert len(moved.diode_positions) == 1
    assert moved.diode_positions[0].x == pytest.approx(0, abs=1e-5)
    assert moved.diode_positions[0].y == pytest.approx(3.8, abs=1e-5)
    assert moved.diode_positions[0].side == Side.BACK

    # saving board may reorder tracks, compare as sets with rounding
    # (rotating back and forth may be off by a nanometre):
    def _key(item):
        def _r(value):
            return round(value / 10)

        if isinstance(item, TrackSegment):
            points = sorted(
                [
                    (_r(item.start.x_nm), _r(item.start.y_nm)),
                    (_r(item.end.x_nm), _r(item.end.y_nm)),
                ]
            )
            return ("track", item.layer, item.width_nm, *points)
        assert isinstance(item, Via)
        position = (_r(item.position.x_nm), _r(item.position.y_nm))
        return ("via", item.diameter_nm, item.drill_diameter_nm, position)

    assert sorted(map(_key, moved_items)) == sorted(map(_key, expected.items))


def test_normalize_template_tracks_does_not_modify_originals() -> None:
    board = load_board(KICAD_PCB_TEMPLATE)
    switch = board.footprint("SW1")
    tracks = board.tracks

    def _state():
        return [(t.net, t.start, t.end) for t in tracks]

    before = _state()
    assert any(net for net, _, _ in before)
    with board.kbplacer() as kb:
        result = normalize_template_tracks(
            [kb.item(t) for t in tracks], kb.item(switch)
        )
        assert all(kb.track(t).net == "" for t in result)
    assert _state() == before


def test_to_json_command(capsys) -> None:
    assert main(["to-json", str(KICAD_PCB_TEMPLATE)]) == 0
    output = json.loads(capsys.readouterr().out)
    result = parse_switch_preset(output)
    expected = load_switch_preset(str(JSON_TEMPLATE))
    assert result.diodes == expected.diodes
    assert result.items == expected.items
    assert output["basis"]["switchFootprint"].endswith(
        "Kailh_socket_PG1350_optional_reversible"
    )
