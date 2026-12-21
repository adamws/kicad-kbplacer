# SPDX-FileCopyrightText: 2026 adamws <adamws@users.noreply.github.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Which copper items touch, the pure-Python counterpart of KiCad's
``CONNECTIVITY_DATA`` for what kbplacer asks of it.

KiCad's IPC API can't see items the open commit has added, and kbplacer asks
about the tracks it has just added, so it keeps its own connectivity.

The rules follow KiCad 10 (``pcbnew/connectivity``):

- Two items are connected when they share a copper layer and their shapes on
  it touch (``CN_VISITOR``). Items that can't change net (pads, free vias)
  never connect to such items of another net.
- Building connectivity gives nets to the items that can change net
  (``PropagateNets``): in each group of connected items, the net most of its
  pads have, unless pads of two nets meet there.
- A track or arc dangles unless something touches each end, within half its
  width; an item touching both ends counts for the nearer one. A via dangles
  when all it touches is on one layer, or when it touches nothing and has a
  net (``TestTrackEndpointDangling`` without ignoring tracks in pads).

Zones and copper drawings outside footprints are not modelled: kbplacer
neither makes nor routes through them. Pads and vias are taken as flashed
on every layer they span.
"""

from __future__ import annotations

import math
from collections import defaultdict, deque
from dataclasses import dataclass, field
from typing import Any, DefaultDict, Dict, Iterable, List, Optional, Tuple

from .geometry import BBox, Point, Shape, collide, hit_test

PAD = "pad"
TRACK = "track"
ARC = "arc"
VIA = "via"
TRACK_KINDS = (TRACK, ARC, VIA)

# grid cell for the spatial index, in nm: around a key's pads and tracks
_CELL = 5_000_000


@dataclass
class Item:
    """A copper item as connectivity sees it.

    ``key`` identifies the item and orders results, as KiCad orders them by
    address. ``layer`` is the one KiCad's via test compares: a track's own,
    the first copper layer of an SMD pad, the top one of a through-hole pad
    or via. ``fixed_net``: the item keeps its net (pads, free vias).
    ``free_pad``: a pad whose net doesn't count when picking a group's net.
    """

    key: Any
    kind: str
    net: int
    shapes: Dict[int, Shape]  # by copper layer
    layer: int
    start: Point = (0, 0)  # a pad's or via's position
    end: Point = (0, 0)
    width: int = 0
    fixed_net: bool = False
    free_pad: bool = False
    obj: Any = None  # the backend's object, for callers
    bbox: BBox = field(init=False)

    def __post_init__(self) -> None:
        boxes = [s.bbox for s in self.shapes.values()]
        self.bbox = (
            min(b[0] for b in boxes),
            min(b[1] for b in boxes),
            max(b[2] for b in boxes),
            max(b[3] for b in boxes),
        )


def _cells(bbox: BBox) -> Iterable[Tuple[int, int]]:
    x0, y0 = math.floor(bbox[0] / _CELL), math.floor(bbox[1] / _CELL)
    x1, y1 = math.floor(bbox[2] / _CELL), math.floor(bbox[3] / _CELL)
    for x in range(x0, x1 + 1):
        for y in range(y0, y1 + 1):
            yield x, y


def _touch(a: Item, b: Item) -> bool:
    if a.fixed_net and b.fixed_net and a.net != b.net:
        return False
    if a.bbox[0] > b.bbox[2] or b.bbox[0] > a.bbox[2]:
        return False
    if a.bbox[1] > b.bbox[3] or b.bbox[1] > a.bbox[3]:
        return False
    return any(
        collide(shape, b.shapes[layer], 0)
        for layer, shape in a.shapes.items()
        if layer in b.shapes
    )


def _min_dist(item: Item, point: Point) -> float:
    if item.kind in (TRACK, ARC):
        return min(math.dist(item.start, point), math.dist(item.end, point))
    return math.dist(item.start, point)


class Connectivity:
    """Connections between ``items``, worked out on demand."""

    def __init__(self, items: Iterable[Item]) -> None:
        self.items: Dict[Any, Item] = {}
        self._grid: DefaultDict[Tuple[int, int], List[Item]] = defaultdict(list)
        for item in items:
            self.items[item.key] = item
            for cell in _cells(item.bbox):
                self._grid[cell].append(item)
        self._connected: Dict[Any, List[Item]] = {}

    def connected(self, item: Item) -> List[Item]:
        """Items touching ``item``, ordered by key."""
        found = self._connected.get(item.key)
        if found is None:
            candidates = {
                c.key: c for cell in _cells(item.bbox) for c in self._grid[cell]
            }
            candidates.pop(item.key, None)
            found = sorted(
                (c for c in candidates.values() if _touch(item, c)),
                key=lambda c: c.key,
            )
            self._connected[item.key] = found
        return found

    def groups(self) -> Iterable[List[Item]]:
        """Connected items, each group in the order it is walked."""
        visited = set()
        for root in sorted(self.items.values(), key=lambda i: i.key):
            if root.key in visited:
                continue
            visited.add(root.key)
            group, queue = [], deque([root])
            while queue:
                current = queue.popleft()
                group.append(current)
                for other in self.connected(current):
                    if other.key not in visited:
                        visited.add(other.key)
                        queue.append(other)
            yield group

    def propagate_nets(self) -> Dict[Any, int]:
        """Give each group's net to its items that can change net, as KiCad
        does when it builds connectivity (``CN_CLUSTER::Add``,
        ``propagateConnections``). Returns the changed nets by key.

        Without pads, a group's net is the first one met. KiCad walks from
        an item it picks by address, so a group of tracks on several nets
        and no pad may come out differently; kbplacer doesn't make those.
        """
        changed = {}
        for group in self.groups():
            origin, origin_is_pad, conflicting = 0, False, False
            ranks: Dict[int, int] = {}
            for item in group:
                if item.net <= 0:
                    continue
                if origin <= 0:
                    origin = item.net
                    ranks[origin] = 0
                if item.kind == PAD and not item.free_pad:
                    ranks[item.net] = ranks.get(item.net, 0) + 1
                    if not origin_is_pad or ranks[item.net] > ranks[origin]:
                        origin, origin_is_pad = item.net, True
                    if item.net != origin:
                        conflicting = True
            if conflicting or origin <= 0:
                continue
            for item in group:
                if not item.fixed_net and item.net != origin:
                    item.net = origin
                    changed[item.key] = origin
        return changed

    def connected_tracks(self, item: Item) -> List[Item]:
        return [c for c in self.connected(item) if c.kind in TRACK_KINDS]

    def connected_pads(self, item: Item) -> List[Item]:
        return [c for c in self.connected(item) if c.kind == PAD]

    def is_dangling(self, track: Item) -> bool:
        connected = self.connected(track)
        if track.kind == VIA:
            if not connected:
                # no connections and no net is not an error
                return track.net > 0
            return len({c.layer for c in connected}) == 1

        accuracy = math.floor(track.width / 2 + 0.5)
        start_count = end_count = 0
        for other in connected:
            shape: Optional[Shape] = other.shapes.get(track.layer)
            if shape is None:
                continue
            hit_start = hit_test(shape, track.start, accuracy)
            hit_end = hit_test(shape, track.end, accuracy)
            if hit_start and hit_end:
                if _min_dist(other, track.start) < _min_dist(other, track.end):
                    start_count += 1
                else:
                    end_count += 1
            elif hit_start:
                start_count += 1
            elif hit_end:
                end_count += 1
            if start_count and end_count:
                return False
        return True


__all__ = [
    "ARC",
    "PAD",
    "TRACK",
    "TRACK_KINDS",
    "VIA",
    "Connectivity",
    "Item",
]
