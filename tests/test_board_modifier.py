# SPDX-FileCopyrightText: 2025 adamws <adamws@users.noreply.github.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

import enum
import logging
from typing import List, Tuple

import pytest

from kbplacer.board_modifier import (
    BoardModifier,
    duplicate_track,
    get_footprint,
    get_optional_footprint,
)
from kbplacer.element_position import Side
from kbplacer.geometry_backend import (
    PYTHON_GEOMETRY_SINCE,
    KicadGeometry,
    PythonGeometry,
)

from .board_api import (
    Board,
    Footprint,
    Layer,
    Point,
    create_board,
    from_mm,
    get_board_api,
    point_mm,
)
from .conftest import (
    KICAD_VERSION,
    get_footprints_dir,
    pcbnew,
    prepare_project_file,
    requires_pcbnew,
    save_and_render,
)

logger = logging.getLogger(__name__)


@pytest.fixture(
    autouse=True,
    params=[
        pytest.param(
            KicadGeometry,
            id="kicad-geometry",
            marks=requires_pcbnew("KiCad's geometry, KiCad 11 uses Python one"),
        ),
        pytest.param(
            PythonGeometry,
            id="python-geometry",
            marks=pytest.mark.skipif(
                KICAD_VERSION < PYTHON_GEOMETRY_SINCE,
                reason="Python geometry is used from KiCad 10 only",
            ),
        ),
    ],
)
def geometry(request, monkeypatch):
    """Run every test with both geometries where both can be used (KiCad 10)."""
    selected = request.param()
    monkeypatch.setattr("kbplacer.board_modifier.GEOMETRY", selected)
    return selected


class TrackToElementPosition(enum.Enum):
    APART = 1
    STARTS_AT = 2
    GOES_THROUGH = 3


class TrackSide(enum.Enum):
    SAME = 1
    OPPOSITE = 2


def add_diode_footprint(
    board: Board, footprint: str, request, reference: str = "D1"
) -> Footprint:
    return board.add_footprint(get_footprints_dir(request), footprint, reference)


def __get_parameters():
    examples = ["D_SOD-323", "D_DO-34_SOD68_P7.62mm_Horizontal"]
    positions = list(TrackToElementPosition)
    sides = list(TrackSide)
    netlists = [("", ""), ("", "n1"), ("n1", ""), ("n1", "n1"), ("n1", "n2")]
    test_params = []
    for example in examples:
        for position in positions:
            for side in sides:
                for netlist in netlists:
                    param = pytest.param(example, position, side, netlist)
                    test_params.append(param)
    return test_params


@pytest.mark.parametrize("footprint,position,side,netlist", __get_parameters())
def test_track_with_pad_collision(
    footprint, position, side, netlist, tmpdir, request
) -> None:
    pad_net, track_net = netlist
    board = create_board()

    diode = add_diode_footprint(board, footprint, request)
    diode.position = Point(0, 0)
    diode.side = Side.BACK
    pad = diode.pad("2")
    pad.net = pad_net

    # create track to test
    half_width = Point(pad.size.x // 2, 0)
    if position == TrackToElementPosition.APART:
        start = pad.position + half_width + point_mm(0.5, 0)
    elif position == TrackToElementPosition.STARTS_AT:
        start = pad.position
    elif position == TrackToElementPosition.GOES_THROUGH:
        start = pad.position - half_width - point_mm(0.5, 0)
    else:
        assert False, "Unexpected position option"

    end = start + point_mm(5, 0)
    layer = Layer.B_CU if side == TrackSide.SAME else Layer.F_CU

    if not pad.is_on_layer(layer) or position == TrackToElementPosition.APART:
        expected_collision_result = False
    elif track_net and track_net == pad_net:
        # same non '0' netlist never colide
        expected_collision_result = False
    elif track_net == "" and position == TrackToElementPosition.STARTS_AT:
        expected_collision_result = False
    else:
        expected_collision_result = True

    logger.info(f"Pad net: '{pad_net}', track net: '{track_net}'")
    if expected_collision_result:
        logger.info("Expecting collision")
    else:
        logger.info("Expecting no collision")

    with board.kbplacer() as kb:
        track = kb.new_track(start, end, layer, track_net)
        collide = BoardModifier(kb.board).test_track_collision(track)

    # only to have it on the image
    board.add_track(start, end, layer).net = track_net
    save_and_render(board, tmpdir, request)

    assert collide == expected_collision_result, "Unexpected track collision result"


def add_track_segments_test(steps: List[Tuple[Point, bool]], tmpdir, request) -> None:
    board = create_board()
    f = add_diode_footprint(board, "D_SOD-323", request)
    f.position = Point(0, 0)
    f.side = Side.BACK
    pad_position = f.pad("2").position

    with board.kbplacer() as kb:
        modifier = BoardModifier(kb.board)
        start = kb.point(pad_position)
        for step in steps:
            direction, should_succeed = step
            assert start
            end = start + kb.point(direction)
            start = modifier.add_track_segment_by_points(start, end)
            if should_succeed:
                assert start is not None, "Unexpected track add failure"
            else:
                assert start is None, "Unexpected track success"

    save_and_render(board, tmpdir, request)


def test_track_with_track_collision_close_to_footprint(tmpdir, request) -> None:
    steps = []
    # adding track which starts at pad but is so short it barely
    # reaches out of it meaning that next track starting there might
    # be incorrectly detected as colliding with pad
    steps.append((point_mm(-0.4, 0), True))
    steps.append((point_mm(0, 1), True))
    add_track_segments_test(steps, tmpdir, request)


def test_track_with_track_collision_close_to_footprints_one_good_one_bad(
    tmpdir, request
) -> None:
    steps = []
    # same as 'test_track_with_track_collision_close_to_footprint' but second segment
    # instead going down (where there is nothing to collide with), it goes to left and
    # reaches second pad of diode which should be detected as collision,
    # hence segment should not be added
    steps.append((point_mm(-0.4, 0), True))
    steps.append((point_mm(-5, 0), False))
    add_track_segments_test(steps, tmpdir, request)


def test_track_with_track_collision_close_to_footprint_many_small_tracks(
    tmpdir, request, geometry
) -> None:
    if isinstance(geometry, KicadGeometry) and get_board_api().name == "ipc":
        # Boards created by SWIG in memory have clearance 0. This one was in a file, as
        # boards of users are, has the default one and tracks collide with each other.
        # Users see it before KiCad 10 because newer use the other geometry.
        reason = "routing in circles does not work with real clearance"
        request.node.add_marker(pytest.mark.xfail(reason=reason, strict=True))
    steps = []
    # kind of ridiculous example but all tracks here should succeed, such
    # scenario should never happen under normal circumstances
    steps.append((point_mm(-0.4, 0), True))
    steps.append((point_mm(0, -0.4), True))
    steps.append((point_mm(0.4, 0), True))
    steps.append((point_mm(0, 0.4), True))
    add_track_segments_test(steps, tmpdir, request)


@pytest.mark.parametrize(
    "start,end,layer,expected",
    [
        (point_mm(0, 0), point_mm(4, 0), Layer.B_CU, True),
        (point_mm(0, 0), point_mm(4, 0), Layer.F_CU, False),
        (point_mm(2, -2), point_mm(4, -2), Layer.B_CU, False),
        (point_mm(2, 2), point_mm(4, 2), Layer.B_CU, False),
    ],
)
def test_track_with_track_collision(
    start, end, layer, expected, tmpdir, request
) -> None:
    board = create_board()
    board.add_track(point_mm(2, -2), point_mm(2, 2), Layer.B_CU)

    # add track to test:
    track = board.add_track(start, end, layer)

    with board.kbplacer() as kb:
        collide = BoardModifier(kb.board).test_track_collision(kb.item(track))

    save_and_render(board, tmpdir, request)
    assert collide == expected, "Unexpected track collision result"


def test_track_use_netclass_settings(tmpdir, request) -> None:
    pcb_path = f"{tmpdir}/test.kicad_pcb"

    prepare_project_file(request, pcb_path)
    board = create_board(project_file=f"{tmpdir}/test.kicad_pro")

    # netclasses must be defined in used project file:
    netclasses = {"n1": "Custom1", "n2": "Custom2"}

    diodes = []
    for i in range(2):
        diode = add_diode_footprint(board, "D_SOD-323", request, f"D{i + 1}")
        for j, net in enumerate(netclasses):
            diode.pad(f"{j + 1}").net = net
        diode.position = point_mm(0, i * 5)
        diodes.append(diode)
    for net, netclass in netclasses.items():
        board.set_netclass(net, netclass)

    with board.kbplacer() as kb:
        d1 = get_footprint(kb.board, "D1")
        d2 = get_footprint(kb.board, "D2")

        modifier = BoardModifier(kb.board)
        for i in range(2):
            modifier.route(
                d1.FindPadByNumber(f"{i + 1}"), d2.FindPadByNumber(f"{i + 1}")
            )

    save_and_render(board, tmpdir, request)

    tracks = sorted(board.tracks, key=lambda t: t.position.x)
    assert [t.width for t in tracks] == [from_mm(0.2), from_mm(0.4)]


def test_find_footprint_raises_when_not_found() -> None:
    with create_board().kbplacer() as kb:
        with pytest.raises(RuntimeError, match=r"Cannot find footprint SW1"):
            get_footprint(kb.board, "SW1")


def test_find_optional_footprint_return_none_when_not_found() -> None:
    with create_board().kbplacer() as kb:
        assert get_optional_footprint(kb.board, "SW1") is None


def test_duplicate_track_preserves_geometry() -> None:
    board = create_board()
    track = board.add_track(point_mm(0, 0), point_mm(5, 0), Layer.B_CU, from_mm(0.2))

    with board.kbplacer() as kb:
        dup = kb.track(duplicate_track(kb.item(track)))

        assert dup.start == point_mm(0, 0)
        assert dup.end == point_mm(5, 0)
        assert dup.width == from_mm(0.2)
        assert dup.layer == Layer.B_CU


@pytest.mark.skipif(
    KICAD_VERSION < (10, 0, 0), reason="PCB_GROUP available since KiCad 10"
)
@requires_pcbnew("`PCB_TRACK.Duplicate` and groups")
def test_duplicate_track_with_parent_group() -> None:
    board = pcbnew.CreateEmptyBoard()
    track = pcbnew.PCB_TRACK(board)
    track.SetStart(pcbnew.VECTOR2I(pcbnew.FromMM(0), pcbnew.FromMM(0)))
    track.SetEnd(pcbnew.VECTOR2I(pcbnew.FromMM(5), pcbnew.FromMM(0)))
    board.Add(track)

    group = pcbnew.PCB_GROUP(board)
    board.Add(group)
    group.AddItem(track)
    assert track.GetParentGroup() is not None

    dup = duplicate_track(track)

    # original must still belong to its group
    assert track.GetParentGroup() is not None
    # duplicate must not inherit group membership
    assert dup.GetParentGroup() is None
    assert dup.GetStart() == track.GetStart()
    assert dup.GetEnd() == track.GetEnd()


@pytest.mark.skipif(KICAD_VERSION >= (10, 0, 7), reason="Not applicable")
@requires_pcbnew("workaround for SWIG iterators")
def test_swig_iterator_without_next(request, monkeypatch) -> None:
    from kbplacer.backend.swig import ensure_swig_iterator_next  # noqa: PLC0415

    # simulate pcbnew build generated with SWIG which does not define legacy
    # `SwigPyIterator.next` used by KiCad's container iterators:
    template = (
        f"{request.fspath.dirname}/../examples/"
        "2x3-rotations-custom-diode-with-track-and-complex-footprint/"
        "diode_template.kicad_pcb"
    )
    board = pcbnew.LoadBoard(template)
    # SWIG 4.0 (KiCad 8) marks attribute cache of the class as invalid without clearing it.
    # Python does not clear it on `delattr` then and could still find `next`. Lookup of
    # anything not cached makes it valid again.
    assert not hasattr(pcbnew.SwigPyIterator, "not_looked_up_before")
    monkeypatch.delattr(pcbnew.SwigPyIterator, "next")
    with pytest.raises(AttributeError, match="has no attribute 'next'"):
        board.GetTracks()

    ensure_swig_iterator_next()
    assert len(board.GetTracks()) == 18
