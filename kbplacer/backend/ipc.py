# SPDX-FileCopyrightText: 2026 adamws <adamws@users.noreply.github.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Reading boards from KiCad and writing them back, using its IPC API.

Boards from files are opened by `kicad-cli api-server` running in the background, which
is started when it is needed for the first time. It can have one board open, so these are
swapped. It works on copies in a temporary directory: KiCad puts lock and settings files
next to boards which it opens, and a board must not change until it is saved.

KiCad 10 does not have `api-server`. Only the board open in its window can be changed, files
of templates are read and written by `pcbnew_files.py`.
"""

from __future__ import annotations

import atexit
import functools
import json
import logging
import math
import re
import shutil
import subprocess
import sys
import tempfile
import weakref
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from kipy import KiCad
from kipy.board_types import (
    ArcTrack,
    Barcode,
    BoardLayer,
    BoardSegment,
    BoardShape,
    BoardText,
    BoardTextBox,
    FootprintInstance,
    Net,
    Via,
    ViaType,
    Zone,
)
from kipy.board_types import Track as KiCadTrack
from kipy.common_types import Text
from kipy.geometry import Angle, Vector2
from kipy.proto.board import board_types_pb2
from kipy.proto.board.board_commands_pb2 import BoardFlipDirection
from kipy.proto.common.types import DocumentType, KiCadObjectType, base_types_pb2

from ..defaults import IPC_SINCE
from ..geometry import arc_points, convex_hull, round_half_away
from ..kicad_version import KICAD_VERSION, find_kicad_cli
from ..plugin_error import PluginError
from . import polygons
from .model import (
    ARC,
    B_CU,
    BEZIER,
    CIRCLE,
    CONN,
    F_CU,
    NPTH,
    ORIGIN,
    POLYGON,
    PTH,
    RECTANGLE,
    SEGMENT,
    SMD,
    TEXT,
    VIA,
    Board,
    DesignRules,
    Footprint,
    Graphic,
    NetClass,
    Pad,
    PadShape,
    Track,
    Vector,
    duplicate_footprint,
    new_id,
    rotate_vector,
)

logger = logging.getLogger(__name__)

TIMEOUT_MS = 60_000

HAS_API_SERVER = KICAD_VERSION >= IPC_SINCE

ITEM_TYPES = [
    KiCadObjectType.KOT_PCB_FOOTPRINT,
    KiCadObjectType.KOT_PCB_TRACE,
    KiCadObjectType.KOT_PCB_ARC,
    KiCadObjectType.KOT_PCB_VIA,
]

PAD_TYPES = {
    board_types_pb2.PT_PTH: PTH,
    board_types_pb2.PT_SMD: SMD,
    board_types_pb2.PT_EDGE_CONNECTOR: CONN,
    board_types_pb2.PT_NPTH: NPTH,
}
PAD_SHAPES = {
    board_types_pb2.PSS_CIRCLE: "circle",
    board_types_pb2.PSS_RECTANGLE: "rect",
    board_types_pb2.PSS_OVAL: "oval",
    board_types_pb2.PSS_TRAPEZOID: "trapezoid",
    board_types_pb2.PSS_ROUNDRECT: "roundrect",
    board_types_pb2.PSS_CHAMFEREDRECT: "chamfered",
    board_types_pb2.PSS_CUSTOM: "custom",
}


# connection


class Document:
    """Board from a file, open in the background KiCad when needed"""

    is_gui = False

    def __init__(self, name: str, *, read_only: bool = False) -> None:
        directory = tempfile.mkdtemp(prefix="kbplacer-")
        # `TemporaryDirectory` can ignore errors only since python 3.10
        weakref.finalize(self, shutil.rmtree, directory, ignore_errors=True)
        self.path = Path(directory) / name
        self.read_only = read_only

    @staticmethod
    def of_file(path: Path, *, read_only: bool = False) -> Document:
        document = Document(path.name, read_only=read_only)
        shutil.copyfile(path, document.path)
        document.copy_settings(path)
        return document

    def copy_settings(self, board: Path) -> None:
        """Project has netclasses and the other file has custom design rules"""
        for suffix in (".kicad_pro", ".kicad_dru"):
            path = board.with_suffix(suffix)
            if path.is_file():
                shutil.copyfile(path, self.path.with_suffix(suffix))

    @property
    def native(self) -> Any:
        return _server.activate(self)

    def read_netclasses(self, board: Board) -> None:
        """Of all nets, one request for each net would be slow"""
        nets = self.native.get_nets()
        if not {n.name for n in nets}.issuperset(board.nets):
            # KiCad knows only nets which are used by something
            push(board)
            nets = self.native.get_nets()
        for name, c in self.native.get_netclass_for_nets(nets).items():
            board.netclasses[name] = NetClass(c.clearance or 0, c.track_width or 0)

    def read_rules(self) -> DesignRules:
        return _read_rules(self.native)

    def push_board(self, board: Board) -> None:
        _push_items(self.native, board)

    def save_as(self, path: Path, *, with_project: bool) -> None:
        self.native.save_as(str(path), overwrite=True, include_project=False)
        project = path.with_suffix(".kicad_pro")
        if with_project and not project.exists():
            self.native.save()
            created = self.path.with_suffix(".kicad_pro")
            if created.is_file():
                shutil.copyfile(created, project)


class OpenDocument:
    """Board which the user has open in KiCad"""

    is_gui = True
    read_only = False

    def __init__(self, native: Any) -> None:
        self.native = native

    @property
    def path(self) -> str:
        """Empty when the board was never saved"""
        specifier = self.native.document
        if not specifier.board_filename:
            return ""
        return str(Path(specifier.project.path) / specifier.board_filename)

    read_netclasses = Document.read_netclasses

    def push_board(self, board: Board) -> None:
        # one commit is one step to undo
        commit = self.native.begin_commit()
        try:
            _push_items(self.native, board)
        except Exception:
            self.native.drop_commit(commit)
            raise
        self.native.push_commit(commit, "Run kbplacer")

    def save_as(self, path: Path, *, with_project: bool) -> None:
        del with_project
        self.native.save_as(str(path), overwrite=True, include_project=False)

    def read_rules(self) -> DesignRules:
        if HAS_API_SERVER:
            return _read_rules(self.native)
        # there is no request for them, changes which were not saved yet are not seen
        project = Path(self.path).with_suffix(".kicad_pro")
        try:
            content = json.loads(project.read_text(encoding="utf-8"))
            rules = content["board"]["design_settings"]["rules"]
        except (OSError, ValueError, KeyError):
            logger.info(f"There are no design rules in {project}, using default")
            rules = {}
        default = DesignRules()

        def _get(name: str, default_value: int) -> int:
            return round(rules[name] * 1e6) if name in rules else default_value

        return DesignRules(
            _get("min_clearance", default.min_clearance),
            _get("min_hole_clearance", default.hole_clearance),
        )


class _Server:
    def __init__(self) -> None:
        self._kicad: Optional[KiCad] = None
        self._board: Any = None
        # weak, boards which nobody uses do not have to be kept
        self._active: Optional[weakref.ReferenceType[Document]] = None

    @property
    def kicad(self) -> KiCad:
        if self._kicad is None:
            if not HAS_API_SERVER:
                msg = "KiCad older than 11 can't open files using its IPC API"
                raise RuntimeError(msg)
            path = find_kicad_cli()
            if not path:
                msg = "Could not find `kicad-cli`, it is needed to open boards"
                raise RuntimeError(msg)
            # by default token is the one of KiCad's window which started the plugin
            self._kicad = KiCad(
                headless=True,
                kicad_cli_path=path,
                kicad_token="",
                timeout_ms=TIMEOUT_MS,
            )
            atexit.register(self.close)
        return self._kicad

    def activate(self, document: Document) -> Any:
        active = self._active() if self._active else None
        if active is document:
            return self._board
        if self._board is not None:
            if active is not None and not active.read_only:
                self._board.save()
            self.kicad.close_document(self._board.document)
            self._board = self._active = None
        path = str(document.path)
        if document.path.exists():
            self.kicad.open_document(path, DocumentType.DOCTYPE_PCB)
        else:
            self.kicad.create_document(path, DocumentType.DOCTYPE_PCB)
        self._board = self.kicad.get_board()
        self._active = weakref.ref(document)
        return self._board

    def close(self) -> None:
        if self._kicad is not None:
            self._kicad.close()
        self._kicad = self._board = self._active = None


_server = _Server()
# KiCad's window, if there is any
_window: Optional[KiCad] = None


# reading


def _vector(proto: Any) -> Vector:
    return Vector(proto.x_nm, proto.y_nm)


def _to_vector2(vector: Any) -> Vector2:
    return Vector2.from_xy(vector.x, vector.y)


def _read_pad(proto: Any) -> Pad:
    stack = proto.pad_stack
    shapes = {s.layer: _read_pad_shape(s) for s in stack.copper_layers}
    layers = sorted(x for x in set(stack.layers) if F_CU <= x <= B_CU)
    if stack.type == board_types_pb2.PST_FRONT_INNER_BACK:
        inner = shapes.get(F_CU + 1)
        shapes.update({x: inner for x in layers if inner and F_CU < x < B_CU})
    if F_CU not in shapes:
        shapes[F_CU] = next(iter(shapes.values()), PadShape("circle", (0, 0)))
    drill = stack.drill.diameter
    has_clearance = proto.HasField("copper_clearance_override")
    return Pad(
        id=proto.id.value,
        number=proto.number,
        position=_vector(proto.position),
        angle=stack.angle.value_degrees,
        attribute=PAD_TYPES.get(proto.type, SMD),
        layers=layers,
        shapes=shapes,
        drill=(drill.x_nm, drill.y_nm),
        net=proto.net.name,
        pin_function=proto.symbol_pin.name,
        pin_is_free=proto.symbol_pin.type == base_types_pb2.EPT_FREE,
        clearance=proto.copper_clearance_override.value_nm if has_clearance else None,
    )


def _read_pad_shape(proto: Any) -> PadShape:
    corners = proto.chamfered_corners
    is_round = proto.custom_anchor_shape != board_types_pb2.PSS_RECTANGLE
    return PadShape(
        kind=PAD_SHAPES[proto.shape],
        size=(proto.size.x_nm, proto.size.y_nm),
        offset=_vector(proto.offset),
        corner_ratio=proto.corner_rounding_ratio,
        chamfer_ratio=proto.chamfer_ratio,
        chamfered=(
            corners.top_left,
            corners.top_right,
            corners.bottom_right,
            corners.bottom_left,
        ),
        trapezoid_delta=_vector(proto.trapezoid_delta),
        anchor=CIRCLE if is_round else RECTANGLE,
        primitives=[g for s in proto.custom_shapes for g in _read_shape(s.shape)],
    )


def _read_poly_line(proto: Any) -> List[Vector]:
    points: List[Vector] = []
    for node in proto.nodes:
        if node.HasField("arc"):
            arc = node.arc
            start, mid, end = map(_vector, (arc.start, arc.mid, arc.end))
            on_arc = arc_points(start, mid, end)
            points += [Vector(*map(round_half_away, p)) for p in on_arc]
        else:
            points.append(_vector(node.point))
    return points


def _read_shape(proto: Any) -> List[Graphic]:
    kind = proto.WhichOneof("geometry")
    width = proto.attributes.stroke.width.value_nm
    filled = proto.attributes.fill.fill_type == base_types_pb2.GFT_FILLED
    if kind == "polygon":
        outlines = [_read_poly_line(p.outline) for p in proto.polygon.polygons]
        return [Graphic(POLYGON, points, width, filled) for points in outlines]
    names = {
        "segment": (SEGMENT, ("start", "end")),
        "arc": (ARC, ("start", "mid", "end")),
        "circle": (CIRCLE, ("center", "radius_point")),
        "bezier": (BEZIER, ("start", "control1", "control2", "end")),
    }
    if kind in names:
        name, fields = names[kind]
        geometry = getattr(proto, kind)
        points = [_vector(getattr(geometry, f)) for f in fields]
        return [Graphic(name, points, width, filled)]
    if kind == "rectangle":
        rectangle = proto.rectangle
        a, b = _vector(rectangle.top_left), _vector(rectangle.bottom_right)
        points = [a, Vector(b.x, a.y), b, Vector(a.x, b.y)]
        radius = rectangle.corner_radius.value_nm
        return [Graphic(RECTANGLE, points, width, filled, radius)]
    if kind in ("ellipse", "ellipse_arc"):
        ellipse = getattr(proto, kind)
        center, rotation = _vector(ellipse.center), ellipse.rotation.value_degrees
        size = (ellipse.major_radius.value_nm, ellipse.minor_radius.value_nm)
        points = [
            center
            + rotate_vector(
                Vector(
                    round_half_away(size[0] * math.cos(math.pi * i / 32)),
                    round_half_away(size[1] * math.sin(math.pi * i / 32)),
                ),
                -rotation,
            )
            for i in range(64)
        ]
        return [Graphic(POLYGON, points, width, filled)]
    logger.debug(f"Ignoring unknown shape: {kind}")
    return []


def _read_graphics(native: FootprintInstance) -> List[Graphic]:
    """What counts to the size of a footprint, so without its fields"""
    result: List[Graphic] = []
    private_layers = set(native.definition.private_layers)
    for item in native.definition.items:
        if getattr(item, "layer", None) in private_layers:
            continue
        if isinstance(item, BoardShape):
            result += _read_shape(item.proto.shape)
        elif isinstance(item, BoardText):
            result.append(_read_text(item))
        elif isinstance(item, BoardTextBox):
            a, b = (Vector(p.x, p.y) for p in (item.top_left, item.bottom_right))
            points = [a, Vector(b.x, a.y), b, Vector(a.x, b.y)]
            angle, center = item.attributes.angle, item.top_left
            points = [
                rotate_vector(p, angle, Vector(center.x, center.y)) for p in points
            ]
            result.append(Graphic(POLYGON, points, 0, filled=True))
        elif isinstance(item, Barcode):
            center = Vector(item.position.x, item.position.y)
            points = [
                rotate_vector(p, item.orientation.degrees) + center
                for p in polygons.rectangle_points(item.width, item.height)
            ]
            result.append(Graphic(POLYGON, points, 0, filled=True))
        elif isinstance(item, Zone):
            for filled in item.proto.filled_polygons:
                for polygon in filled.shapes.polygons:
                    points = _read_poly_line(polygon.outline)
                    result.append(Graphic(POLYGON, points, 0, filled=True))
    return result


def _read_text(item: BoardText) -> Graphic:
    return Graphic(
        TEXT,
        [Vector(item.position.x, item.position.y)],
        text=item.value,
        angle=item.attributes.angle,
        keep_upright=item.attributes.keep_upright,
        mirrored=item.attributes.mirrored,
        native=item.as_text(),
    )


def _read_footprint(native: FootprintInstance) -> Footprint:
    clearance = native.overrides.copper_clearance
    return Footprint(
        id=native.id.value,
        reference=native.reference_field.text.value,
        value=native.value_field.text.value,
        library=native.definition.id.library,
        name=native.definition.id.name,
        position=Vector(native.position.x, native.position.y),
        angle=native.orientation.degrees,
        flipped=native.layer == BoardLayer.BL_B_Cu,
        pads=[_read_pad(p.proto) for p in native.definition.pads],
        clearance=clearance,
        read_graphics=functools.partial(_read_graphics, native),
        native=native,
    )


def _read_track(native: Any) -> Track:
    proto = native.proto
    track = Track(
        id=native.id.value,
        kind=SEGMENT,
        start=ORIGIN,
        end=ORIGIN,
        width=0,
        layer=F_CU,
        net=native.net.name,
        native=native,
    )
    if isinstance(native, Via):
        track.kind = VIA
        track.start = track.end = track.mid = _vector(proto.position)
        stack = proto.pad_stack
        track.widths = {s.layer: s.size.x_nm for s in stack.copper_layers}
        track.width = next(iter(track.widths.values()))
        track.layer, track.bottom_layer = stack.drill.start_layer, stack.drill.end_layer
        track.drill = native.drill_diameter
        track.is_through = native.type == ViaType.VT_THROUGH
        track.is_free = native.is_free
        return track
    track.start, track.end = _vector(proto.start), _vector(proto.end)
    track.width, track.layer = native.width, native.layer
    if isinstance(native, ArcTrack):
        track.kind = ARC
        track.mid = _vector(proto.mid)
    return track


def _read_rules(native: Any) -> DesignRules:
    constraints = native.get_design_rules().rules.constraints
    return DesignRules(constraints.min_clearance, constraints.hole_clearance)


def _read_board(path: str, document: Any) -> Board:
    native = document.native
    layers = [x for x in native.get_enabled_layers() if F_CU <= x <= B_CU]
    board = Board(
        path=path,
        nets=[n.name for n in native.get_nets()],
        copper_layers=sorted(layers),
        rules=document.read_rules(),
        document=document,
    )
    for native_item in native.get_items(ITEM_TYPES):
        item: Any
        if isinstance(native_item, FootprintInstance):
            item = _read_footprint(native_item)
            board.footprints.append(item)
        else:
            item = _read_track(native_item)
            board.tracks.append(item)
        item.board = board
        item.on_board = True
    return board


# writing


def push(board: Board) -> None:
    """Send changes to KiCad"""
    board.document.push_board(board)


def _push_items(native: Any, board: Board) -> None:
    _push_footprints(native, board)
    _push_tracks(native, board)
    if board.new_edges:
        segments = []
        for edge in board.new_edges:
            segment = BoardSegment()
            segment.start, segment.end = _to_vector2(edge.start), _to_vector2(edge.end)
            segment.layer = BoardLayer.BL_Edge_Cuts
            segment.attributes.stroke.width = edge.width
            segments.append(segment)
        native.create_items(segments)
        board.new_edges = []
    if board.removed:
        native.remove_items_by_id([_kiid(i) for i in board.removed])
        board.removed = []


def _kiid(value: str) -> Any:
    return base_types_pb2.KIID(value=value)


def _copy_native(item: Any) -> Any:
    """To be created as a new item. Constructors copy the message"""
    native = type(item.native)(item.native.proto)
    native.proto.id.value = item.id
    native.proto.ClearField("parent")
    return native


def _push_footprints(native: Any, board: Board) -> None:
    by_id = {f.id: f for f in board.footprints}

    def _update(items: Sequence[Any]) -> None:
        # KiCad returns what it really has now
        for item in items:
            footprint = by_id[item.id.value]
            footprint.native = item
            for pad, native_pad in zip(footprint.pads, item.definition.pads):
                pad.id = native_pad.id.value

    # position and side are changed later, `native` is still where it was read
    new = [f for f in board.footprints if not f.on_board]
    if new:
        _update(native.create_items([_copy_footprint(f) for f in new]))
        for footprint in new:
            footprint.on_board = True

    # there is no other way to flip, items which it returns do not have all changes
    to_flip = [
        f
        for f in board.footprints
        if f.flipped != (f.native.layer == BoardLayer.BL_B_Cu)
    ]
    if to_flip:
        ids = [_kiid(f.id) for f in to_flip]
        native.flip_items_by_id(ids, BoardFlipDirection.BFD_TOP_BOTTOM)
        _update(native.get_items_by_id(ids))

    changed = [f for f in board.footprints if f.changed]
    for footprint in changed:
        _apply_footprint(footprint)
        footprint.changed = False
    if changed:
        _update(native.update_items([f.native for f in changed]))


def _copy_footprint(footprint: Footprint) -> FootprintInstance:
    proto = board_types_pb2.FootprintInstance()
    proto.CopyFrom(footprint.native.proto)
    proto.id.value = footprint.id
    native = FootprintInstance(proto)
    native.definition.id.library = footprint.library
    native.definition.id.name = footprint.name
    return native


def _apply_footprint(footprint: Footprint) -> None:
    native = footprint.native
    native.reference_field.text.value = footprint.reference
    native.value_field.text.value = footprint.value
    # these move everything what is in the footprint
    if native.orientation.degrees != footprint.angle:
        native.orientation = Angle.from_degrees(footprint.angle)
    native.position = _to_vector2(footprint.position)
    for pad, native_pad in zip(footprint.pads, native.definition.pads):
        native_pad.position = _to_vector2(pad.position)
        native_pad.net = Net(name=pad.net)
        native_pad.symbol_pin.name = pad.pin_function


def _push_tracks(native: Any, board: Board) -> None:
    by_id = {t.id: t for t in board.tracks}
    new = [t for t in board.tracks if not t.on_board]
    changed = [t for t in board.tracks if t.on_board and t.changed]
    for track in changed:
        _apply_track(track, track.native)
    result = []
    if new:
        natives = [_apply_track(t, _new_native_track(t)) for t in new]
        result += native.create_items(natives)
    if changed:
        result += native.update_items([t.native for t in changed])
    for item in result:
        by_id[item.id.value].native = item
    for track in [*new, *changed]:
        track.on_board, track.changed = True, False


def _new_native_track(track: Track) -> Any:
    if track.native is not None:
        return _copy_native(track)
    native: Any
    if track.kind == VIA:
        native = Via()
        native.diameter = track.width
        native.drill_diameter = track.drill
        if not track.is_through:
            native.type = ViaType.VT_BLIND
            native.padstack.drill.start_layer = track.layer
            native.padstack.drill.end_layer = track.bottom_layer
    else:
        native = ArcTrack() if track.kind == ARC else KiCadTrack()
        native.width = track.width
        native.layer = track.layer
    native.proto.id.value = track.id
    return native


def _apply_track(track: Track, native: Any) -> Any:
    native.net = Net(name=track.net)
    if track.kind == VIA:
        native.position = _to_vector2(track.start)
        return native
    native.start, native.end = _to_vector2(track.start), _to_vector2(track.end)
    if track.kind == ARC:
        native.mid = _to_vector2(track.mid)
    return native


# files, KiCad 10


def _run_pcbnew(*args: str) -> None:
    script = Path(__file__).with_name("pcbnew_files.py")
    result = subprocess.run(
        [sys.executable, str(script), *args],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        logger.error(f"{script.name} failed: {result.stderr}")
        reason = (result.stderr.strip() or "unknown error").splitlines()[-1]
        msg = (
            "IPC API of KiCad 10 can't open files of templates, and it was not possible "
            f"to use `pcbnew` module for that: {reason}\n"
            "Use the other button of the plugin or KiCad 11"
        )
        raise PluginError(msg)


def _read_file(path: str) -> Board:
    """Without what is needed only for boards which are going to be changed"""
    if not Path(path).is_file():
        raise FileNotFoundError(path)
    with tempfile.TemporaryDirectory(prefix="kbplacer-") as directory:
        result = Path(directory) / "board.json"
        _run_pcbnew("read", str(path), str(result))
        content = json.loads(result.read_text(encoding="utf-8"))
    board = Board(path=str(path), nets=content["nets"])
    for data in content["footprints"]:
        data["position"] = Vector(*data["position"])
        data["pads"] = [
            Pad(
                id=pad["id"],
                number=pad["number"],
                position=Vector(*pad["position"]),
                angle=0,
                attribute="",
                layers=[],
                shapes={},
                net=pad["net"],
            )
            for pad in data["pads"]
        ]
        board.footprints.append(Footprint(**data, board=board))
    for data in content["tracks"]:
        for name in {"start", "end", "mid"} & data.keys():
            data[name] = Vector(*data[name])
        board.tracks.append(Track(**data, board=board))
    return board


def _write_file(
    path: str, footprints: Sequence[Footprint], tracks: Sequence[Track]
) -> None:
    """Footprints must be copies of these from the open board"""
    nets = {p.net for f in footprints for p in f.pads} | {t.net for t in tracks}
    names = ["kind", "start", "end", "mid", "width", "layer", "bottom_layer", "drill"]
    names += ["is_through", "net"]
    template = {
        "nets": sorted(nets - {""}),
        "footprints": [
            {
                "source": f.native.id.value,
                "reference": f.reference,
                "position": f.position,
                "angle": f.angle,
                "flipped": f.flipped,
                "pad_nets": [p.net for p in f.pads],
            }
            for f in footprints
        ],
        "tracks": [{n: getattr(t, n) for n in names} for t in tracks],
    }
    assert _window is not None
    with tempfile.TemporaryDirectory(prefix="kbplacer-") as directory:
        content = Path(directory) / "template.json"
        content.write_text(json.dumps(template), encoding="utf-8")
        source = Path(directory) / "source.kicad_pcb"
        _window.get_board().save_as(str(source), include_project=False)
        _run_pcbnew("write", str(content), str(source), str(Path(path).absolute()))


# functions of the backend


def load_board(path: str) -> Board:
    if not HAS_API_SERVER:
        return _read_file(path)
    return _read_board(str(path), Document.of_file(Path(path)))


def load_template(path: str) -> Board:
    """Board to be only read"""
    if not HAS_API_SERVER:
        return _read_file(path)
    return _read_board(str(path), Document.of_file(Path(path), read_only=True))


def get_open_document() -> OpenDocument:
    """KiCad's window, when it started this process as a plugin"""
    global _window  # noqa: PLW0603
    _window = KiCad(timeout_ms=TIMEOUT_MS)
    return OpenDocument(_window.get_board())


def read_open_board(document: OpenDocument) -> Board:
    return _read_board(document.path, document)


def create_board(path: Optional[str] = None) -> Board:
    """New board, without `path` it is not meant to be saved"""
    if path is None:
        return Board()
    document = Document(Path(path).name)
    # project may be there already, with netclasses
    document.copy_settings(Path(path))
    return Board(path=str(path), document=document)


def save_board(board: Board, path: str) -> None:
    _save(board, path, with_project=True)


def _save(board: Board, path: str, *, with_project: bool) -> None:
    push(board)
    board.document.save_as(Path(path), with_project=with_project)


def save_template(
    path: str, footprints: Sequence[Footprint], tracks: Sequence[Track]
) -> None:
    """Save items, which are not on any board, as a new board without project"""
    if not HAS_API_SERVER:
        _write_file(path, footprints, tracks)
        return
    board = create_board(path)
    for item in footprints:
        item.board = board
        board.footprints.append(item)
    for track in tracks:
        track.board = board
        board.tracks.append(track)
    _save(board, path, with_project=False)


def get_selected_footprints(board: Board) -> List[Footprint]:
    """Selected in KiCad's window"""
    if board.document is None or not board.document.is_gui:
        return []
    selection: Set[str] = {i.id.value for i in board.document.native.get_selection()}
    footprints = [f for f in board.footprints if f.id in selection]
    if selection and not footprints:
        logger.info("No footprints selected")
    return footprints


_footprints: Dict[Tuple[Path, str, float], Footprint] = {}


def load_footprint(library_path: str, name: str, nickname: str) -> Optional[Footprint]:
    """Footprint from `.pretty` directory, `nickname` is how the library is called in
    KiCad"""
    path = Path(library_path) / f"{name}.kicad_mod"
    if not path.is_file():
        return None
    key = (path.resolve(), nickname, path.stat().st_mtime)
    if key not in _footprints:
        _footprints[key] = _load_footprint(path, nickname)
    return duplicate_footprint(_footprints[key])


def _load_footprint(path: Path, nickname: str) -> Footprint:
    """The API gives footprints only from configured libraries, so it is loaded as a board
    with nothing else"""
    content = path.read_text(encoding="utf-8")
    # Content is parsed according to the version of the board. Files without version are
    # from KiCad 5
    version = re.search(r"\(version (\d+)\)", content)
    document = Document("footprint.kicad_pcb", read_only=True)
    document.path.write_text(
        f"(kicad_pcb (version {version[1] if version else 20171130})"
        f' (generator "kbplacer") {content})',
        encoding="utf-8",
    )
    (native,) = document.native.get_footprints()
    footprint = _read_footprint(native)
    footprint.id = new_id()
    footprint.library, footprint.name = nickname, path.stem
    return footprint


# Texts relative to their position, by message with everything what matters
_text_points: Dict[bytes, List[Vector]] = {}


def _text_to_draw(footprint: Footprint, graphic: Graphic) -> Tuple[Text, float]:
    variables = {
        "REFERENCE": footprint.reference,
        "VALUE": footprint.value,
        "FOOTPRINT_NAME": footprint.name,
        "FOOTPRINT_LIBRARY": footprint.library,
    }
    angle = graphic.angle % 360
    if graphic.keep_upright:
        # to (-90, 90]
        angle = -((90 - angle) % 180 - 90)
    text = Text(graphic.native.proto)
    text.position = Vector2.from_xy(0, 0)
    text.value = re.sub(
        r"\$\{(\w+)\}", lambda m: variables.get(m[1], m[0]), graphic.text
    )
    attributes = text.attributes
    attributes.angle = angle
    attributes.mirrored = graphic.mirrored
    if graphic.turned:
        # left (1) with right (3) and top (1) with bottom (3)
        attributes.horizontal_alignment = 4 - attributes.horizontal_alignment
        attributes.vertical_alignment = 4 - attributes.vertical_alignment
    return text, angle


def _read_text_shapes(texts: List[Text]) -> None:
    kicad = _server.kicad if HAS_API_SERVER or _window is None else _window
    for text, shapes in zip(texts, kicad.get_text_as_shapes(texts)):
        points = []
        for shape in shapes.proto.shapes:
            for graphic in _read_shape(shape):
                points += polygons.graphic_points(graphic)
        _text_points[text.proto.SerializeToString(deterministic=True)] = points


def _get_text_points(footprint: Footprint, graphic: Graphic) -> List[Vector]:
    """Corners of the bounding box, which is rotated with the text"""
    text, angle = _text_to_draw(footprint, graphic)
    key = text.proto.SerializeToString(deterministic=True)
    if key not in _text_points:
        # one request for texts of all footprints, others will be needed soon
        footprints = footprint.board.footprints if footprint.board else [footprint]
        texts = {}
        for other in [text] + [
            _text_to_draw(f, g)[0]
            for f in footprints
            for g in f.graphics()
            if g.kind == TEXT
        ]:
            texts[other.proto.SerializeToString(deterministic=True)] = other
        _read_text_shapes([t for k, t in texts.items() if k not in _text_points])
    points = [rotate_vector(p, -angle) for p in _text_points[key]]
    if not points:
        return []
    margin = polygons.ERROR
    left, right = min(p.x for p in points), max(p.x for p in points)
    top, bottom = min(p.y for p in points), max(p.y for p in points)
    corners = [
        Vector(x, y)
        for x in (left - margin, right + margin)
        for y in (top - margin, bottom + margin)
    ]
    return [rotate_vector(c, angle) + graphic.points[0] for c in corners]


def footprint_hull_points(footprint: Footprint) -> List[Tuple[int, int]]:
    """Vertices of the footprint's bounding hull"""
    points: List[Vector] = []
    for graphic in footprint.graphics():
        if graphic.kind == TEXT:
            points += _get_text_points(footprint, graphic)
        else:
            points += polygons.graphic_points(graphic)
    for pad in footprint.pads:
        points += polygons.pad_points(pad)
    if len(points) < 3:  # noqa: PLR2004
        size = 2_000_000
        points = [p + footprint.position for p in polygons.rectangle_points(size, size)]
    return [(int(x), int(y)) for x, y in convex_hull(points)]
