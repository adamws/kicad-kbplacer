# SPDX-FileCopyrightText: 2026 adamws <adamws@users.noreply.github.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

from __future__ import annotations

import random
from pathlib import Path
from typing import List

import pytest

from kbplacer.connectivity import PAD, TRACK, VIA, Connectivity, Item
from kbplacer.geometry import Capsule, circle
from kbplacer.swig_geometry import connectivity_items

from .conftest import pcbnew
from .test_geometry import (
    MM,
    _random_footprints,
    _random_track,
    _vector,
    requires_both_geometries,
)

F_CU, B_CU = 0, 2


def track(key, start, end, layer=F_CU, net=0, width=250_000) -> Item:
    return Item(
        key=key,
        kind=TRACK,
        net=net,
        shapes={layer: Capsule(start, end, width / 2)},
        layer=layer,
        start=start,
        end=end,
        width=width,
    )


def pad(key, center, net=0, layers=(F_CU,), radius=500_000) -> Item:
    return Item(
        key=key,
        kind=PAD,
        net=net,
        shapes={layer: circle(center, radius) for layer in layers},
        layer=layers[0],
        start=center,
        fixed_net=True,
    )


def via(key, center, net=0) -> Item:
    return Item(
        key=key,
        kind=VIA,
        net=net,
        shapes={layer: circle(center, 300_000) for layer in (F_CU, B_CU)},
        layer=F_CU,
        start=center,
    )


def keys(items: List[Item]) -> List[int]:
    return [i.key for i in items]


class TestConnectivity:
    def test_tracks_sharing_an_end_connect(self) -> None:
        a = track(1, (0, 0), (MM, 0))
        b = track(2, (MM, 0), (MM, MM))
        c = track(3, (5 * MM, 0), (6 * MM, 0))
        conn = Connectivity([a, b, c])
        assert keys(conn.connected(a)) == [2]
        assert keys(conn.connected(c)) == []

    def test_items_on_other_layers_do_not_connect(self) -> None:
        a = track(1, (0, 0), (MM, 0), layer=F_CU)
        b = track(2, (MM, 0), (MM, MM), layer=B_CU)
        assert Connectivity([a, b]).connected(a) == []

    def test_pads_of_other_nets_do_not_connect(self) -> None:
        a, b = pad(1, (0, 0), net=1), pad(2, (MM // 2, 0), net=2)
        c = pad(3, (-MM // 2, 0), net=1)
        conn = Connectivity([a, b, c])
        assert keys(conn.connected(a)) == [3]

    def test_track_connects_whatever_its_net(self) -> None:
        a = pad(1, (0, 0), net=1)
        b = track(2, (0, 0), (MM, 0), net=2)
        assert keys(Connectivity([a, b]).connected_tracks(a)) == [2]

    def test_results_are_ordered_by_key(self) -> None:
        a = pad(5, (0, 0))
        tracks = [track(k, (0, 0), (MM, k * MM)) for k in (9, 2, 7)]
        conn = Connectivity([a, *tracks])
        assert keys(conn.connected_tracks(a)) == [2, 7, 9]
        assert keys(conn.connected_pads(tracks[0])) == [5]

    def test_track_connected_at_both_ends_does_not_dangle(self) -> None:
        a, b = pad(1, (0, 0)), pad(2, (5 * MM, 0))
        t = track(3, (0, 0), (5 * MM, 0))
        assert not Connectivity([a, b, t]).is_dangling(t)

    def test_track_with_a_free_end_dangles(self) -> None:
        a = pad(1, (0, 0))
        t = track(2, (0, 0), (5 * MM, 0))
        assert Connectivity([a, t]).is_dangling(t)

    def test_end_within_half_width_counts(self) -> None:
        a = track(1, (0, 0), (MM, 0))
        b = track(2, (MM + 100_000, 0), (2 * MM, 0))  # 0.25 mm wide: touching
        conn = Connectivity([a, b, pad(3, (2 * MM, 0)), pad(4, (0, 0))])
        assert not conn.is_dangling(b)

    def test_track_inside_one_pad_dangles(self) -> None:
        # one item under both ends counts once, for the nearer end
        a = pad(1, (0, 0), radius=2 * MM)
        t = track(2, (-MM, 0), (MM // 2, 0))
        assert Connectivity([a, t]).is_dangling(t)

    def test_via_without_connections_dangles_only_with_net(self) -> None:
        assert not Connectivity([via(1, (0, 0))]).is_dangling(via(1, (0, 0)))
        v = via(1, (0, 0), net=3)
        assert Connectivity([v]).is_dangling(v)

    def test_nets_spread_from_pads_to_tracks(self) -> None:
        p = pad(1, (0, 0), net=4)
        t1 = track(2, (0, 0), (MM, 0))
        t2 = track(3, (MM, 0), (MM, MM), net=7)
        apart = track(4, (5 * MM, 0), (6 * MM, 0))
        conn = Connectivity([p, t1, t2, apart])
        assert conn.propagate_nets() == {2: 4, 3: 4}
        assert (p.net, t1.net, t2.net, apart.net) == (4, 4, 4, 0)

    def test_most_common_pad_net_wins_unless_pads_conflict(self) -> None:
        # pads of two nets on one track: left as they are
        a, b = pad(1, (0, 0), net=1), pad(2, (5 * MM, 0), net=2)
        t = track(3, (0, 0), (5 * MM, 0))
        assert Connectivity([a, b, t]).propagate_nets() == {}
        assert t.net == 0

    def test_without_pads_tracks_take_the_first_net(self) -> None:
        t1 = track(1, (0, 0), (MM, 0), net=5)
        t2 = track(2, (MM, 0), (2 * MM, 0))
        assert Connectivity([t1, t2]).propagate_nets() == {2: 5}

    def test_free_via_keeps_its_net(self) -> None:
        p = pad(1, (0, 0), net=4, layers=(F_CU, B_CU))
        v = via(2, (0, 0), net=9)
        v.fixed_net = True
        assert Connectivity([p, v]).propagate_nets() == {}

    def test_via_dangles_when_connected_on_one_layer(self) -> None:
        v = via(1, (0, 0))
        front = track(2, (0, 0), (MM, 0), layer=F_CU)
        front2 = track(3, (0, 0), (0, MM), layer=F_CU)
        back = track(4, (0, 0), (-MM, 0), layer=B_CU)
        assert Connectivity([v, front, front2]).is_dangling(v)
        assert not Connectivity([v, front, back]).is_dangling(v)


def _polygon(item: pcbnew.BOARD_ITEM, layer: int) -> pcbnew.SHAPE_POLY_SET:
    poly = pcbnew.SHAPE_POLY_SET()
    item.TransformShapeToPolygon(poly, layer, 0, 1000, pcbnew.ERROR_INSIDE)
    return poly


def _polygons_touch(a: Item, b: Item) -> bool:
    """Referee: KiCad's own polygons of the two items. `SHAPE_ARC` collisions,
    which connectivity uses, are wrong for some arcs (see test_geometry)."""
    return any(
        _polygon(a.obj, layer).Collide(_polygon(b.obj, layer))
        for layer in set(a.shapes) & set(b.shapes)
    )


def _net_is_certain(group: List[Item]) -> bool:
    """KiCad picks the net of a group without pads by walking from an item it
    chooses by address, so with several nets there the result is arbitrary."""
    if any(i.kind == PAD and not i.free_pad and i.net > 0 for i in group):
        return True
    return len({i.net for i in group if i.net > 0}) <= 1


def _differences(board: pcbnew.BOARD) -> List[str]:
    """Where Python connectivity disagrees with ``CONNECTIVITY_DATA`` and
    KiCad's polygons of the same items don't side with Python."""
    # read before KiCad builds its connectivity, which changes nets
    conn = Connectivity(connectivity_items(board))
    groups = [g for g in conn.groups() if _net_is_certain(g)]
    conn.propagate_nets()
    board.BuildConnectivity()
    kicad = board.GetConnectivity()
    found = []
    refereed = set()
    for item in conn.items.values():
        obj = item.obj
        kicad_keys = {int(t.this) for t in kicad.GetConnectedTracks(obj)}
        kicad_keys |= {int(p.this) for p in kicad.GetConnectedPads(obj)}
        python_keys = set(keys(conn.connected(item)))
        for key in kicad_keys ^ python_keys:
            other = conn.items[key]
            if _polygons_touch(item, other) == (key in python_keys):
                refereed.update((item.key, key))
            else:
                found.append(f"{item.kind} at {item.start} and {other.kind}")
    for group in groups:
        # a refereed connection changes the whole group KiCad sees
        if any(i.key in refereed for i in group):
            continue
        for item in group:
            if item.net != item.obj.GetNetCode():
                kicad_net = item.obj.GetNetCode()
                found.append(f"{item.kind} at {item.start}: kicad net {kicad_net}")
    for item in conn.items.values():
        if item.kind != PAD and item.key not in refereed:
            dangling = kicad.TestTrackEndpointDangling(item.obj, False)
            if conn.is_dangling(item) != dangling:
                found.append(f"{item.kind} at {item.start}: kicad dangling={dangling}")
    return found


EXAMPLES = sorted(
    (Path(__file__).parents[1] / "examples").glob("*/*.kicad_pcb"),
    key=lambda p: (p.parent.name, p.name),
)


@requires_both_geometries
@pytest.mark.parametrize(
    "path", EXAMPLES, ids=[f"{p.parent.name}/{p.stem}" for p in EXAMPLES]
)
def test_connectivity_matches_kicad_on_examples(path) -> None:
    board = pcbnew.LoadBoard(str(path))
    assert _differences(board) == []


@requires_both_geometries
@pytest.mark.parametrize("seed", range(8))
def test_connectivity_matches_kicad_on_random_boards(request, seed) -> None:
    rng = random.Random(seed)
    board = pcbnew.CreateEmptyBoard()
    for i in range(1, 4):
        net = pcbnew.NETINFO_ITEM(board, f"n{i}", i)
        board.Add(net)
    footprints = _random_footprints(request, board, rng, 3)
    anchors = []
    for f in footprints:
        for p in f.Pads():
            p.SetNetCode(rng.randint(0, 3))
            anchors.append((p.GetPosition().x, p.GetPosition().y))
    box = (-100 * MM, -100 * MM, 100 * MM, 100 * MM)
    for _ in range(150):
        t = _random_track(board, rng, box)
        # start most tracks where a pad or another track is, to connect them
        if anchors and rng.random() < 0.8:
            x, y = rng.choice(anchors)
            end = t.GetEnd()
            dx, dy = rng.randint(-3 * MM, 3 * MM), rng.randint(-3 * MM, 3 * MM)
            if t.Type() == pcbnew.PCB_VIA_T:
                t.SetPosition(_vector(x, y))
            elif t.Type() == pcbnew.PCB_TRACE_T:
                t.SetStart(_vector(x, y))
                t.SetEnd(_vector(x + dx, y + dy) if rng.random() < 0.9 else end)
        t.SetNetCode(rng.randint(0, 3))
        board.Add(t)
        anchors.append((t.GetEnd().x, t.GetEnd().y))
    assert _differences(board) == []
