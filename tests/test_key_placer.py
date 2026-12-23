# SPDX-FileCopyrightText: 2025 adamws <adamws@users.noreply.github.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

from __future__ import annotations

import copy
import json
import logging
import math
import re
from contextlib import contextmanager
from enum import Enum, auto
from pathlib import Path
from typing import Iterator, List, Tuple

import pytest

import kbplacer.key_placer
from kbplacer.defaults import DEFAULT_DIODE_POSITION, ZERO_POSITION
from kbplacer.element_position import ElementInfo, ElementPosition, PositionOption, Side
from kbplacer.key_placer import (
    ANNOTATION_GUIDE_URL,
    KeyboardSwitchIterator,
    KeyMatrix,
    KeyPlacer,
    MatrixAnnotatedKeyboardSwitchIterator,
)
from kbplacer.kle_serial import (
    Key,
    Keyboard,
    MatrixAnnotatedKeyboard,
    get_keyboard,
    get_keyboard_from_file,
    parse_kle,
)
from kbplacer.plugin_error import PluginError

from .board_api import Board, Footprint, Point, create_board, from_mm, point_mm
from .conftest import (
    KICAD_VERSION,
    add_diode_footprint,
    add_led_footprint,
    add_stabilizer_footprint,
    add_switch_footprint,
    requires_pcbnew,
    save_and_render,
)

logger = logging.getLogger(__name__)

ENCODER_FOOTPRINT = (
    "RotaryEncoder_Alps_EC11E-Switch_Vertical_H20mm_CircularMountingHoles"
)
# Shaft center (fp_circle center) offset from footprint reference point (pad A) in mm
ENCODER_SHAFT_CENTER_OFFSET = (7.5, 2.5)


def get_board_with_one_switch(
    request, footprint: str, number_of_diodes: int = 1
) -> Tuple[Board, Footprint, List[Footprint]]:
    board = create_board()

    switch = add_switch_footprint(board, request, 1, footprint=footprint)
    # there may be many pads with the same number
    switch_nets = {"1": "COL1", "2": "Net-(D-Pad2)"}
    for p in switch.pads:
        if p.number in switch_nets:
            p.net = switch_nets[p.number]

    diodes = []
    for i in range(number_of_diodes):
        diode = add_diode_footprint(board, request, i + 1)
        diode.pad("1").net = "ROW1"
        diode.pad("2").net = "Net-(D-Pad2)"
        diodes.append(diode)

    return board, switch, diodes


def run_key_placer(board: Board, *args, **kwargs) -> None:
    with board.kbplacer() as kb:
        KeyPlacer(kb.board).run(*args, **kwargs)


def route_switch_with_diode(board: Board, switch, diodes, cleanup=False) -> None:
    with board.kbplacer() as kb:
        key_placer = KeyPlacer(kb.board)
        key_placer.route_switch_with_diode(
            kb.item(switch), [kb.item(d) for d in diodes]
        )
        if cleanup:
            key_placer.remove_dangling_tracks()


def assert_iterator_end(iterator: Iterator) -> None:
    with pytest.raises(StopIteration):
        next(iterator)


def assert_board_tracks(expected: list[Tuple[int, int]] | None, board: Board) -> None:
    points = {point for t in board.tracks for point in (t.start, t.end)}
    assert points == {Point(*x) for x in expected or []}


@pytest.mark.parametrize(
    "position,orientation,expected",
    [
        # fmt: off
        # simple cases when pads in line, expecting single segment track:
        ((-4,  0),   0, [(-410000, -5080000), (2540000, -5080000)]),
        (( 0,  4),  90, [(2540000, -2130000), (2540000, -5080000)]),
        (( 4,  0), 180, [(5490000, -5080000), (2540000, -5080000)]),
        (( 0, -4), 270, [(2540000, -8030000), (2540000, -5080000)]),
        # cases where need to route with two segment track:
        ((-4,  1),   0, [(-410000,  -4080000), (590000,   -5080000), (2540000, -5080000)]),
        ((-4, -1),   0, [(-410000,  -6080000), (590000,   -5080000), (2540000, -5080000)]),
        ((-4,  1),  90, [(-1460000, -5130000), (-1410000, -5080000), (2540000, -5080000)]),
        ((-4, -1),  90, [(-1460000, -7130000), (590000,   -5080000), (2540000, -5080000)]),
        ((-4,  1), 180, [(-2510000, -4080000), (-1510000, -5080000), (2540000, -5080000)]),
        ((-4, -1), 180, [(-2510000, -6080000), (-1510000, -5080000), (2540000, -5080000)]),
        ((-4,  1), 270, [(-1460000, -3030000), (590000,   -5080000), (2540000, -5080000)]),
        ((-4, -1), 270, [(-1460000, -5030000), (-1410000, -5080000), (2540000, -5080000)]),
        (( 1, 10),   0, [(4590000,   4920000), (2540000,   2870000), (2540000, -5080000)]),
        ((-1, 10),   0, [(2590000,   4920000), (2540000,   4870000), (2540000, -5080000)]),
        (( 1, 10),  90, [(3540000,   3870000), (2540000,   2870000), (2540000, -5080000)]),
        ((-1, 10),  90, [(1540000,   3870000), (2540000,   2870000), (2540000, -5080000)]),
        (( 1, 10), 180, [(2490000,   4920000), (2540000,   4870000), (2540000, -5080000)]),
        ((-1, 10), 180, [(490000,    4920000), (2540000,   2870000), (2540000, -5080000)]),
        (( 1, 10), 270, [(3540000,   5970000), (2540000,   4970000), (2540000, -5080000)]),
        ((-1, 10), 270, [(1540000,   5970000), (2540000,   4970000), (2540000, -5080000)]),
        (( 4,  1),   0, [(7590000,  -4080000), (6590000,  -5080000), (2540000, -5080000)]),
        (( 4, -1),   0, [(7590000,  -6080000), (6590000,  -5080000), (2540000, -5080000)]),
        (( 4,  1),  90, [(6540000,  -5130000), (6490000,  -5080000), (2540000, -5080000)]),
        (( 4, -1),  90, [(6540000,  -7130000), (4490000,  -5080000), (2540000, -5080000)]),
        (( 4,  1), 180, [(5490000,  -4080000), (4490000,  -5080000), (2540000, -5080000)]),
        (( 4, -1), 180, [(5490000,  -6080000), (4490000,  -5080000), (2540000, -5080000)]),
        (( 4,  1), 270, [(6540000,  -3030000), (4490000,  -5080000), (2540000, -5080000)]),
        (( 4, -1), 270, [(6540000,  -5030000), (6490000,  -5080000), (2540000, -5080000)]),
        (( 1, -4),   0, [(4590000,  -9080000), (2540000,  -7030000), (2540000, -5080000)]),
        ((-1, -4),   0, [(2590000,  -9080000), (2540000,  -9030000), (2540000, -5080000)]),
        (( 1, -4),  90, [(3540000, -10130000), (2540000,  -9130000), (2540000, -5080000)]),
        ((-1, -4),  90, [(1540000, -10130000), (2540000,  -9130000), (2540000, -5080000)]),
        (( 1, -4), 180, [(2490000,  -9080000), (2540000,  -9030000), (2540000, -5080000)]),
        ((-1, -4), 180, [(490000,   -9080000), (2540000,  -7030000), (2540000, -5080000)]),
        (( 1, -4), 270, [(3540000,  -8030000), (2540000,  -7030000), (2540000, -5080000)]),
        ((-1, -4), 270, [(1540000,  -8030000), (2540000,  -7030000), (2540000, -5080000)]),
        # these positions used to be difficult for router but works after adding second
        # attempt with track posture changed, if the first try failed:
        ((5.5, 5),  90, [(8040000,  -1130000), (4090000,  -5080000), (2540000, -5080000)]),
        ((7, 10),   90, [(9540000,   3870000), (9540000,   1920000), (2540000, -5080000)]),
        # special cases testing some edge cases or special conditions:
        # cases to difficult for router. Two segment track would collide with footprint:
        ((-7, 10), 90, None),
        # fmt: on
    ],
)
@pytest.mark.parametrize("side", [Side.FRONT, Side.BACK])
def test_diode_switch_routing(
    position, orientation, side, expected, tmpdir, request
) -> None:
    board, switch, diodes = get_board_with_one_switch(request, "SW_Cherry_MX_PCB_1.00u")
    diodes[0].position = switch.pad("2").position + point_mm(*position)
    diodes[0].side = side
    diodes[0].orientation = orientation

    route_switch_with_diode(board, switch, diodes, cleanup=True)

    save_and_render(board, tmpdir, request)
    assert_board_tracks(expected, board)


@pytest.mark.parametrize(
    "position,orientation,expected",
    [
        # fmt: off
        # simple cases when pads in line, expecting single segment track:
        ((0,  3.8),  0, [(1050000,  3800000), ( 5000000, 3800000)]),
        ((-8, 3.8),  0, [(-6950000, 3800000), (-5000000, 3800000)]),
        # fmt: on
    ],
)
def test_diode_switch_routing_complicated_footprint(
    position, orientation, expected, tmpdir, request
) -> None:
    board, switch, diodes = get_board_with_one_switch(
        request, "Kailh_socket_PG1350_optional_reversible"
    )
    diodes[0].position = point_mm(*position)
    diodes[0].orientation = orientation

    route_switch_with_diode(board, switch, diodes)

    save_and_render(board, tmpdir, request)
    assert_board_tracks(expected, board)


def test_multi_diode_switch_routing(tmpdir, request) -> None:
    board, switch, diodes = get_board_with_one_switch(
        request, "SW_Cherry_MX_PCB_1.00u", number_of_diodes=2
    )
    diode_positions = [(0, 5), (0, -10)]
    for position, diode in zip(diode_positions, diodes):
        diode.position = point_mm(*position)
    route_switch_with_diode(board, switch, diodes)

    save_and_render(board, tmpdir, request)

    expected = [
        (2540000, -8510000),
        (1050000, -10000000),
        (2540000, -5080000),
        (2540000, 3510000),
        (1050000, 5000000),
    ]
    assert_board_tracks(expected, board)


def test_diode_switch_routing_not_matching_nets(tmpdir, request, caplog) -> None:
    board, switch, diodes = get_board_with_one_switch(request, "SW_Cherry_MX_PCB_1.00u")

    assert len(diodes) == 1
    diodes[0].pad("2").net = ""
    diodes[0].position = point_mm(0, 5)

    with caplog.at_level(logging.ERROR):
        route_switch_with_diode(board, switch, diodes)
    save_and_render(board, tmpdir, request)

    assert "Could not find pads with the same net, routing skipped" in caplog.text
    assert_board_tracks([], board)


def test_multi_diode_illegal_position_setting(request) -> None:
    board, _, _ = get_board_with_one_switch(
        request, "SW_Cherry_MX_PCB_1.00u", number_of_diodes=2
    )

    with pytest.raises(
        PluginError,
        match=r"The 'Custom' position not supported for multiple diodes per switch",
    ):
        run_key_placer(
            board,
            "",  # not important, should raise even when layout not provided
            ElementInfo("SW{}", PositionOption.DEFAULT, ZERO_POSITION, "", 1),
            ElementInfo("D{}", PositionOption.CUSTOM, ZERO_POSITION, ""),
        )


def get_2x2_layout_path(request) -> str:
    return f"{request.fspath.dirname}/../examples/2x2/kle-internal.json"


def get_board_for_2x2_example(request) -> Board:
    board = create_board()
    for i in range(1, 5):
        switch = add_switch_footprint(board, request, i)
        switch.pad("1").net = f"COL{(i - 1) & 0x01}"
        switch.pad("2").net = f"Net-D{i}-Pad2"
        diode = add_diode_footprint(board, request, i)
        diode.pad("1").net = f"ROW{i // 3}"
        diode.pad("2").net = f"Net-D{i}-Pad2"
    return board


def get_board_for_2x2_direct_pin_example(request) -> Board:
    board = create_board()
    for i in range(1, 5):
        switch = add_switch_footprint(board, request, i)
        switch.pad("1").net = f"SW{i}"
        switch.pad("2").net = "GND"
    return board


def assert_2x2_layout_switches(board: Board, key_distance: Tuple[float, float]) -> None:
    positions = [board.footprint(f"SW{i}").position for i in range(1, 5)]
    assert positions[0] == point_mm(key_distance[0] * 2, key_distance[1] * 2)
    assert positions[1] - positions[0] == point_mm(key_distance[0], 0)
    assert positions[2] - positions[0] == point_mm(0, key_distance[1])
    assert positions[3] - positions[2] == point_mm(key_distance[0], 0)
    assert positions[3] - positions[1] == point_mm(0, key_distance[1])


@pytest.mark.parametrize(
    "key_distance",
    [
        (0, 0),
        (10, 10),
        (19, 19),
        (19.05, 19.05),
        (22.222, 22.222),
        (0, 10),
        (10, 0),
        (18, 17),
        (18, 19),
    ],
)
def test_switch_distance(key_distance, tmpdir, request) -> None:
    board = get_board_for_2x2_example(request)
    diode_position = DEFAULT_DIODE_POSITION
    run_key_placer(
        board,
        get_2x2_layout_path(request),
        ElementInfo("SW{}", PositionOption.DEFAULT, ZERO_POSITION, "", 1),
        ElementInfo("D{}", PositionOption.DEFAULT, diode_position, ""),
        True,
        key_distance=key_distance,
    )

    save_and_render(board, tmpdir, request)

    assert_2x2_layout_switches(board, key_distance)
    switches = [board.footprint(f"SW{i}") for i in range(1, 5)]
    diodes = [board.footprint(f"D{i}") for i in range(1, 5)]
    for switch, diode in zip(switches, diodes):
        x, y = diode_position.x, diode_position.y
        assert diode.position == switch.position + point_mm(x, y)


@pytest.mark.parametrize(
    "layout_offset,key_distance",
    [
        # explicit offsets
        ((0.0, 0.0), (19.05, 19.05)),
        ((10.0, 20.0), (19.05, 19.05)),
        ((40.0, 30.0), (19.05, 19.05)),
        # None uses auto-calculation (2U margin)
        (None, (19.05, 19.05)),
    ],
)
def test_layout_offset(layout_offset, key_distance, tmpdir, request) -> None:
    board = get_board_for_2x2_example(request)
    run_key_placer(
        board,
        get_2x2_layout_path(request),
        ElementInfo("SW{}", PositionOption.DEFAULT, ZERO_POSITION, "", 1),
        ElementInfo("D{}", PositionOption.DEFAULT, DEFAULT_DIODE_POSITION, ""),
        key_distance=key_distance,
        layout_offset=layout_offset,
    )

    sw1_pos = board.footprint("SW1").position

    if layout_offset is not None:
        ox, oy = layout_offset
        assert sw1_pos == point_mm(ox, oy)
    else:
        # auto-calculated: 2U margin
        assert sw1_pos == point_mm(key_distance[0] * 2, key_distance[1] * 2)


def test_diode_placement_ignore(tmpdir, request) -> None:
    board = get_board_for_2x2_example(request)
    key_info = ElementInfo("SW{}", PositionOption.DEFAULT, ZERO_POSITION, "", 1)
    diode_info = ElementInfo(
        "D{}", PositionOption.UNCHANGED, DEFAULT_DIODE_POSITION, ""
    )
    run_key_placer(board, get_2x2_layout_path(request), key_info, diode_info, False)

    save_and_render(board, tmpdir, request)

    assert_2x2_layout_switches(board, (19.05, 19.05))
    diodes = [board.footprint(f"D{i}") for i in range(1, 5)]
    for diode in diodes:
        assert diode.position == Point(0, 0)
    # running without routing enabled, 'router' is not that good yet to correctly
    # handle illegal (overlapping) diodes
    assert len(board.tracks) == 0


def test_placer_invalid_layout(tmpdir, request) -> None:
    board = get_board_for_2x2_example(request)
    key_info = ElementInfo("SW{}", PositionOption.DEFAULT, ZERO_POSITION, "", 1)
    diode_info = ElementInfo("D{}", PositionOption.DEFAULT, DEFAULT_DIODE_POSITION, "")

    layout_path = f"{tmpdir}/kle.json"
    with open(layout_path, "w") as f:
        json.dump({"some": "urecognized layout format"}, f)

    with pytest.raises(RuntimeError):
        run_key_placer(board, layout_path, key_info, diode_info, True)


def assert_switch_iterator(
    board: Board, iterator_type, keyboard, expected_keys, expected_references
) -> None:
    with board.kbplacer() as kb:
        iterator = iterator_type(keyboard, KeyMatrix(kb.board, "SW{}", "D{}"))
        result = [(key, kb.footprint(f).reference) for key, f in iterator]
        assert_iterator_end(iterator)
    assert result == list(zip(expected_keys, expected_references))
    assert len(result) == len(expected_references)


def test_switch_iterator_default_mode(request) -> None:
    board = get_board_for_2x2_example(request)
    with open(get_2x2_layout_path(request), "r") as f:
        layout = json.load(f)
        keyboard = get_keyboard(layout)

    assert_switch_iterator(
        board,
        KeyboardSwitchIterator,
        keyboard,
        keyboard.keys,
        ["SW1", "SW2", "SW3", "SW4"],
    )


def test_switch_iterator_default_mode_missing_footprint(request) -> None:
    board = get_board_for_2x2_example(request)
    board.remove(board.footprint("SW2"))
    with open(get_2x2_layout_path(request), "r") as f:
        layout = json.load(f)
        keyboard = get_keyboard(layout)

    expected_error = (
        "Could not find switch 'SW2', aborting.\n"
        "Provided keyboard layout requires 4 keys, found 3 "
        "footprints with 'SW{}' annotation."
    )
    with pytest.raises(PluginError, match=expected_error):
        assert_switch_iterator(board, KeyboardSwitchIterator, keyboard, [], [])


def test_switch_iterator_explicit_annotation_mode(request) -> None:
    board = get_board_for_2x2_example(request)
    with open(get_2x2_layout_path(request), "r") as f:
        layout = json.load(f)
        keyboard = get_keyboard(layout)
    expected_order = ["3", "1", "4", "2"]
    for i, k in enumerate(keyboard.keys):
        k.set_label(KeyboardSwitchIterator.EXPLICIT_ANNOTATION_LABEL, expected_order[i])
    assert_switch_iterator(
        board,
        KeyboardSwitchIterator,
        keyboard,
        keyboard.keys,
        [f"SW{i}" for i in expected_order],
    )


def test_switch_iterator_explicit_annotation_mode_missing_footprint(request) -> None:
    board = get_board_for_2x2_example(request)
    board.remove(board.footprint("SW2"))
    with open(get_2x2_layout_path(request), "r") as f:
        layout = json.load(f)
        keyboard = get_keyboard(layout)
    expected_order = ["3", "1", "4", "2"]
    for i, k in enumerate(keyboard.keys):
        k.set_label(KeyboardSwitchIterator.EXPLICIT_ANNOTATION_LABEL, expected_order[i])
    expected_error = (
        "Provided keyboard layout uses explicit annotations but "
        "could not find switch 'SW2', aborting."
    )
    with pytest.raises(PluginError, match=expected_error):
        assert_switch_iterator(board, KeyboardSwitchIterator, keyboard, [], [])


def test_switch_iterator_default_mode_ignore_decal(request) -> None:
    board = get_board_for_2x2_example(request)
    with open(get_2x2_layout_path(request), "r") as f:
        layout = json.load(f)
        # add some decal keys
        for key in list(layout["keys"]):
            k = copy.copy(key)
            k["decal"] = True
            layout["keys"].append(k)
        keyboard = get_keyboard(layout)

    assert_switch_iterator(
        board,
        KeyboardSwitchIterator,
        keyboard,
        keyboard.keys[0:4],
        ["SW1", "SW2", "SW3", "SW4"],
    )


@pytest.mark.parametrize(
    "labels",
    [
        ["0, 0", "0, 1", "1, 0", "1, 1"],
        ["ROW0, COL0", "ROW0, COL1", "ROW1, COL0", "ROW1, COL1"],
        ["0, 00", "0, 01", "1, 0", "01, 1"],  # leading zeros should be ok
    ],
)
def test_switch_iterator_via_annotation_mode(request, labels) -> None:
    board = get_board_for_2x2_example(request)

    def _swap_columns(s1: str, s2: str):
        pad1 = board.footprint(s1).pad("1")
        pad2 = board.footprint(s2).pad("1")
        pad1.net, pad2.net = pad2.net, pad1.net

    _swap_columns("SW1", "SW2")
    _swap_columns("SW3", "SW4")

    with open(get_2x2_layout_path(request), "r") as f:
        layout = json.load(f)
        keyboard = get_keyboard(layout)
    for i, k in enumerate(keyboard.keys):
        k.set_label(MatrixAnnotatedKeyboard.MATRIX_COORDINATES_LABEL, labels[i])
    # make sure that decal does not affect iterator
    decal = copy.copy(keyboard.keys[0])
    decal.decal = True
    keyboard.keys.append(decal)
    keyboard = MatrixAnnotatedKeyboard(meta=keyboard.meta, keys=keyboard.keys)
    expected_order = ["2", "1", "4", "3"]
    assert_switch_iterator(
        board,
        MatrixAnnotatedKeyboardSwitchIterator,
        keyboard,
        keyboard.keys,
        [f"SW{i}" for i in expected_order],
    )


def test_placer_board_without_matching_switches(request) -> None:
    board = get_board_for_2x2_example(request)
    key_info = ElementInfo("MX{}", PositionOption.DEFAULT, ZERO_POSITION, "")
    diode_info = ElementInfo("D{}", PositionOption.DEFAULT, DEFAULT_DIODE_POSITION, "")
    layout_path = get_2x2_layout_path(request)

    with pytest.raises(
        PluginError, match=r"No switch footprints found using 'MX{}' annotation format"
    ):
        run_key_placer(board, layout_path, key_info, diode_info, True)


def test_placing_additional_elements(tmpdir, request) -> None:
    """Tests if placer correctly applies RELATIVE position
    for each 'additional element'
    """
    board = get_board_for_2x2_example(request)
    key_info = ElementInfo("SW{}", PositionOption.DEFAULT, ZERO_POSITION, "", 1)
    diode_info = ElementInfo("D{}", PositionOption.DEFAULT, DEFAULT_DIODE_POSITION, "")
    additional_elements = [ElementInfo("LED{}", PositionOption.RELATIVE, None, "")]
    layout_path = get_2x2_layout_path(request)

    for i in range(1, 5):
        led = add_led_footprint(board, request, i)
        if i % 2 == 0:
            led.side = Side.BACK
        led.orientation = 10 * (i - 1)

    position_offset = point_mm(0, 5)
    board.footprint("LED1").position = board.footprint("SW1").position + position_offset

    run_key_placer(
        board, layout_path, key_info, diode_info, True, True, additional_elements
    )

    save_and_render(board, tmpdir, request)

    assert_2x2_layout_switches(board, (19.05, 19.05))

    switches = [board.footprint(f"SW{i}") for i in range(1, 5)]
    leds = [board.footprint(f"LED{i}") for i in range(1, 5)]
    for switch, led in zip(switches, leds):
        assert led.position == switch.position + position_offset
        # because reference LED1 is on front side and rotated by 0 degrees:
        assert led.side == Side.FRONT
        assert led.orientation == 0


def test_placing_additional_elements_for_alternative_keys(tmpdir, request) -> None:
    """Tests if placer correctly differentiate between additional elements
    for alternative layouts keys in case of matrix annotated layouts.
    Common case includes bottom row with various layouts, where alternative keys
    can have different width stabilizers.
    This also tests for old bug where ST43 was placed next to SW43_1 instead of SW43.
    """
    board = create_board()
    ref_values = ["0", "0_1", "0_2", "1"]  # first key with two alternatives
    for i in range(0, 4):
        switch = add_switch_footprint(board, request, ref_values[i])
        # skipping nets, would raise error message in log but tested operation should
        # succeed anyway
        switch.position = point_mm(20 * i, 0)

    destination = "0_2"
    # not using real stabilizer footprint but that's not important here
    # interested in resulting position
    stab = add_led_footprint(board, request, destination)

    key_info = ElementInfo("SW{}", PositionOption.DEFAULT, ZERO_POSITION, "", 1)
    diode_info = ElementInfo("", PositionOption.DEFAULT, ZERO_POSITION, "")
    additional_elements = [
        ElementInfo("LED{}", PositionOption.CUSTOM, ZERO_POSITION, "")
    ]

    run_key_placer(board, "", key_info, diode_info, False, False, additional_elements)

    save_and_render(board, tmpdir, request)

    assert stab.position == point_mm(20 * ref_values.index(destination), 0)


def test_placer_diode_from_preset_missing_path(request) -> None:
    board = get_board_for_2x2_example(request)
    key_info = ElementInfo("SW{}", PositionOption.DEFAULT, ZERO_POSITION, "", 1)
    diode_info = ElementInfo("D{}", PositionOption.PRESET, None, "")
    layout_path = get_2x2_layout_path(request)

    with pytest.raises(PluginError, match=r"Template path can't be empty"):
        run_key_placer(board, layout_path, key_info, diode_info, True)


def test_placer_diode_from_illegal_preset(tmpdir, request) -> None:
    template_path = f"{tmpdir}/template.kicad_pcb"
    board = get_board_for_2x2_example(request)
    key_info = ElementInfo("SW{}", PositionOption.DEFAULT, ZERO_POSITION, "", 1)
    diode_info = ElementInfo("D{}", PositionOption.PRESET, None, template_path)
    layout_path = get_2x2_layout_path(request)

    template, _, _ = get_board_with_one_switch(request, "SW_Cherry_MX_PCB_1.00u")
    # having two switches in template file makes it illegal:
    add_switch_footprint(template, request, 2)

    template.save(template_path)

    with pytest.raises(
        PluginError,
        match=(
            r"Template file '.*' must have exactly one switch. "
            "Found 2 switches using 'SW{}' annotation format."
        ),
    ):
        run_key_placer(board, layout_path, key_info, diode_info, True)

    save_and_render(board, tmpdir, request)


class TestPlacerNoDiodes:
    class BoardType(Enum):
        PIN_UNCONNECTED = auto()
        PIN_OLD_DIODE_NET = auto()
        REALISTIC_DIRECT_PIN = auto()

    @pytest.fixture()
    def board(self, tmpdir, request):
        @contextmanager
        def _get_board(board_type: TestPlacerNoDiodes.BoardType):
            if board_type == TestPlacerNoDiodes.BoardType.REALISTIC_DIRECT_PIN:
                board = get_board_for_2x2_direct_pin_example(request)
            else:
                board = get_board_for_2x2_example(request)
                for f in board.footprints:
                    ref = f.reference
                    if ref.startswith("D"):
                        board.remove(f)
                    elif ref.startswith("SW"):
                        if board_type == TestPlacerNoDiodes.BoardType.PIN_UNCONNECTED:
                            f.pad("2").net = ""

            yield board
            save_and_render(board, tmpdir, request)

        yield _get_board

    @pytest.mark.parametrize("board_type", [e for e in BoardType])
    def test_placer_no_diodes(self, request, board, board_type) -> None:
        """Tests if placing switches works when diodes can't be found.
        This can be intentional when using direct-pin switch connections
        (there is no matrix, each switch is connected directed to MCU).
        For such PCBs placer should still work as long as layout file is not
        via-annotated (row/column assignments makes no sense for direct-pin).
        QMK solves that by creating virtual key matrix, but for that we
        would need to define switch mcu nets to virtual row/key mapping.
        """
        key_info = ElementInfo("SW{}", PositionOption.DEFAULT, ZERO_POSITION, "", 1)
        diode_info = ElementInfo("", PositionOption.DEFAULT, DEFAULT_DIODE_POSITION, "")
        layout_path = f"{request.fspath.dirname}/../examples/2x2/kle.json"
        with board(board_type) as board:
            run_key_placer(
                board, layout_path, key_info, diode_info, route_rows_and_columns=True
            )

        assert_2x2_layout_switches(board, (19.05, 19.05))
        if board_type == TestPlacerNoDiodes.BoardType.PIN_UNCONNECTED:
            # routing has been enabled, when one side of the switch has no net then matrix is invalid
            # and there is no tracks added
            assert len(board.tracks) == 0
        elif board_type == TestPlacerNoDiodes.BoardType.PIN_OLD_DIODE_NET:
            # but when second pin has valid net (even when diode does not exist anymore)
            # then COLUMN routing should succeed
            assert len(board.tracks) == 2
        elif board_type == TestPlacerNoDiodes.BoardType.REALISTIC_DIRECT_PIN:
            # each switch has unique net and shared GND (ground would be routed)
            assert len(board.tracks) == 3

    def _get_expected_error(self, board_type: TestPlacerNoDiodes.BoardType) -> str:
        if board_type == TestPlacerNoDiodes.BoardType.PIN_UNCONNECTED:
            return (
                "Detected layout file with via-annotated matrix positions "
                "while not all footprints on PCB can be unambiguously associated "
                "with row/column position."
            )
        if board_type == TestPlacerNoDiodes.BoardType.PIN_OLD_DIODE_NET:
            return (
                "Could not find switches connected to ('0', '0') matrix position "
                "which is used in provided layout.\n"
                "Either required footprint is missing or it can't be found due to "
                "unexpected net names.\n"
                "When using via-annotated layouts it must be possible to associate "
                "footprints with following net names:\n"
                "ROW{}, R{}, /ROW{}, /R{}, COLUMN{}, COL{}, C{}, /COLUMN{}, /COL{}, /C{}"
            )
        if board_type == TestPlacerNoDiodes.BoardType.REALISTIC_DIRECT_PIN:
            return (
                "Detected layout file with via-annotated matrix positions "
                "while key connections appear to be direct-pin (no matrix with diodes found).\n"
                "This means that footprints on PCB can't be reliably matched to layout.\n"
                "Please use layout file which uses 'explicit annotation'.\n"
                f"For details see {ANNOTATION_GUIDE_URL}"
            )

    @pytest.mark.parametrize("board_type", [e for e in BoardType])
    def test_placer_no_diodes_via_annotated_layout(
        self, request, board, board_type
    ) -> None:
        """If via-annotated layout detected and no diodes,
        best we can do is raise clear error message with suggestion to use
        implicit annotations.
        The error message details will be different depending on which 'diodeless'
        key matrix is used.
        """
        key_info = ElementInfo("SW{}", PositionOption.DEFAULT, ZERO_POSITION, "", 1)
        diode_info = ElementInfo("", PositionOption.DEFAULT, DEFAULT_DIODE_POSITION, "")
        layout_path = f"{request.fspath.dirname}/../examples/2x2/kle-annotated.json"

        with board(board_type) as board:
            with pytest.raises(
                PluginError, match=re.escape(self._get_expected_error(board_type))
            ):
                run_key_placer(
                    board,
                    layout_path,
                    key_info,
                    diode_info,
                    route_rows_and_columns=True,
                )

        for i in range(1, 5):
            assert board.footprint(f"SW{i}").position == Point(0, 0)
        assert len(board.tracks) == 0


def get_board_with_column(
    request, keyboard: Keyboard, positions: List[Tuple[float, float]]
) -> Board:
    assert len(keyboard.keys) == len(positions)

    board = create_board()
    for i, _ in enumerate(keyboard.keys):
        switch = add_switch_footprint(
            board, request, i + 1, footprint="SW_Cherry_MX_PCB_1.00u"
        )
        switch.pad("1").net = "COL1"
        switch.pad("2").net = f"ROW{i}"
        switch.position = point_mm(*positions[i])

    return board


@pytest.mark.parametrize(
    "layout,positions,expected_tracks",
    [
        (
            "typical-column-from-full-layout",
            [
                (57.15, 38.1),
                (38.1, 66.675),
                (47.625, 85.725),
                (52.3875, 112.775),
                (45.24375, 142.875),
            ],
            [
                (53340000, 35560000),
                (53340000, 45085000),
                (34290000, 64135000),
                (34290000, 73660000),
                (43815000, 83185000),
                (43815000, 105472500),
                (48577500, 110235000),
                (48577500, 133191250),
                (41433750, 140335000),
            ],
        ),
        (
            "typical-enter-column-from-60-percent-ansi-layout",
            [
                (57.15, 38.1),
                (61.9125, 57.15),
                (54.76875, 76.2),
                (50.00625, 95.25),
                (64.29375, 114.3),
            ],
            [
                (53340000, 35560000),
                (53340000, 49847500),
                (58102500, 54610000),
                (58102500, 66516250),
                (50958750, 73660000),
                (50958750, 87947500),
                (46196250, 92710000),
                (46196250, 97472500),
                (60483750, 111760000),
            ],
        ),
    ],
)
def test_column_routing(
    tmpdir,
    request,
    layout: str,
    positions: List[Tuple[float, float]],
    expected_tracks: List[Tuple[int, int]],
) -> None:
    test_dir = request.fspath.dirname

    layout_file = Path(test_dir) / f"data/kle-layouts/{layout}.json"
    keyboard = get_keyboard_from_file(str(layout_file))

    board = get_board_with_column(request, keyboard, positions)

    with board.kbplacer() as kb:
        key_placer = KeyPlacer(kb.board)
        key_placer.route_rows_and_columns(KeyMatrix(kb.board, "SW{}", ""))
        key_placer.remove_dangling_tracks()

    save_and_render(board, tmpdir, request)

    assert len(board.tracks) == len(expected_tracks) - 1

    assert_board_tracks(expected_tracks, board)


@pytest.mark.parametrize(
    "blocker_position,blocker_rotation",
    [
        # The route between SW1 and SW2 is routed SW2.pad1-corner-SW1.pad1.
        # First segment is the diagonal SW2.pad1(34.29,64.135)-corner(53.34,45.085),
        # on the line x+y=98.425mm. Rotation 45° aligns pads along that diagonal so
        # both land on the line: (43.07,55.35) and (44.56,53.87), x+y=98.425mm.
        ((43.815, 54.61), 45),
        # Second segment is the vertical corner(53.34,45.085)-SW1.pad1(53.34,35.56).
        # Rotation 90° puts pads on X=53.34mm within that Y range.
        # This is the scenario the refactor targeted: first segment would be added
        # before the collision on the second was detected.
        ((53.34, 40.3225), 90),
    ],
)
def test_column_routing_blocked_by_collision(
    tmpdir,
    request,
    blocker_position: Tuple[float, float],
    blocker_rotation: float,
) -> None:
    """When a footprint pad collides with either segment of the two-segment route
    between SW1 and SW2, _route must not add either segment (no partial tracks).
    All other column connections should be routed normally.
    """
    test_dir = request.fspath.dirname

    layout_file = (
        Path(test_dir) / "data/kle-layouts/typical-column-from-full-layout.json"
    )
    keyboard = get_keyboard_from_file(str(layout_file))

    positions = [
        (57.15, 38.1),
        (38.1, 66.675),
        (47.625, 85.725),
        (52.3875, 112.775),
        (45.24375, 142.875),
    ]
    board = get_board_with_column(request, keyboard, positions)

    blocker = add_diode_footprint(board, request, 99)
    blocker.position = point_mm(*blocker_position)
    blocker.orientation = blocker_rotation
    # Note: no Flip needed — routing uses F.Cu, same as D_SOD-323 default side.

    with board.kbplacer() as kb:
        key_matrix = KeyMatrix(kb.board, "SW{}", "")
        KeyPlacer(kb.board).route_rows_and_columns(key_matrix)

    save_and_render(board, tmpdir, request)

    # 8 tracks total in unblocked case; SW1-SW2 needs 2 segments -> 6 remain
    assert len(board.tracks) == 6

    # SW1.pad1 (53340000, 35560000) and corner (53340000, 45085000) are absent;
    # all other track endpoints from the unblocked case are still present.
    expected_remaining_tracks = [
        (34290000, 64135000),
        (34290000, 73660000),
        (43815000, 83185000),
        (43815000, 105472500),
        (48577500, 110235000),
        (48577500, 133191250),
        (41433750, 140335000),
    ]
    assert_board_tracks(expected_remaining_tracks, board)


def test_switches_references_by_netname(request) -> None:
    board = get_board_for_2x2_example(request)
    nets_to_switches = {
        "ROW0": ["SW1", "SW2"],
        "ROW1": ["SW3", "SW4"],
        "COL0": ["SW1", "SW3"],
        "COL1": ["SW2", "SW4"],
    }
    with board.kbplacer() as kb:
        key_matrix = KeyMatrix(kb.board, "SW{}", "D{}")
        for k, v in nets_to_switches.items():
            # this API is not used/tested elsewhere:
            result = key_matrix.switches_references_by_netname(k)
            assert sorted(result) == v


def _get_single_switch_board(request) -> Tuple[Board, Footprint]:
    board = create_board()
    return board, add_switch_footprint(board, request, 1)


def _place_switches(
    board: Board, keyboard: Keyboard, elements=(), key_distance=(19.05, 19.05)
) -> None:
    key_info = ElementInfo("SW{}", PositionOption.DEFAULT, ZERO_POSITION, "", 1)
    with board.kbplacer() as kb:
        key_matrix = KeyMatrix(kb.board, "SW{}", "")
        key_placer = KeyPlacer(kb.board)
        key_placer.place_switches(keyboard, key_matrix, key_info, key_distance)
        if elements:
            key_placer.place_switch_elements(list(elements), key_matrix)


@pytest.mark.parametrize("switch_rotation", [90, -90, 180])
def test_switch_rotation_changes_orientation(tmpdir, request, switch_rotation) -> None:
    """A non-zero switch_rotation should rotate the switch around its own center."""
    board, sw = _get_single_switch_board(request)

    keyboard = parse_kle([["A"]])
    keyboard.keys[0].switchRotation = switch_rotation
    _place_switches(board, keyboard)

    save_and_render(board, tmpdir, request)

    def _normalize_angle(angle: float) -> float:
        return ((angle + 180) % 360) - 180

    assert _normalize_angle(sw.orientation) == _normalize_angle(-1 * switch_rotation)


@pytest.mark.parametrize("switch_rotation", [0, 45])
def test_switch_rotation_zero_or_unsupported_leaves_orientation_unchanged(
    request, switch_rotation
) -> None:
    """switch_rotation == 0 should not affect orientation (default behaviour)."""
    board, sw = _get_single_switch_board(request)

    keyboard = parse_kle([["A"]])
    keyboard.keys[0].switchRotation = switch_rotation
    _place_switches(board, keyboard)

    assert sw.orientation == 0


def test_stab_rotation_applied_to_st_element_only(request) -> None:
    """stab_rotation rotates ST{} elements but leaves non-ST elements (LED{}) unchanged."""
    board, switch = _get_single_switch_board(request)

    # Add a stabilizer (ST1) and a non-stabilizer (LED1) to the board.
    # SW1 -> reference_value "1"-> ST{} looks for "ST1", LED{} looks for "LED1".
    stab = add_led_footprint(board, request, 1)
    stab.reference = "ST1"
    led = add_led_footprint(board, request, 1)  # reference = "LED1"

    keyboard = parse_kle([["A"]])
    keyboard.keys[0].stabRotation = 90
    stab_info = ElementInfo("ST{}", PositionOption.CUSTOM, ZERO_POSITION, "")
    led_info = ElementInfo("LED{}", PositionOption.CUSTOM, ZERO_POSITION, "")
    _place_switches(board, keyboard, [stab_info, led_info])

    # Stabilizer should have been rotated by stab_rotation.
    assert stab.orientation == -90
    # Non-stabilizer LED should be unaffected.
    assert led.orientation == 0


# Two rows
# 1 row: 1.25U raised out of 1.75U + 1U keycap
# 2 row: 1.25U + 0.5U gap + 1U keycap
# if handling of raised keys correct they x position should be equal for both columns
STEPPED_KEYS_LAYOUT = [
    [{"w": 1.25, "w2": 1.75, "l": True}, "", {"x": 0.5}, ""],
    [{"w": 1.25}, "", {"x": 0.5}, ""],
]


def test_stepped_keys_switches_centered_on_raised_part(tmpdir, request) -> None:
    board = create_board()
    for i in range(1, 5):
        add_switch_footprint(board, request, i)
    _place_switches(board, parse_kle(STEPPED_KEYS_LAYOUT))

    save_and_render(board, tmpdir, request)

    positions = [board.footprint(f"SW{i}").position for i in range(1, 5)]
    assert positions[0][0] == positions[2][0]
    assert positions[1][0] == positions[3][0]


def _normalize_angle(angle: float) -> float:
    return ((angle + 180) % 360) - 180


def _place_single_key_with_stab(
    request, tmpdir, key, stab_rotation=0, rotation_angle=0
):
    """Helper: place a single switch + real Cherry MX stabilizer for the given key.

    Uses an actual 2U stabilizer footprint (not a stand-in) and renders the
    resulting board so the orientation can be visually confirmed in the HTML
    report. Returns ``(switch, stab)`` so the stabilizer orientation can be
    asserted both in absolute terms and relative to the switch. The key's
    dimensions/stabRotation are taken from `key`; `rotation_angle` applies a
    layout rotation about the key center (so the key rotates in place).
    """
    board, switch = _get_single_switch_board(request)
    stab = add_stabilizer_footprint(board, request, 1)  # reference = "ST1"

    keyboard = parse_kle([["A"]])
    keyboard.keys[0].width = key.width
    keyboard.keys[0].height = key.height
    keyboard.keys[0].width2 = key.width2
    keyboard.keys[0].height2 = key.height2
    keyboard.keys[0].stabRotation = stab_rotation
    keyboard.keys[0].rotation_angle = rotation_angle
    # Rotate about the key center so the footprint stays in place (nicer render).
    keyboard.keys[0].rotation_x = keyboard.keys[0].x + key.width / 2
    keyboard.keys[0].rotation_y = keyboard.keys[0].y + key.height / 2

    stab_info = ElementInfo("ST{}", PositionOption.CUSTOM, ZERO_POSITION, "")
    _place_switches(board, keyboard, [stab_info])

    save_and_render(board, tmpdir, request)

    return switch, stab


def test_vertical_key_auto_rotates_stabilizer(tmpdir, request) -> None:
    """A taller-than-wide key auto-rotates its stabilizer 90 degrees (KiCad -90)."""
    _, stab = _place_single_key_with_stab(request, tmpdir, Key(width=1, height=2))
    assert stab.orientation == -90


def test_wide_key_does_not_rotate_stabilizer(tmpdir, request) -> None:
    """A wider-than-tall key leaves the stabilizer in its default orientation."""
    _, stab = _place_single_key_with_stab(request, tmpdir, Key(width=2, height=1))
    assert stab.orientation == 0


def test_iso_enter_auto_rotates_stabilizer(tmpdir, request) -> None:
    """ISO Enter (height > width) auto-rotates its stabilizer 90 degrees."""
    _, stab = _place_single_key_with_stab(
        request, tmpdir, Key(width=1.25, height=2, width2=1.5, height2=1)
    )
    assert stab.orientation == -90


def test_vertical_key_with_user_stab_rotation_composes(tmpdir, request) -> None:
    """Auto vertical rotation and user stabRotation compose additively.

    Vertical key (auto +90 KLE) plus stabRotation=90 (KLE) == 180 KLE,
    which is KiCad orientation -180/180.
    """
    _, stab = _place_single_key_with_stab(
        request, tmpdir, Key(width=1, height=2), stab_rotation=90
    )
    assert _normalize_angle(stab.orientation) == _normalize_angle(180)


def test_rotated_key_stabilizer_follows_layout_rotation(tmpdir, request) -> None:
    """A horizontal 2U key rotated 30 degrees rotates its stabilizer to match.

    No auto/user rotation applies (height <= width), so the stabilizer must end
    up at exactly the switch orientation. 30 deg KLE (clockwise) == KiCad -30.
    """
    switch, stab = _place_single_key_with_stab(
        request, tmpdir, Key(width=2, height=1), rotation_angle=30
    )
    assert _normalize_angle(switch.orientation) == _normalize_angle(-30)
    assert _normalize_angle(stab.orientation) == _normalize_angle(switch.orientation)


def test_rotated_vertical_key_stabilizer_composes_with_layout_rotation(
    tmpdir, request
) -> None:
    """A vertical 2U key rotated 30 degrees: layout rotation + auto vertical 90.

    Switch ends at KiCad -30; the stabilizer adds the auto +90 KLE (== -90 KiCad
    delta) on top, so it must end at the switch orientation minus 90 (KiCad -120).
    """
    switch, stab = _place_single_key_with_stab(
        request, tmpdir, Key(width=1, height=2), rotation_angle=30
    )
    assert _normalize_angle(switch.orientation) == _normalize_angle(-30)
    assert _normalize_angle(stab.orientation) == _normalize_angle(
        switch.orientation - 90
    )
    assert _normalize_angle(stab.orientation) == _normalize_angle(-120)


def _encoder_shaft_center(encoder_footprint: Footprint) -> Point:
    """Return world position of the encoder shaft center after placement/rotation."""
    # orientation is CCW-positive (KiCad convention); negate for CW-screen
    # so local footprint coords are correctly mapped to world coords.
    # CW screen-coords rotation: x' = x*cos - y*sin, y' = x*sin + y*cos
    angle = -encoder_footprint.orientation
    rad = math.radians(angle)
    sx, sy = ENCODER_SHAFT_CENTER_OFFSET
    # Round to 6 decimal places
    shaft_x = round(sx * math.cos(rad) - sy * math.sin(rad), 6)
    shaft_y = round(sx * math.sin(rad) + sy * math.cos(rad), 6)
    return encoder_footprint.position + point_mm(shaft_x, shaft_y)


@pytest.mark.skipif(KICAD_VERSION < (10, 0, 0), reason="Requires KiCad 10.0 or higher")
def test_encoder_position_simple(tmpdir, request) -> None:
    key_distance = (19.05, 19.05)
    key_info = ElementInfo("SW{}", PositionOption.DEFAULT, ZERO_POSITION, "", 1)
    diode_info = ElementInfo("D{}", PositionOption.DEFAULT, DEFAULT_DIODE_POSITION, "")

    regular_layout_path = f"{tmpdir}/regular.json"
    with open(regular_layout_path, "w") as f:
        json.dump([["", ""]], f)

    board_regular = create_board()
    add_switch_footprint(board_regular, request, 1)
    add_switch_footprint(board_regular, request, 2)
    run_key_placer(
        board_regular,
        regular_layout_path,
        key_info,
        diode_info,
        key_distance=key_distance,
    )
    reference_pos = board_regular.footprint("SW2").position

    encoder_layout_path = f"{tmpdir}/encoder.json"
    with open(encoder_layout_path, "w") as f:
        json.dump([["", {"sm": "rot_ec11"}, ""]], f)

    board_encoder = create_board()
    add_switch_footprint(board_encoder, request, 1)
    add_switch_footprint(board_encoder, request, 2, footprint=ENCODER_FOOTPRINT)
    run_key_placer(
        board_encoder,
        encoder_layout_path,
        key_info,
        diode_info,
        key_distance=key_distance,
        encoder_adjustment=(
            -ENCODER_SHAFT_CENTER_OFFSET[0],
            -ENCODER_SHAFT_CENTER_OFFSET[1],
        ),
    )

    save_and_render(board_encoder, tmpdir, request)

    encoder_fp = board_encoder.footprint("SW2")
    assert _encoder_shaft_center(encoder_fp) == reference_pos


@pytest.mark.skipif(KICAD_VERSION < (10, 0, 0), reason="Requires KiCad 10.0 or higher")
def test_encoder_position_with_rotation(tmpdir, request) -> None:
    key_distance = (19.05, 19.05)
    key_info = ElementInfo("SW{}", PositionOption.DEFAULT, ZERO_POSITION, "", 1)
    diode_info = ElementInfo("D{}", PositionOption.DEFAULT, DEFAULT_DIODE_POSITION, "")

    rotation_props = {"r": 45, "rx": 1, "ry": 1, "y": -1}
    regular_layout = [[""], [{**rotation_props}, ""]]
    encoder_layout = [[""], [{**rotation_props, "sm": "rot_ec11"}, ""]]

    regular_layout_path = f"{tmpdir}/regular.json"
    with open(regular_layout_path, "w") as f:
        json.dump(regular_layout, f)

    board_regular = create_board()
    add_switch_footprint(board_regular, request, 1)
    add_switch_footprint(board_regular, request, 2)
    run_key_placer(
        board_regular,
        regular_layout_path,
        key_info,
        diode_info,
        key_distance=key_distance,
    )
    reference_pos = board_regular.footprint("SW2").position

    encoder_layout_path = f"{tmpdir}/encoder.json"
    with open(encoder_layout_path, "w") as f:
        json.dump(encoder_layout, f)

    board_encoder = create_board()
    add_switch_footprint(board_encoder, request, 1)
    add_switch_footprint(board_encoder, request, 2, footprint=ENCODER_FOOTPRINT)
    run_key_placer(
        board_encoder,
        encoder_layout_path,
        key_info,
        diode_info,
        key_distance=key_distance,
        encoder_adjustment=(
            -ENCODER_SHAFT_CENTER_OFFSET[0],
            -ENCODER_SHAFT_CENTER_OFFSET[1],
        ),
    )

    save_and_render(board_encoder, tmpdir, request)

    encoder_fp = board_encoder.footprint("SW2")
    assert _encoder_shaft_center(encoder_fp) == reference_pos


def _preset_track(start, end, layer="F.Cu"):
    return {
        "type": "track",
        "start": {"x_nm": from_mm(start[0]), "y_nm": from_mm(start[1])},
        "end": {"x_nm": from_mm(end[0]), "y_nm": from_mm(end[1])},
        "width_nm": 250000,
        "layer": layer,
    }


# Diode below the switch, on the front. Switch pad 2 is at (2.54, -5.08),
# diode pads 1 (K) and 2 (A) of D_SOD-323 are at (-1.05, 5) and (1.05, 5).
PRESET_DIODE = {
    "position": {"x_nm": 0, "y_nm": 5000000},
    "orientation_deg": 0,
    "layer": "F.Cu",
}
# SW pad 2 -> D pad 2 (A), passing right of the centre hole:
PRESET_TRACKS = [
    _preset_track((2.54, -5.08), (2.54, 5)),
    _preset_track((2.54, 5), (1.05, 5)),
]


def _write_preset(tmpdir, items, diodes=None) -> str:
    path = f"{tmpdir}/preset.json"
    data = {"version": 1, "items": items}
    if diodes is not None:
        data["diodes"] = diodes
    with open(path, "w") as f:
        json.dump(data, f)
    return path


def _run_with_json_preset(request, path, layout=True, **kwargs) -> Board:
    board = get_board_for_2x2_example(request)
    key_info = ElementInfo("SW{}", PositionOption.DEFAULT, ZERO_POSITION, "", 1)
    diode_info = ElementInfo("D{}", PositionOption.PRESET, None, path)
    layout_path = get_2x2_layout_path(request) if layout else ""
    run_key_placer(board, layout_path, key_info, diode_info, True, **kwargs)
    return board


def test_placer_diode_from_json_preset(tmpdir, request, caplog) -> None:
    path = _write_preset(tmpdir, PRESET_TRACKS, [PRESET_DIODE])

    with caplog.at_level(logging.WARNING):
        board = _run_with_json_preset(request, path)
    save_and_render(board, tmpdir, request)

    for i in range(1, 5):
        switch = board.footprint(f"SW{i}")
        diode = board.footprint(f"D{i}")
        assert diode.position == switch.position + point_mm(0, 5)
        assert diode.side == Side.FRONT
    assert len(board.tracks) == 4 * len(PRESET_TRACKS)
    assert "did not connect" not in caplog.text
    assert "different nets" not in caplog.text
    assert "could not be placed" not in caplog.text


def test_placer_diode_from_tracks_only_json_preset(tmpdir, request, caplog) -> None:
    # place diodes first, without routing:
    board = get_board_for_2x2_example(request)
    key_info = ElementInfo("SW{}", PositionOption.DEFAULT, ZERO_POSITION, "", 1)
    diode_position = ElementPosition(0, 5, 0, Side.FRONT)
    diode_info = ElementInfo("D{}", PositionOption.CUSTOM, diode_position, "")
    run_key_placer(board, get_2x2_layout_path(request), key_info, diode_info)
    # Deliberately misplace D3 by 2mm, so the preset (which leaves diodes where
    # they are) can't connect SW3 with it. SW3 tracks end next to D3 pad instead
    # of in it, become dangling and get removed, both checks must report SW3:
    board.footprint("D3").move(point_mm(0, 2))

    path = _write_preset(tmpdir, PRESET_TRACKS)
    diode_info = ElementInfo("D{}", PositionOption.PRESET, None, path)
    positions_before = {f.reference: f.position for f in board.footprints}
    with caplog.at_level(logging.WARNING):
        run_key_placer(board, "", key_info, diode_info, True)
    save_and_render(board, tmpdir, request)

    # nothing moved:
    assert {f.reference: f.position for f in board.footprints} == positions_before
    assert "Diodes of switches SW3 are placed differently than diodes of SW1," in (
        caplog.text
    )
    # only SW3 is reported, remaining pairs are connected:
    assert "Switch-diode template did not connect: SW3-D3. Check" in caplog.text
    assert "different nets" not in caplog.text
    assert "could not be placed" not in caplog.text

    tracks = board.tracks
    assert len(tracks) == 3 * len(PRESET_TRACKS)
    assert {t.net for t in tracks} == {
        "Net-D1-Pad2",
        "Net-D2-Pad2",
        "Net-D4-Pad2",
    }
    for i in [1, 2, 4]:
        switch = board.footprint(f"SW{i}")
        diode_pad = board.footprint(f"D{i}").pad("2")
        switch_pad = switch.pad("2")
        ends = [point for t in tracks for point in (t.start, t.end)]
        assert any(diode_pad.contains(p) for p in ends)
        assert any(switch_pad.contains(p) for p in ends)


def test_placer_json_preset_rejects_back_side_switches(tmpdir, request) -> None:
    path = _write_preset(tmpdir, PRESET_TRACKS, [PRESET_DIODE])
    board = get_board_for_2x2_example(request)
    key_position = ElementPosition(0, 0, 0, Side.BACK)
    key_info = ElementInfo("SW{}", PositionOption.DEFAULT, key_position, "", 1)
    diode_info = ElementInfo("D{}", PositionOption.PRESET, None, path)

    with pytest.raises(PluginError, match="support only front side switches"):
        run_key_placer(board, get_2x2_layout_path(request), key_info, diode_info, True)


@requires_pcbnew("emulates `Duplicate()` of KiCad 6")
def test_placer_json_preset_duplicates_with_same_uuid(
    tmpdir, request, caplog, monkeypatch
) -> None:
    # On KiCad 6 `Duplicate()` keeps the UUID of the source item, so all copies of
    # a template element share it. Emulate that, connection checks must not rely
    # on UUIDs to tell placed elements apart:
    original = kbplacer.key_placer.duplicate_track
    uuids = []

    def _duplicate_keeping_uuid(item):
        dup = original(item)
        dup.m_Uuid.Clone(item.m_Uuid)
        uuids.append(dup.m_Uuid.AsString())
        return dup

    monkeypatch.setattr(kbplacer.key_placer, "duplicate_track", _duplicate_keeping_uuid)

    path = _write_preset(tmpdir, PRESET_TRACKS, [PRESET_DIODE])
    with caplog.at_level(logging.WARNING):
        board = _run_with_json_preset(request, path)

    assert len(uuids) > len(set(uuids))  # emulation works
    assert len(board.tracks) == 4 * len(PRESET_TRACKS)
    assert "did not connect" not in caplog.text
    assert "different nets" not in caplog.text


def test_placer_json_preset_short_detected(tmpdir, request, caplog) -> None:
    # SW pad 2 -> D pad 1 (K), going around D pad 2:
    tracks = [
        _preset_track((2.54, -5.08), (2.54, 6)),
        _preset_track((2.54, 6), (-1.05, 6)),
        _preset_track((-1.05, 6), (-1.05, 5)),
    ]
    path = _write_preset(tmpdir, tracks, [PRESET_DIODE])
    with caplog.at_level(logging.WARNING):
        board = _run_with_json_preset(request, path)
    save_and_render(board, tmpdir, request)

    assert "Switch-diode template connects pads of different nets: " in caplog.text
    assert "SW1 (Net-D1-Pad2, ROW0)" in caplog.text
    assert "Switch-diode template did not connect: " in caplog.text
    assert "SW1-D1" in caplog.text


def test_placer_json_preset_nothing_placed(tmpdir, request) -> None:
    # track crossing the switch centre hole, can't be placed anywhere:
    path = _write_preset(tmpdir, [_preset_track((-3, 0), (3, 0))], [PRESET_DIODE])
    with pytest.raises(
        PluginError,
        match="None of the switch-diode template elements could be placed",
    ):
        _run_with_json_preset(request, path)


def test_placer_json_preset_with_optimize_diodes_orientation(tmpdir, request) -> None:
    path = _write_preset(tmpdir, PRESET_TRACKS, [PRESET_DIODE])
    with pytest.raises(
        PluginError, match="can't be used with diodes orientation optimization"
    ):
        _run_with_json_preset(request, path, optimize_diodes_orientation=True)


def test_placer_json_preset_for_additional_element(tmpdir, request) -> None:
    path = _write_preset(tmpdir, PRESET_TRACKS, [PRESET_DIODE])
    stabilizer = ElementInfo("ST{}", PositionOption.PRESET, None, path)
    with pytest.raises(PluginError, match="JSON presets are supported only for diodes"):
        _run_with_json_preset(request, path, additional_elements=[stabilizer])


def test_placer_invalid_json_preset(tmpdir, request) -> None:
    path = _write_preset(tmpdir, [], [PRESET_DIODE])
    with pytest.raises(PluginError, match=r"\$\.items: expected non-empty array"):
        _run_with_json_preset(request, path)


def test_placer_kicad_pcb_preset_without_tracks(tmpdir, request) -> None:
    template_path = f"{tmpdir}/template.kicad_pcb"
    template, _, _ = get_board_with_one_switch(request, "SW_Cherry_MX_PCB_1.00u")
    template.save(template_path)

    board = get_board_for_2x2_example(request)
    key_info = ElementInfo("SW{}", PositionOption.DEFAULT, ZERO_POSITION, "", 1)
    diode_info = ElementInfo("D{}", PositionOption.PRESET, None, template_path)
    with pytest.raises(PluginError, match="has no tracks"):
        run_key_placer(board, get_2x2_layout_path(request), key_info, diode_info, True)
