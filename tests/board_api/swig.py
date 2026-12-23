# SPDX-FileCopyrightText: 2026 adamws <adamws@users.noreply.github.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Board interface for tests on top of the SWIG `pcbnew` module (KiCad < 11)"""

from __future__ import annotations

import shutil
import tempfile
from contextlib import contextmanager
from typing import Any, Iterator, List, Optional, Sequence, Union
from unittest.mock import patch

import pcbnew

from kbplacer.element_position import Side

from ..kicad_version import KICAD_VERSION
from .interface import (
    Board,
    BoardApi,
    Box,
    Footprint,
    KbplacerView,
    Layer,
    Net,
    Pad,
    PathLike,
    Point,
    Track,
    TrackKind,
)

LAYERS = {
    Layer.F_CU: pcbnew.F_Cu,
    Layer.B_CU: pcbnew.B_Cu,
    Layer.EDGE_CUTS: pcbnew.Edge_Cuts,
}
LAYER_BY_ID = {v: k for k, v in LAYERS.items()}


def _vector(point: Point) -> Any:
    if KICAD_VERSION < (7, 0, 0):
        return pcbnew.wxPoint(point.x, point.y)
    return pcbnew.VECTOR2I(point.x, point.y)


def _point(vector: Any) -> Point:
    return Point(vector.x, vector.y)


def _rotate(item: pcbnew.BOARD_ITEM, center: Point, angle: float) -> None:
    """Positive angle is clockwise, as layout editors (and kbplacer) have it"""
    if KICAD_VERSION < (7, 0, 0):
        item.Rotate(_vector(center), angle * -10)
    else:
        item.Rotate(_vector(center), pcbnew.EDA_ANGLE(angle * -1, pcbnew.DEGREES_T))


def _set_net(board: pcbnew.BOARD, item: Any, name: str) -> None:
    if not name:
        item.SetNetCode(0)
        return
    net = board.FindNet(name)
    if net is None:
        net = pcbnew.NETINFO_ITEM(board, name, board.GetNetCount())
        if KICAD_VERSION < (8, 0, 0):
            board.GetNetInfo().AppendNet(net)
        board.Add(net)
    item.SetNet(net)


def _new_track(
    board: pcbnew.BOARD, start: Point, end: Point, layer: Layer, width: int = 250_000
) -> pcbnew.PCB_TRACK:
    track = pcbnew.PCB_TRACK(board)
    track.SetStart(_vector(start))
    track.SetEnd(_vector(end))
    track.SetWidth(width)
    track.SetLayer(LAYERS[layer])
    return track


class SwigPad(Pad):
    def __init__(self, board: pcbnew.BOARD, native: pcbnew.PAD) -> None:
        self._board = board
        self.native = native

    @property
    def number(self) -> str:  # type: ignore[override]
        return self.native.GetNumber()

    @property
    def position(self) -> Point:  # type: ignore[override]
        return _point(self.native.GetPosition())

    @property
    def size(self) -> Point:  # type: ignore[override]
        return Point(self.native.GetSizeX(), self.native.GetSizeY())

    @property
    def net(self) -> str:  # type: ignore[override]
        return str(self.native.GetNetname())

    @net.setter
    def net(self, value: str) -> None:
        _set_net(self._board, self.native, value)

    @property
    def pin_function(self) -> str:  # type: ignore[override]
        return str(self.native.GetPinFunction())

    def is_on_layer(self, layer: Layer) -> bool:
        return self.native.IsOnLayer(LAYERS[layer])

    def contains(self, point: Point) -> bool:
        return self.native.HitTest(_vector(point))


class SwigFootprint(Footprint):
    def __init__(self, board: pcbnew.BOARD, native: pcbnew.FOOTPRINT) -> None:
        self._board = board
        self.native = native

    @property
    def reference(self) -> str:  # type: ignore[override]
        return self.native.GetReference()

    @reference.setter
    def reference(self, value: str) -> None:
        self.native.SetReference(value)

    @property
    def value(self) -> str:  # type: ignore[override]
        return self.native.GetValue()

    @property
    def position(self) -> Point:  # type: ignore[override]
        return _point(self.native.GetPosition())

    @position.setter
    def position(self, value: Point) -> None:
        self.native.SetPosition(_vector(value))

    @property
    def orientation(self) -> float:  # type: ignore[override]
        return self.native.GetOrientationDegrees()

    @orientation.setter
    def orientation(self, value: float) -> None:
        diff = self.orientation - value
        if diff != 0:
            _rotate(self.native, self.position, diff)

    @property
    def side(self) -> Side:  # type: ignore[override]
        return Side.BACK if self.native.IsFlipped() else Side.FRONT

    @side.setter
    def side(self, value: Side) -> None:
        if value != self.side:
            self.native.Flip(self.native.GetPosition(), False)
            if KICAD_VERSION >= (9, 0, 0):
                # flips left-right since KiCad 9, make it top-bottom as before
                _rotate(self.native, self.position, 180)

    @property
    def lib_id(self) -> str:  # type: ignore[override]
        return str(self.native.GetFPID().GetUniStringLibId())

    @property
    def pads(self) -> List[Pad]:  # type: ignore[override]
        return [SwigPad(self._board, p) for p in self.native.Pads()]

    def rotate(self, center: Point, angle: float) -> None:
        _rotate(self.native, center, angle)


class SwigTrack(Track):
    def __init__(self, board: pcbnew.BOARD, native: pcbnew.PCB_TRACK) -> None:
        self._board = board
        self.native = native

    @property
    def kind(self) -> TrackKind:  # type: ignore[override]
        return {
            pcbnew.PCB_TRACE_T: TrackKind.SEGMENT,
            pcbnew.PCB_ARC_T: TrackKind.ARC,
            pcbnew.PCB_VIA_T: TrackKind.VIA,
        }[self.native.Type()]

    @property
    def start(self) -> Point:  # type: ignore[override]
        return _point(self.native.GetStart())

    @property
    def end(self) -> Point:  # type: ignore[override]
        return _point(self.native.GetEnd())

    @property
    def width(self) -> int:  # type: ignore[override]
        if self.kind == TrackKind.VIA and KICAD_VERSION >= (9, 0, 0):
            width = self.native.GetWidth(pcbnew.F_Cu)
            assert width == self.native.GetWidth(pcbnew.B_Cu)
            return width
        return self.native.GetWidth()

    @property
    def drill(self) -> int:  # type: ignore[override]
        return self.native.GetDrillValue()

    @property
    def is_through(self) -> bool:  # type: ignore[override]
        return self.native.GetViaType() == pcbnew.VIATYPE_THROUGH

    @property
    def layer(self) -> Layer:  # type: ignore[override]
        return LAYER_BY_ID[self.native.GetLayer()]

    @property
    def net(self) -> str:  # type: ignore[override]
        return str(self.native.GetNetname())

    @net.setter
    def net(self, value: str) -> None:
        _set_net(self._board, self.native, value)

    def move(self, offset: Point) -> None:
        self.native.Move(_vector(offset))

    def rotate(self, center: Point, angle: float) -> None:
        _rotate(self.native, center, angle)


class SwigKbplacerView(KbplacerView):
    def __init__(self, board: pcbnew.BOARD) -> None:
        self.board = board

    def item(self, item: Union[Footprint, Pad, Track]) -> Any:
        return item.native  # type: ignore[union-attr]

    def point(self, point: Point) -> pcbnew.VECTOR2I:
        # kbplacer uses VECTOR2I on all versions
        return pcbnew.VECTOR2I(point.x, point.y)

    def new_track(self, start: Point, end: Point, layer: Layer, net: str = "") -> Any:
        track = SwigTrack(self.board, _new_track(self.board, start, end, layer))
        track.net = net
        return track.native

    def footprint(self, item: pcbnew.FOOTPRINT) -> Footprint:
        return SwigFootprint(self.board, item)

    def track(self, item: pcbnew.PCB_TRACK) -> Track:
        return SwigTrack(self.board, item)

    def selection(self, items: Sequence[Union[Footprint, Track]]) -> Any:
        return patch(
            "pcbnew.GetCurrentSelection", return_value=[self.item(i) for i in items]
        )


class SwigBoard(Board):
    def __init__(self, native: pcbnew.BOARD) -> None:
        self.native = native

    @property
    def footprints(self) -> List[Footprint]:
        return [SwigFootprint(self.native, f) for f in self.native.GetFootprints()]

    @property
    def tracks(self) -> List[Track]:
        return [SwigTrack(self.native, t) for t in self.native.GetTracks()]

    @property
    def nets(self) -> List[Net]:
        return [
            Net(n.GetNetCode(), str(n.GetNetname()), str(n.GetNetClassName()))
            for n in self.native.GetNetsByNetcode().values()
        ]

    def add_footprint(self, library: PathLike, name: str, ref: str) -> Footprint:
        f = pcbnew.FootprintLoad(str(library), name)
        f.SetReference(ref)
        self.native.Add(f)
        return SwigFootprint(self.native, f)

    def add_track(
        self, start: Point, end: Point, layer: Layer, width: int = 250_000
    ) -> Track:
        track = _new_track(self.native, start, end, layer, width)
        self.native.Add(track)
        return SwigTrack(self.native, track)

    def add_arc(self, start: Point, mid: Point, end: Point, layer: Layer) -> Track:
        arc = pcbnew.PCB_ARC(self.native)
        arc.SetStart(_vector(start))
        arc.SetMid(_vector(mid))
        arc.SetEnd(_vector(end))
        arc.SetWidth(250_000)
        arc.SetLayer(LAYERS[layer])
        self.native.Add(arc)
        return SwigTrack(self.native, arc)

    def remove(self, item: Union[Footprint, Track]) -> None:
        self.native.RemoveNative(item.native)  # type: ignore[union-attr]

    def set_netclass(self, net: str, netclass: str) -> None:
        netclasses = self.native.GetNetClasses()
        if KICAD_VERSION < (7, 0, 0):
            found = netclasses.Find(netclass)
        else:
            found = netclasses[netclass]
        self.native.FindNet(net).SetNetClass(found)

    def edges_bounding_box(self) -> Optional[Box]:
        box = self.native.GetBoardEdgesBoundingBox()
        if box.GetArea() == 0:
            return None
        return Box(box.GetLeft(), box.GetTop(), box.GetRight(), box.GetBottom())

    def save(self, path: PathLike) -> None:
        self.native.Save(str(path))

    @contextmanager
    def kbplacer(self) -> Iterator[KbplacerView]:
        yield SwigKbplacerView(self.native)


class SwigBoardApi(BoardApi):
    name = "swig"

    def __init__(self) -> None:
        self._projects: List[str] = []

    def create_board(self, project_file: Optional[PathLike] = None) -> Board:
        if project_file is None:
            return SwigBoard(pcbnew.CreateEmptyBoard())
        directory = tempfile.mkdtemp(prefix="kbplacer-tests-")
        self._projects.append(directory)
        shutil.copy(project_file, f"{directory}/board.kicad_pro")
        return SwigBoard(pcbnew.NewBoard(f"{directory}/board.kicad_pcb"))

    def load_board(self, path: PathLike) -> Board:
        return SwigBoard(pcbnew.LoadBoard(str(path)))

    def wrap_board(self, board: pcbnew.BOARD) -> Board:
        return SwigBoard(board)

    def close(self) -> None:
        for directory in self._projects:
            shutil.rmtree(directory, ignore_errors=True)
