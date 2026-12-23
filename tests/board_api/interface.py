# SPDX-FileCopyrightText: 2026 adamws <adamws@users.noreply.github.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""What tests need from KiCad to prepare boards and to check results.

Tests use only the types from this module, so the same test runs with the SWIG
`pcbnew` module (`swig.py`) and with the IPC API (`ipc.py`). kbplacer itself is
reached through `Board.kbplacer()`, the only place where its own board objects are
visible to tests.

Units are nanometres and degrees (counter-clockwise on screen, as in KiCad).
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from enum import Enum
from pathlib import Path
from typing import Any, List, NamedTuple, Optional, Sequence, Union

from kbplacer.element_position import Side

PathLike = Union[str, Path]


class Point(NamedTuple):
    x: int
    y: int

    def __add__(self, other: Any) -> Point:
        return Point(self.x + other[0], self.y + other[1])

    def __sub__(self, other: Any) -> Point:
        return Point(self.x - other[0], self.y - other[1])


def from_mm(value: float) -> int:
    # truncates, like `pcbnew.FromMM`
    return int(float(value) * 1_000_000)


def point_mm(x: float, y: float) -> Point:
    return Point(from_mm(x), from_mm(y))


class Box(NamedTuple):
    left: int
    top: int
    right: int
    bottom: int

    @property
    def area(self) -> int:
        return (self.right - self.left) * (self.bottom - self.top)

    def contains(self, point: Point) -> bool:
        return self.left <= point.x <= self.right and self.top <= point.y <= self.bottom


class Layer(Enum):
    F_CU = "F.Cu"
    B_CU = "B.Cu"
    EDGE_CUTS = "Edge.Cuts"


class TrackKind(Enum):
    SEGMENT = "segment"
    ARC = "arc"
    VIA = "via"


class Net(NamedTuple):
    # KiCad assigns codes when it loads a board, with IPC there are none (0)
    code: int
    name: str
    netclass: str


class Pad(ABC):
    number: str
    position: Point
    size: Point
    # name of the net, empty when not connected. Assigning creates missing nets
    net: str
    pin_function: str

    @abstractmethod
    def is_on_layer(self, layer: Layer) -> bool: ...

    @abstractmethod
    def contains(self, point: Point) -> bool:
        """If point is inside of the pad's copper"""


class Footprint(ABC):
    reference: str
    value: str
    position: Point
    # absolute, setting it rotates the footprint around its position
    orientation: float
    side: Side
    # `library:name`, only `name` when loaded from a path
    lib_id: str
    pads: List[Pad]

    @property
    def name(self) -> str:
        return self.lib_id.rpartition(":")[2]

    def pad(self, number: str) -> Pad:
        """First pad with this number"""
        for pad in self.pads:
            if pad.number == number:
                return pad
        msg = f"{self.reference} has no pad {number}"
        raise KeyError(msg)

    def move(self, offset: Point) -> None:
        self.position = self.position + offset

    @abstractmethod
    def rotate(self, center: Point, angle: float) -> None:
        """Unlike in `orientation`, positive angle is clockwise (as in kbplacer)"""


class Track(ABC):
    """Track segment, arc or via"""

    kind: TrackKind
    start: Point
    end: Point
    # diameter for vias
    width: int
    # of vias only
    drill: int
    is_through: bool
    # for vias the topmost one
    layer: Layer
    # When empty, KiCad may set it to the net of what the track touches. IPC does it
    # immediately, SWIG when the board is loaded from a file.
    net: str

    @property
    def position(self) -> Point:
        return self.start

    @abstractmethod
    def move(self, offset: Point) -> None: ...

    @abstractmethod
    def rotate(self, center: Point, angle: float) -> None:
        """See `Footprint.rotate`"""


class KbplacerView(ABC):
    """Board as kbplacer sees it, translates between test and kbplacer types"""

    # to be passed to kbplacer
    board: Any

    @abstractmethod
    def item(self, item: Union[Footprint, Pad, Track]) -> Any:
        """kbplacer's object for the test's `item`"""

    @abstractmethod
    def point(self, point: Point) -> Any: ...

    @abstractmethod
    def new_track(self, start: Point, end: Point, layer: Layer, net: str = "") -> Any:
        """kbplacer's track which is not on the board"""

    @abstractmethod
    def footprint(self, item: Any) -> Footprint:
        """Wrap footprint returned by kbplacer"""

    @abstractmethod
    def track(self, item: Any) -> Track:
        """Wrap track, arc or via returned by kbplacer"""

    @abstractmethod
    def selection(self, items: Sequence[Union[Footprint, Track]]) -> Any:
        """Context manager, inside of it `items` are selected in the editor"""


class Board(ABC):
    @property
    @abstractmethod
    def footprints(self) -> List[Footprint]: ...

    @property
    @abstractmethod
    def tracks(self) -> List[Track]: ...

    @property
    @abstractmethod
    def nets(self) -> List[Net]:
        """Including the unconnected one, with empty name"""

    @abstractmethod
    def add_footprint(self, library: PathLike, name: str, ref: str) -> Footprint:
        """Add footprint from `library` (path of a `.pretty` directory)"""

    @abstractmethod
    def add_track(
        self, start: Point, end: Point, layer: Layer, width: int = 250_000
    ) -> Track: ...

    @abstractmethod
    def add_arc(self, start: Point, mid: Point, end: Point, layer: Layer) -> Track: ...

    @abstractmethod
    def remove(self, item: Union[Footprint, Track]) -> None: ...

    @abstractmethod
    def set_netclass(self, net: str, netclass: str) -> None:
        """Net and netclass must exist, netclasses come from the project file"""

    @abstractmethod
    def edges_bounding_box(self) -> Optional[Box]:
        """Bounding box of the Edge.Cuts layer with line widths, None if empty"""

    @abstractmethod
    def save(self, path: PathLike) -> None: ...

    @abstractmethod
    def kbplacer(self) -> Any:
        """Context manager returning `KbplacerView`.

        Everything what kbplacer does with the board goes inside of it. Footprints,
        pads and tracks of this board obtained before are valid after it as well, and
        show changes made by kbplacer.
        """

    # shared helpers

    def find_footprint(self, reference: str) -> Optional[Footprint]:
        for f in self.footprints:
            if f.reference == reference:
                return f
        return None

    def footprint(self, reference: str) -> Footprint:
        f = self.find_footprint(reference)
        if f is None:
            msg = f"No footprint {reference} on board"
            raise KeyError(msg)
        return f


class BoardApi(ABC):
    name: str

    @abstractmethod
    def create_board(self, project_file: Optional[PathLike] = None) -> Board:
        """Empty board, with settings (netclasses) of `project_file` if given"""

    @abstractmethod
    def load_board(self, path: PathLike) -> Board: ...

    @abstractmethod
    def wrap_board(self, board: Any) -> Board:
        """Board created by kbplacer"""

    def close(self) -> None:
        """Called once, at the end of the test session"""
