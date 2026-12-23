# SPDX-FileCopyrightText: 2026 adamws <adamws@users.noreply.github.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""KiCad >= 11: board in memory, a copy of what KiCad has.

There is no KiCad inside of this process anymore. Each request to it takes milliseconds
and kbplacer asks about thousands of things, so the board is read once, everything is
done here, and changes are sent when it is saved (``ipc``). Nothing here needs KiCad or
the client of its API.

Results must be the same as from older versions, so transformations follow what KiCad 10
does with footprints: positions of pads are absolute and each move, rotation and flip
changes them, rounded to nanometres.
"""

from __future__ import annotations

import copy
import itertools
import math
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, NamedTuple, Optional, Sequence, Tuple

from ..geometry import round_half_away

# identifiers of layers in the API (`BoardLayer`)
F_CU = 3
B_CU = 34

PTH = "PTH"
SMD = "SMD"
CONN = "CONN"
NPTH = "NPTH"

# kinds of tracks
SEGMENT = "segment"
ARC = "arc"
VIA = "via"

# order in which items were made, KiCad orders items of connectivity by address
_serial = itertools.count(1)


class Vector(NamedTuple):
    x: int
    y: int

    def __add__(self, other: Any) -> Vector:  # type: ignore[override]
        return Vector(self.x + other.x, self.y + other.y)

    def __sub__(self, other: Vector) -> Vector:
        return Vector(self.x - other.x, self.y - other.y)

    def __str__(self) -> str:
        return f"({self.x}, {self.y})"


ORIGIN = Vector(0, 0)


def _sin_cos(angle: float) -> Tuple[float, float]:
    half = math.sqrt(0.5)
    exact = {45: (half, half), 135: (half, -half), 225: (-half, -half)}
    exact[315] = (-half, half)
    if angle in exact:
        return exact[angle]  # type: ignore[index]
    return math.sin(math.radians(angle)), math.cos(math.radians(angle))


def rotate_vector(point: Vector, angle: float, center: Vector = ORIGIN) -> Vector:
    """`RotatePoint` of KiCad, positive angle is counter-clockwise"""
    angle %= 360
    x, y = point - center
    if angle == 0:
        return point
    if angle == 90:  # noqa: PLR2004
        rotated = Vector(y, -x)
    elif angle == 180:  # noqa: PLR2004
        rotated = Vector(-x, -y)
    elif angle == 270:  # noqa: PLR2004
        rotated = Vector(-y, x)
    else:
        sin, cos = _sin_cos(angle)
        rotated = Vector(
            round_half_away(y * sin + x * cos), round_half_away(y * cos - x * sin)
        )
    return center + rotated


def _normalize180(angle: float) -> float:
    """To (-180, 180]"""
    angle %= 360
    return angle - 360 if angle > 180 else angle  # noqa: PLR2004


def _flip_layer(layer: int) -> int:
    return {F_CU: B_CU, B_CU: F_CU}.get(layer, layer)


Transform = Callable[[Vector], Vector]

# kinds of graphics, SEGMENT and ARC are there too
CIRCLE = "circle"
RECTANGLE = "rectangle"
POLYGON = "polygon"
BEZIER = "bezier"
TEXT = "text"


@dataclass
class Graphic:
    """Drawing of a footprint or a part of custom pad"""

    kind: str
    # segment, arc (with the middle) and bezier: consecutive points, circle: center and
    # any point on it, rectangle and polygon: corners, text: position
    points: List[Vector]
    width: int = 0
    filled: bool = False
    corner_radius: int = 0  # of rectangle
    # text only
    text: str = ""
    angle: float = 0
    keep_upright: bool = False
    mirrored: bool = False
    turned: bool = (
        False  # by 180 degrees to be readable, justification is opposite then
    )
    native: Any = None

    def transform(self, function: Transform) -> None:
        self.points = [function(p) for p in self.points]


@dataclass
class PadShape:
    """Copper of a pad on one layer"""

    kind: str
    size: Tuple[int, int]
    offset: Vector = ORIGIN
    corner_ratio: float = 0
    chamfer_ratio: float = 0
    # top left, top right, bottom right, bottom left
    chamfered: Tuple[bool, bool, bool, bool] = (False, False, False, False)
    trapezoid_delta: Vector = ORIGIN
    # custom shape only, relative to the shape's position and not rotated
    anchor: str = CIRCLE
    primitives: List[Graphic] = field(default_factory=list)

    @property
    def corner_radius(self) -> int:
        return round_half_away(min(self.size) * self.corner_ratio)

    def flip(self) -> None:
        """Turn over the horizontal axis"""
        self.offset = Vector(self.offset.x, -self.offset.y)
        self.trapezoid_delta = Vector(self.trapezoid_delta.x, -self.trapezoid_delta.y)
        top_left, top_right, bottom_right, bottom_left = self.chamfered
        self.chamfered = (bottom_left, bottom_right, top_right, top_left)
        for primitive in self.primitives:
            primitive.transform(lambda p: Vector(p.x, -p.y))


@dataclass(eq=False)
class Pad:
    id: str
    number: str
    position: Vector
    angle: float
    attribute: str
    # copper only, from the front to the back
    layers: List[int]
    # the one of F_CU is for layers which are not here
    shapes: Dict[int, PadShape]
    drill: Tuple[int, int] = (0, 0)
    net: str = ""
    pin_function: str = ""
    pin_is_free: bool = False
    clearance: Optional[int] = None
    footprint: Any = field(default=None, repr=False)
    serial: int = field(default_factory=lambda: next(_serial))

    def shape(self, layer: int) -> PadShape:
        return self.shapes.get(layer, self.shapes[F_CU])

    @property
    def main_layer(self) -> int:
        if self.attribute in (PTH, NPTH) or not self.layers:
            return F_CU
        return self.layers[0]

    def transform(self, function: Transform) -> None:
        self.position = function(self.position)

    def flip(self, axis: int) -> None:
        self.position = Vector(self.position.x, 2 * axis - self.position.y)
        self.angle = -self.angle
        self.layers = sorted(map(_flip_layer, self.layers))
        for shape in self.shapes.values():
            shape.flip()
        if B_CU in self.shapes:
            shapes = self.shapes
            shapes[F_CU], shapes[B_CU] = shapes[B_CU], shapes[F_CU]


@dataclass(eq=False)
class Footprint:
    id: str
    reference: str
    value: str
    library: str
    name: str
    position: Vector
    angle: float
    flipped: bool
    pads: List[Pad]
    clearance: Optional[int] = None
    # Drawings as they were read, with changes to apply. Only the outline and collisions
    # need them, so reading and changing them is postponed
    read_graphics: Callable[[], List[Graphic]] = lambda: []
    operations: List[Callable[[Graphic], None]] = field(default_factory=list)
    board: Any = field(default=None, repr=False)
    native: Any = field(default=None, repr=False)
    on_board: bool = False  # if KiCad has it
    changed: bool = False
    _graphics: Optional[List[Graphic]] = field(default=None, repr=False)

    def __post_init__(self) -> None:
        for pad in self.pads:
            pad.footprint = self

    def graphics(self) -> List[Graphic]:
        if self._graphics is None:
            self._graphics = self.read_graphics()
        for operation in self.operations:
            for graphic in self._graphics:
                operation(graphic)
        self.operations = []
        return self._graphics

    def move(self, offset: Vector) -> None:
        def _move(point: Vector) -> Vector:
            return point + offset

        if offset == ORIGIN:
            return
        self.changed = True
        self.position += offset
        for pad in self.pads:
            pad.transform(_move)
        self.operations.append(lambda g: g.transform(_move))

    def rotate(self, center: Vector, angle: float) -> None:
        self.move(rotate_vector(self.position, angle, center) - self.position)
        center = self.position

        def _rotate(point: Vector) -> Vector:
            return rotate_vector(point, angle, center)

        def _rotate_graphic(graphic: Graphic) -> None:
            graphic.transform(_rotate)
            graphic.angle = (graphic.angle + angle) % 360
            if graphic.keep_upright and graphic.angle >= 180:  # noqa: PLR2004
                graphic.angle -= 180
                graphic.turned = not graphic.turned

        self.changed = True
        self.angle = _normalize180(self.angle + angle)
        for pad in self.pads:
            pad.transform(_rotate)
            pad.angle += angle
        self.operations.append(_rotate_graphic)

    def flip(self) -> None:
        """To the other side, turning over the horizontal axis"""
        axis = self.position.y

        def _flip_graphic(graphic: Graphic) -> None:
            graphic.transform(lambda p: Vector(p.x, 2 * axis - p.y))
            graphic.angle = (180 - graphic.angle) % 360
            graphic.mirrored = not graphic.mirrored

        self.changed = True
        self.flipped = not self.flipped
        self.angle = _normalize180(-self.angle)
        for pad in self.pads:
            pad.flip(axis)
        self.operations.append(_flip_graphic)


@dataclass(eq=False)
class Track:
    """Track, arc or via"""

    id: str
    kind: str
    start: Vector
    end: Vector
    width: int
    layer: int
    net: str = ""
    mid: Vector = ORIGIN  # of arc
    # via only
    drill: int = 0
    is_through: bool = True
    is_free: bool = False
    bottom_layer: int = B_CU
    widths: Dict[int, int] = field(default_factory=dict)  # where it is not `width`
    board: Any = field(default=None, repr=False)
    native: Any = field(default=None, repr=False)
    on_board: bool = False  # if KiCad has it
    changed: bool = False
    serial: int = field(default_factory=lambda: next(_serial))

    def transform(self, function: Transform) -> None:
        self.changed = True
        self.start, self.end = function(self.start), function(self.end)
        self.mid = function(self.mid)

    def move(self, offset: Vector) -> None:
        self.transform(lambda p: p + offset)

    def rotate(self, center: Vector, angle: float) -> None:
        self.transform(lambda p: rotate_vector(p, angle, center))


@dataclass
class EdgeSegment:
    start: Vector
    end: Vector
    width: int


class NetClass(NamedTuple):
    clearance: int = 200_000
    track_width: int = 200_000


class DesignRules(NamedTuple):
    min_clearance: int = 0
    hole_clearance: int = 250_000


@dataclass(eq=False)
class Board:
    path: str = ""
    footprints: List[Footprint] = field(default_factory=list)
    tracks: List[Track] = field(default_factory=list)
    nets: List[str] = field(default_factory=list)
    copper_layers: Sequence[int] = (F_CU, B_CU)
    # what is not sent to KiCad yet
    new_edges: List[EdgeSegment] = field(default_factory=list)
    removed: List[str] = field(default_factory=list)
    rules: DesignRules = DesignRules()
    # by names of nets
    netclasses: Dict[str, NetClass] = field(default_factory=dict)
    # where the board is in KiCad, see `ipc.Document`
    document: Any = None

    def netclass(self, net: str) -> NetClass:
        if net not in self.netclasses and self.document is not None:
            self.document.read_netclasses(self)
        return self.netclasses.get(net) or self.netclasses.get("") or NetClass()


def new_id() -> str:
    return str(uuid.uuid4())


# Codes of nets, KiCad 11 identifies nets only by name
_net_codes: Dict[str, int] = {"": 0}
_net_names: List[str] = [""]


def _get_code_of_net(name: str) -> int:
    if name not in _net_codes:
        _net_codes[name] = len(_net_names)
        _net_names.append(name)
    return _net_codes[name]


# The rest are functions of the backend, see `swig` for the other implementation


def get_board_path(board: Board) -> str:
    return board.path


def get_footprints(board: Board) -> List[Footprint]:
    return list(board.footprints)


def find_footprint(board: Board, reference: str) -> Optional[Footprint]:
    return next((f for f in board.footprints if f.reference == reference), None)


def get_tracks(board: Board) -> List[Track]:
    """Tracks, arcs and vias"""
    return list(board.tracks)


def get_sorted_pads(board: Board) -> List[Pad]:
    """Pads sorted by X, then by Y coordinate"""
    pads = [p for f in board.footprints for p in f.pads]
    return sorted(pads, key=lambda p: p.position)


def add_item(board: Board, item: Any) -> None:
    item.board = board
    (board.footprints if isinstance(item, Footprint) else board.tracks).append(item)


def remove_item(board: Board, item: Any) -> None:
    items: List[Any] = (
        board.footprints if isinstance(item, Footprint) else board.tracks  # type: ignore[assignment]
    )
    items[:] = [i for i in items if i is not item]
    if item.on_board:
        board.removed.append(item.id)


def get_layer_name(_board: Board, layer: int) -> str:
    return {F_CU: "F.Cu", B_CU: "B.Cu"}.get(layer, f"In{layer - F_CU}.Cu")


def create_net(board: Board, name: str) -> str:
    if name not in board.nets:
        board.nets.append(name)
    return name


def add_edge_segment(
    board: Board, start: Sequence[int], end: Sequence[int], width: int
) -> None:
    """Add a straight part of the board outline"""
    board.new_edges.append(EdgeSegment(Vector(*start), Vector(*end), width))


def get_id(item: Any) -> str:
    return item.id


def get_position(item: Any) -> Vector:
    return item.start if isinstance(item, Track) else item.position


def move(item: Any, offset: Vector) -> None:
    item.move(offset)


def rotate(item: Any, rotation_reference: Vector, angle: float) -> None:
    """Positive angle is clockwise"""
    item.rotate(rotation_reference, -angle)


def get_layer(item: Any) -> int:
    return item.main_layer if isinstance(item, Pad) else item.layer


def is_on_layer(item: Any, layer: int) -> bool:
    if isinstance(item, Pad):
        return layer in item.layers
    if item.kind == VIA:
        return item.layer <= layer <= item.bottom_layer
    return item.layer == layer


def get_net_code(item: Any) -> int:
    """0 when not connected"""
    return _get_code_of_net(item.net)


def set_net_code(item: Any, net_code: int) -> None:
    set_net(item, _net_names[net_code])


def get_net_name(item: Any) -> str:
    return item.net


def get_net(item: Any) -> str:
    return item.net


def set_net(item: Any, net: str) -> None:
    if item.net != net:
        item.net = net
        (item.footprint if isinstance(item, Pad) else item).changed = True


def get_connectivity_key(item: Any) -> int:
    return item.serial


def duplicate_footprint(footprint: Footprint) -> Footprint:
    return _duplicate(footprint)


def _duplicate(item: Any) -> Any:
    result = copy.copy(item)
    result.id = new_id()
    result.on_board = False
    result.changed = True
    if isinstance(item, Footprint):
        # `graphics` must not change these of the original
        result._graphics = copy.deepcopy(item._graphics)
        result.operations = list(item.operations)
        result.pads = [copy.copy(p) for p in item.pads]
        for pad in result.pads:
            pad.id = new_id()
            pad.footprint = result
            pad.shapes = copy.deepcopy(pad.shapes)
            pad.serial = next(_serial)
    else:
        result.serial = next(_serial)
    return result


def get_reference(footprint: Footprint) -> str:
    return footprint.reference


def set_reference(footprint: Footprint, value: str) -> None:
    footprint.reference = value
    footprint.changed = True


def set_value(footprint: Footprint, value: str) -> None:
    footprint.value = value
    footprint.changed = True


def get_library_id(footprint: Footprint) -> str:
    """NICKNAME:NAME"""
    return f"{footprint.library}:{footprint.name}"


def set_position(footprint: Footprint, position: Vector) -> None:
    footprint.move(position - footprint.position)


def get_orientation(footprint: Footprint) -> float:
    return footprint.angle


def is_flipped(footprint: Footprint) -> bool:
    return footprint.flipped


def flip(footprint: Footprint) -> None:
    """Move to the other side, turning over the horizontal axis"""
    footprint.flip()


def get_pads(footprint: Footprint) -> List[Pad]:
    return list(footprint.pads)


def find_pad(footprint: Footprint, number: str) -> Optional[Pad]:
    return next((p for p in footprint.pads if p.number == number), None)


def get_pad_number(pad: Pad) -> str:
    return pad.number


def get_pad_footprint(pad: Pad) -> Footprint:
    return pad.footprint


def get_parent_id(pad: Pad) -> str:
    return pad.footprint.id


def get_pad_orientation(pad: Pad) -> float:
    return pad.angle


def get_pad_attribute(pad: Pad) -> str:
    return pad.attribute


def set_pin_function(pad: Pad, value: str) -> None:
    pad.pin_function = value
    pad.footprint.changed = True


def get_copper_layers(pad: Pad) -> List[int]:
    return pad.layers


def is_layer_enabled(board: Board, layer: int) -> bool:
    return layer in board.copper_layers


def new_track(  # noqa: PLR0913
    board: Board,
    start: Vector,
    end: Vector,
    *,
    layer: int,
    width: int,
    net_code: int = 0,
) -> Track:
    """Track which is not on the board yet"""
    net = _net_names[net_code]
    return Track(new_id(), SEGMENT, start, end, width, layer, net, board=board)


def new_via(board: Board, position: Vector, *, diameter: int, drill: int) -> Track:
    """Through via which is not on the board yet"""
    return Track(
        new_id(), VIA, position, position, diameter, F_CU, drill=drill, board=board
    )


def duplicate_track(item: Track) -> Track:
    return _duplicate(item)


def is_via(track: Track) -> bool:
    return track.kind == VIA


def is_arc(track: Track) -> bool:
    return track.kind == ARC


def is_through_via(via: Track) -> bool:
    return via.is_through


def get_start(track: Track) -> Vector:
    return track.start


def get_end(track: Track) -> Vector:
    return track.end


def get_width(track: Track) -> int:
    """Diameter in case of via"""
    return track.width


def get_drill(via: Track) -> int:
    return via.drill


def move_to_net_of_board(board: Board, track: Track) -> None:
    """Prepare track from other board, nets of the same name must be in both"""
    if track.net and track.net not in board.nets:
        msg = f"There is no net {track.net} on the board"
        raise RuntimeError(msg)
