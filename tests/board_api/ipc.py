# SPDX-FileCopyrightText: 2026 adamws <adamws@users.noreply.github.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Board interface for tests on top of the KiCad IPC API (KiCad >= 10)

The server has a single board open but tests may use many, so each board has a file and
is opened in the server when needed.

Changes are collected and sent when something is read, so everything what tests read has
been through KiCad.
"""

from __future__ import annotations

import fnmatch
import json
import math
import shutil
import tempfile
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple, Union

from kipy.board_types import (
    ArcTrack,
    BoardLayer,
    FootprintInstance,
    ViaType,
)
from kipy.board_types import Net as KiCadNet
from kipy.board_types import Pad as KiCadPad
from kipy.board_types import Track as KiCadTrack
from kipy.board_types import Via as KiCadVia
from kipy.geometry import Angle, PolyLine, Vector2
from kipy.proto.board.board_commands_pb2 import BoardFlipDirection
from kipy.proto.common.types import KiCadObjectType

from kbplacer.backend import get_board_path, load_board, save_board
from kbplacer.element_position import Side

from ..kicad_version import KICAD_VERSION
from . import HEADLESS_SINCE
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
from .ipc_server import EMPTY_BOARD, IpcServer, copy_of

LAYERS = {
    Layer.F_CU: BoardLayer.BL_F_Cu,
    Layer.B_CU: BoardLayer.BL_B_Cu,
    Layer.EDGE_CUTS: BoardLayer.BL_Edge_Cuts,
}
LAYER_BY_ID = {v: k for k, v in LAYERS.items()}


def _vector(point: Point) -> Vector2:
    return Vector2.from_xy(point.x, point.y)


def _point(vector: Vector2) -> Point:
    return Point(vector.x, vector.y)


def _round(value: float) -> int:
    # as `KiROUND`, half away from zero
    return int(math.copysign(math.floor(abs(value) + 0.5), value))


def _rotate_point(point: Point, center: Point, angle: float) -> Point:
    """The same as `RotatePoint` in KiCad, but positive angle is clockwise"""
    x, y = point - center
    angle = -angle % 360
    exact: Dict[float, Tuple[int, int]] = {
        0: (x, y),
        90: (y, -x),
        180: (-x, -y),
        270: (-y, x),
    }
    if angle in exact:
        return center + exact[angle]
    sin, cos = math.sin(math.radians(angle)), math.cos(math.radians(angle))
    return center + (_round(y * sin + x * cos), _round(y * cos - x * sin))


def _is_inside(outline: PolyLine, point: Point) -> bool:
    nodes = [_point(n.point) for n in outline.nodes]
    result = False
    for a, b in zip(nodes, nodes[1:] + nodes[:1]):
        if (a.y > point.y) != (b.y > point.y):
            x = a.x + (point.y - a.y) * (b.x - a.x) / (b.y - a.y)
            if point.x < x:
                result = not result
    return result


class IpcPad(Pad):
    def __init__(self, footprint: IpcFootprint, pad_id: str) -> None:
        self._footprint = footprint
        self.id = pad_id

    def _find(self, footprint: FootprintInstance) -> KiCadPad:
        return next(p for p in footprint.definition.pads if p.id.value == self.id)

    @property
    def _pad(self) -> KiCadPad:
        return self._find(self._footprint.read())

    @property
    def number(self) -> str:  # type: ignore[override]
        return self._find(self._footprint.board.peek(self._footprint.id)).number

    @property
    def position(self) -> Point:  # type: ignore[override]
        return _point(self._pad.position)

    @property
    def size(self) -> Point:  # type: ignore[override]
        return _point(self._pad.padstack.copper_layers[0].size)

    @property
    def net(self) -> str:  # type: ignore[override]
        return self._pad.net.name

    @net.setter
    def net(self, value: str) -> None:
        self._find(self._footprint.write()).net = KiCadNet(name=value)

    @property
    def pin_function(self) -> str:  # type: ignore[override]
        return self._pad.symbol_pin.name

    def is_on_layer(self, layer: Layer) -> bool:
        return LAYERS[layer] in self._pad.padstack.layers

    def contains(self, point: Point) -> bool:
        # there is `hit_test` but in KiCad 10 it is wrong for pads of flipped footprints
        layer = Layer.F_CU if self.is_on_layer(Layer.F_CU) else Layer.B_CU
        polygon = self._footprint.board.native.get_pad_shapes_as_polygons(
            self._pad, LAYERS[layer]
        )
        if polygon is None:
            return False
        return _is_inside(polygon.outline, point) and not any(
            _is_inside(h, point) for h in polygon.holes
        )


class IpcFootprint(Footprint):
    def __init__(self, board: IpcBoard, footprint_id: str) -> None:
        self.board = board
        self.id = footprint_id

    def read(self) -> FootprintInstance:
        return self.board.read(self.id)

    def write(self) -> FootprintInstance:
        return self.board.write(self.id)

    @property
    def reference(self) -> str:  # type: ignore[override]
        return self.read().reference_field.text.value

    @reference.setter
    def reference(self, value: str) -> None:
        self.write().reference_field.text.value = value

    @property
    def value(self) -> str:  # type: ignore[override]
        return self.read().value_field.text.value

    @property
    def position(self) -> Point:  # type: ignore[override]
        return _point(self.read().position)

    @position.setter
    def position(self, value: Point) -> None:
        self.write().position = _vector(value)

    @property
    def orientation(self) -> float:  # type: ignore[override]
        return self.read().orientation.degrees

    @orientation.setter
    def orientation(self, value: float) -> None:
        self.write().orientation = Angle.from_degrees(value)

    @property
    def side(self) -> Side:  # type: ignore[override]
        return Side.BACK if self.read().layer == BoardLayer.BL_B_Cu else Side.FRONT

    @side.setter
    def side(self, value: Side) -> None:
        if value != self.side:
            self.board.flip(self.id)

    @property
    def lib_id(self) -> str:  # type: ignore[override]
        lib_id = self.read().definition.id
        return f"{lib_id.library}:{lib_id.name}" if lib_id.library else lib_id.name

    @property
    def pads(self) -> List[Pad]:  # type: ignore[override]
        footprint = self.board.peek(self.id)
        return [IpcPad(self, p.id.value) for p in footprint.definition.pads]

    def rotate(self, center: Point, angle: float) -> None:
        self.position = _rotate_point(self.position, center, angle)
        self.orientation = self.orientation - angle


class IpcTrack(Track):
    def __init__(self, board: IpcBoard, track_id: str) -> None:
        self.board = board
        self.id = track_id

    def read(self) -> Any:
        return self.board.read(self.id)

    @property
    def kind(self) -> TrackKind:  # type: ignore[override]
        track = self.read()
        if isinstance(track, KiCadVia):
            return TrackKind.VIA
        return TrackKind.ARC if isinstance(track, ArcTrack) else TrackKind.SEGMENT

    @property
    def start(self) -> Point:  # type: ignore[override]
        track = self.read()
        return _point(track.position if isinstance(track, KiCadVia) else track.start)

    @property
    def end(self) -> Point:  # type: ignore[override]
        track = self.read()
        return _point(track.position if isinstance(track, KiCadVia) else track.end)

    @property
    def width(self) -> int:  # type: ignore[override]
        track = self.read()
        return track.diameter if isinstance(track, KiCadVia) else track.width

    @property
    def drill(self) -> int:  # type: ignore[override]
        return self.read().drill_diameter

    @property
    def is_through(self) -> bool:  # type: ignore[override]
        return self.read().type == ViaType.VT_THROUGH

    @property
    def layer(self) -> Layer:  # type: ignore[override]
        track = self.read()
        if isinstance(track, KiCadVia):
            return LAYER_BY_ID[track.padstack.drill.start_layer]
        return LAYER_BY_ID[track.layer]

    @property
    def net(self) -> str:  # type: ignore[override]
        return self.read().net.name

    @net.setter
    def net(self, value: str) -> None:
        self.board.write(self.id).net = KiCadNet(name=value)

    def _transform(self, function: Any) -> None:
        track = self.board.write(self.id)
        names = {KiCadVia: ["position"], ArcTrack: ["start", "mid", "end"]}
        for name in names.get(type(track), ["start", "end"]):
            setattr(track, name, _vector(function(_point(getattr(track, name)))))

    def move(self, offset: Point) -> None:
        self._transform(lambda p: p + offset)

    def rotate(self, center: Point, angle: float) -> None:
        self._transform(lambda p: _rotate_point(p, center, angle))


class IpcBoard(Board):
    def __init__(
        self,
        api: IpcBoardApi,
        path: Path,
        project: Optional[Path] = None,
        from_test: bool = True,
    ) -> None:
        self._api = api
        # content of the board when it is not open in the server
        self._path = path
        # if it is an unchanged file of the test, maybe in format of older KiCad
        self._from_test = from_test
        # with netclasses, KiCad does not need it because only kbplacer uses them
        self._project = project
        # items as known to the server, None when not read yet
        self._items: Optional[Dict[str, Any]] = None
        # ids of items created and changed here, not in the server yet
        self._created: Dict[str, None] = {}
        self._changed: Dict[str, None] = {}
        # if there is anything what `_path` does not have
        self._modified = False

    # access to the server

    @property
    def native(self) -> Any:
        """Board in the server, up to date with changes made here"""
        self._activate()
        self._flush()
        return self._api.server.board

    def _activate(self) -> None:
        server = self._api.server
        if server.active is self:
            return
        server.open(self._path, self)
        items = server.board.get_items(
            [
                KiCadObjectType.KOT_PCB_FOOTPRINT,
                KiCadObjectType.KOT_PCB_TRACE,
                KiCadObjectType.KOT_PCB_ARC,
                KiCadObjectType.KOT_PCB_VIA,
            ]
        )
        self._items = {i.id.value: i for i in items}

    def _store(self) -> None:
        """Make `_path` up to date"""
        if self._modified:
            path = self._api.new_file()
            self.native.save_as(str(path), overwrite=True, include_project=False)
            self._path = path
            self._from_test = False
            self._modified = False

    def deactivate(self) -> None:
        """Called by the server before it opens another board"""
        self._store()
        self._items = None

    def _flush(self) -> None:
        self._flush_created()
        changed = [self._cache[i] for i in self._changed]
        self._changed.clear()
        if changed:
            self._refresh(self._api.server.board.update_items(changed))

    def _flush_created(self) -> None:
        created = [self._cache[i] for i in self._created]
        for i in self._created:
            self._changed.pop(i, None)
        self._created.clear()
        if created:
            self._refresh(self._api.server.board.create_items(created))

    def _refresh(self, items: Any) -> None:
        # responses have the final state, for example ids of pads in new footprints
        self._cache.update({i.id.value: i for i in items})

    @property
    def _cache(self) -> Dict[str, Any]:
        self._activate()
        assert self._items is not None
        return self._items

    def read(self, item_id: str) -> Any:
        cache = self._cache
        self._flush()
        return cache[item_id]

    def peek(self, item_id: str) -> Any:
        """Like `read` but for what does not change, does not send pending changes"""
        cache = self._cache
        self._flush_created()
        return cache[item_id]

    def write(self, item_id: str) -> Any:
        """Item to be modified by the caller"""
        item = self._cache[item_id]
        self._changed[item_id] = None
        self._modified = True
        return item

    def flip(self, item_id: str) -> None:
        # use what the server returned, pads of the passed item are not updated
        item = self.read(item_id)
        self._modified = True
        self._refresh(self.native.flip_items([item], BoardFlipDirection.BFD_TOP_BOTTOM))

    def _create(self, item: Any) -> str:
        item_id = item.id.value
        self._cache[item_id] = item
        self._created[item_id] = None
        self._modified = True
        return item_id

    # interface

    @property
    def footprints(self) -> List[Footprint]:
        return [
            IpcFootprint(self, i)
            for i, item in self._cache.items()
            if isinstance(item, FootprintInstance)
        ]

    @property
    def tracks(self) -> List[Track]:
        return [
            IpcTrack(self, i)
            for i, item in self._cache.items()
            if not isinstance(item, FootprintInstance)
        ]

    @property
    def nets(self) -> List[Net]:
        names = {n.name for n in self.native.get_nets()} | {""}
        return [Net(0, name, self._netclass(name)) for name in sorted(names)]

    def _netclass(self, net: str) -> str:
        if self._project:
            settings = json.loads(self._project.read_text(encoding="utf-8"))
            patterns = settings.get("net_settings", {}).get("netclass_patterns") or []
            for p in patterns:
                if fnmatch.fnmatchcase(net, p["pattern"]):
                    return p["netclass"]
        return "Default"

    def add_footprint(self, library: PathLike, name: str, ref: str) -> Footprint:
        source = self._api.server.footprint(Path(library), name)
        footprint = copy_of(source, str(uuid.uuid4()))
        footprint.reference_field.text.value = ref
        return IpcFootprint(self, self._create(footprint))

    def _add_track(self, track: Any, layer: Layer, width: int) -> Track:
        track.proto.id.value = str(uuid.uuid4())
        track.layer = LAYERS[layer]
        track.width = width
        return IpcTrack(self, self._create(track))

    def add_track(
        self, start: Point, end: Point, layer: Layer, width: int = 250_000
    ) -> Track:
        track = KiCadTrack()
        track.start, track.end = _vector(start), _vector(end)
        return self._add_track(track, layer, width)

    def add_arc(self, start: Point, mid: Point, end: Point, layer: Layer) -> Track:
        arc = ArcTrack()
        arc.start, arc.mid, arc.end = _vector(start), _vector(mid), _vector(end)
        return self._add_track(arc, layer, 250_000)

    def remove(self, item: Union[Footprint, Track]) -> None:
        item_id = item.id  # type: ignore[union-attr]
        self.native.remove_items(self.read(item_id))
        self._modified = True
        del self._cache[item_id]

    def set_netclass(self, net: str, netclass: str) -> None:
        assert self._project is not None, "Netclasses need a project"
        settings = json.loads(self._project.read_text(encoding="utf-8"))
        names = [c["name"] for c in settings["net_settings"]["classes"]]
        assert netclass in names
        patterns = settings["net_settings"].get("netclass_patterns") or []
        patterns.append({"netclass": netclass, "pattern": net})
        settings["net_settings"]["netclass_patterns"] = patterns
        self._project.write_text(json.dumps(settings), encoding="utf-8")

    def edges_bounding_box(self) -> Optional[Box]:
        board = self.native
        edges = [s for s in board.get_shapes() if s.layer == BoardLayer.BL_Edge_Cuts]
        if not edges:
            return None
        boxes = [b for b in board.get_item_bounding_box(edges) if b is not None]
        return Box(
            min(b.pos.x for b in boxes),
            min(b.pos.y for b in boxes),
            max(b.pos.x + b.size.x for b in boxes),
            max(b.pos.y + b.size.y for b in boxes),
        )

    def save(self, path: PathLike) -> None:
        if self._items is None and not self._from_test:
            shutil.copyfile(self._path, path)
        else:
            self.native.save_as(str(path), overwrite=True, include_project=False)

    @contextmanager
    def kbplacer(self) -> Iterator[KbplacerView]:
        # also makes sure that KiCad accepts what the test prepared
        self._store()
        # kbplacer has its own connection to KiCad (SWIG before KiCad 11), give it the board
        # in a file and take the result back
        path = self._api.new_file()
        shutil.copyfile(self._path, path)
        if self._project:
            shutil.copyfile(self._project, path.with_suffix(".kicad_pro"))
        view = _view(path)
        try:
            yield view
        finally:
            save_board(view.board, str(path))
            self._path = path
            self._from_test = False
            self._items = None
            self._api.server.release(self)


def _view(path: Path) -> KbplacerView:
    if KICAD_VERSION >= HEADLESS_SINCE:
        from .model import ModelKbplacerView  # noqa: PLC0415

        return ModelKbplacerView(str(path))

    from .swig import SwigBoard, SwigKbplacerView  # noqa: PLC0415

    native = load_board(str(path))

    class View(SwigKbplacerView):
        def item(self, item: Union[Footprint, Pad, Track]) -> Any:
            board = SwigBoard(native)
            items: List[Any] = [*board.tracks, *board.footprints]
            if isinstance(item, IpcPad):
                items = [p for f in board.footprints for p in f.pads]
            item_id = item.id  # type: ignore[union-attr]
            (found,) = [i for i in items if i.native.m_Uuid.AsString() == item_id]
            return found.native

    return View(native)


class IpcBoardApi(BoardApi):
    name = "ipc"

    def __init__(self) -> None:
        self._directory = Path(tempfile.mkdtemp(prefix="kbplacer-tests-"))
        self._files = 0
        self.server = IpcServer(self._directory)

    def new_file(self) -> Path:
        self._files += 1
        return self._directory / f"{self._files}.kicad_pcb"

    def _new_board(self, path: PathLike, project: Optional[Path]) -> IpcBoard:
        # copy, the original may be changed later
        board = self.new_file()
        shutil.copyfile(path, board)
        return IpcBoard(self, board, self._copy_project(project))

    def _copy_project(self, project: Optional[Path]) -> Optional[Path]:
        if project is None or not project.is_file():
            return None
        # Under other name, KiCad must not find it next to the board
        result = self.new_file().with_suffix(".json")
        shutil.copyfile(project, result)
        return result

    def create_board(self, project_file: Optional[PathLike] = None) -> Board:
        project = Path(project_file) if project_file else None
        return self._new_board(EMPTY_BOARD, project)

    def load_board(self, path: PathLike) -> Board:
        return self._new_board(path, Path(path).with_suffix(".kicad_pro"))

    def wrap_board(self, board: Any) -> Board:
        path = self.new_file()
        name = get_board_path(board)
        save_board(board, str(path))
        return IpcBoard(
            self,
            path,
            self._copy_project(Path(name).with_suffix(".kicad_pro") if name else None),
            from_test=False,
        )

    def close(self) -> None:
        self.server.close()
        shutil.rmtree(self._directory, ignore_errors=True)
