# SPDX-FileCopyrightText: 2026 adamws <adamws@users.noreply.github.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""kbplacer's own board on KiCad >= 11, as seen by tests. It has no KiCad underneath, so
there is only what tests need to look at results before they are saved."""

from __future__ import annotations

from typing import Any, List, Sequence, Union
from unittest.mock import patch

from kbplacer import backend
from kbplacer.element_position import Side

from .interface import (
    Footprint,
    KbplacerView,
    Layer,
    Pad,
    Point,
    Track,
    TrackKind,
)

LAYERS = {Layer.F_CU: backend.F_CU, Layer.B_CU: backend.B_CU}


class _Item:
    def __init__(self, native: Any) -> None:
        self.native = native
        self.id = native.id

    def move(self, offset: Point) -> None:
        backend.move(self.native, backend.Vector(*offset))

    def rotate(self, center: Point, angle: float) -> None:
        backend.rotate(self.native, backend.Vector(*center), angle)

    @property
    def net(self) -> str:
        return backend.get_net_name(self.native)


class ModelPad(_Item, Pad):  # type: ignore[misc, override]
    @property
    def number(self) -> str:  # type: ignore[override]
        return self.native.number

    @property
    def position(self) -> Point:  # type: ignore[override]
        return Point(*self.native.position)

    @property
    def size(self) -> Point:  # type: ignore[override]
        return Point(*self.native.shape(self.native.main_layer).size)

    @property
    def pin_function(self) -> str:  # type: ignore[override]
        return self.native.pin_function

    def is_on_layer(self, layer: Layer) -> bool:
        return backend.is_on_layer(self.native, LAYERS[layer])

    def contains(self, point: Point) -> bool:
        return backend.is_inside_pad(self.native, backend.Vector(*point))


class ModelFootprint(_Item, Footprint):  # type: ignore[misc]
    @property
    def reference(self) -> str:  # type: ignore[override]
        return self.native.reference

    @property
    def value(self) -> str:  # type: ignore[override]
        return self.native.value

    @property
    def position(self) -> Point:  # type: ignore[override]
        return Point(*self.native.position)

    @position.setter
    def position(self, value: Point) -> None:
        backend.set_position(self.native, backend.Vector(*value))

    @property
    def orientation(self) -> float:  # type: ignore[override]
        return self.native.angle

    @property
    def side(self) -> Side:  # type: ignore[override]
        return Side.BACK if self.native.flipped else Side.FRONT

    @property
    def lib_id(self) -> str:  # type: ignore[override]
        return backend.get_library_id(self.native)

    @property
    def pads(self) -> List[Pad]:  # type: ignore[override]
        return [ModelPad(p) for p in self.native.pads]


class ModelTrack(_Item, Track):  # type: ignore[misc, override]
    @property
    def kind(self) -> TrackKind:  # type: ignore[override]
        return TrackKind(self.native.kind)

    @property
    def start(self) -> Point:  # type: ignore[override]
        return Point(*self.native.start)

    @property
    def end(self) -> Point:  # type: ignore[override]
        return Point(*self.native.end)

    @property
    def width(self) -> int:  # type: ignore[override]
        return self.native.width

    @property
    def drill(self) -> int:  # type: ignore[override]
        return self.native.drill

    @property
    def is_through(self) -> bool:  # type: ignore[override]
        return self.native.is_through

    @property
    def layer(self) -> Layer:  # type: ignore[override]
        return next(k for k, v in LAYERS.items() if v == self.native.layer)


class ModelKbplacerView(KbplacerView):
    def __init__(self, path: str) -> None:
        self.board = backend.load_board(path)

    def item(self, item: Union[Footprint, Pad, Track]) -> Any:
        footprints, tracks = self.board.footprints, self.board.tracks
        items = [*footprints, *tracks, *(p for f in footprints for p in f.pads)]
        (found,) = [i for i in items if i.id == item.id]  # type: ignore[union-attr]
        return found

    def point(self, point: Point) -> Any:
        return backend.Vector(*point)

    def new_track(self, start: Point, end: Point, layer: Layer, net: str = "") -> Any:
        track = backend.new_track(
            self.board,
            self.point(start),
            self.point(end),
            layer=LAYERS[layer],
            width=250_000,
        )
        backend.set_net(track, net)
        return track

    def footprint(self, item: Any) -> Footprint:
        return ModelFootprint(item)

    def track(self, item: Any) -> Track:
        return ModelTrack(item)

    def selection(self, items: Sequence[Union[Footprint, Track]]) -> Any:
        natives = [self.item(i) for i in items]
        footprints = [i for i in natives if i in self.board.footprints]
        return patch(
            "kbplacer.backend.get_selected_footprints", return_value=footprints
        )
