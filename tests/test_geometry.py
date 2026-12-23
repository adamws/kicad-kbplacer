# SPDX-FileCopyrightText: 2026 adamws <adamws@users.noreply.github.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Tests of :mod:`kbplacer.geometry`.

Unit tests check the geometry on its own. Shadow tests (A/B level 1 of the IPC
migration plan) run the same operation through both implementations in
``kbplacer.geometry_backend``, KiCad's own (SWIG) and kbplacer's (Python), and
compare. The Python one is used from KiCad 10 only, so they run from 10 on.
"""

from __future__ import annotations

import math
import random
from collections import defaultdict
from pathlib import Path
from typing import Callable, List, Optional, Sequence, Tuple

import pytest

from kbplacer import geometry as g
from kbplacer.board_modifier import BoardModifier
from kbplacer.edge_generator import build_board_outline_around_footprints
from kbplacer.element_position import Side
from kbplacer.geometry_backend import (
    GEOMETRY,
    PYTHON_GEOMETRY_SINCE,
    KicadGeometry,
    PythonGeometry,
    geometry_for,
)
from kbplacer.swig_geometry import footprint_hull_points

from .board_api import Point, create_board
from .board_snapshot import snapshot_board
from .conftest import KICAD_VERSION, get_footprints_dir, pcbnew, requires_pcbnew

MM = 1_000_000


class TestCollide:
    def test_capsules_at_exact_clearance_do_not_collide(self) -> None:
        # same rule as SHAPE::Collide: closer than clearance collides
        a = g.Capsule((0, 0), (MM, 0), 100_000)
        b = g.Capsule((0, 500_000), (MM, 500_000), 100_000)  # 300 um apart
        assert g.collide(a, b, 300_001)
        assert not g.collide(a, b, 300_000)
        assert not g.collide(a, b, 299_999)

    def test_touching_collides_without_clearance(self) -> None:
        a = g.circle((0, 0), 100)
        b = g.circle((200, 0), 100)
        assert g.collide(a, b, 0)
        assert not g.collide(a, g.circle((201, 0), 100), 0)

    def test_crossing_segments(self) -> None:
        a = g.Capsule((-MM, 0), (MM, 0))
        b = g.Capsule((0, -MM), (0, MM))
        assert g.distance(a, b) == 0
        assert g.collide(a, b)

    def test_segment_inside_polygon(self) -> None:
        square = g.rectangle((0, 0), (10 * MM, 10 * MM))
        inner = g.Capsule((-MM, 0), (MM, 0), 1000)
        assert g.collide(square, inner)
        assert g.distance(square, inner) == 0

    def test_segment_inside_polygon_hole(self) -> None:
        outer = g.rectangle((0, 0), (20 * MM, 20 * MM))
        hole = g.rectangle((0, 0), (10 * MM, 10 * MM))
        ring = g.Polygon(outer.outline, holes=(hole.outline,))
        inside_hole = g.Capsule((-MM, 0), (MM, 0), 0)
        assert g.distance(ring, inside_hole) == pytest.approx(4 * MM)
        assert not g.collide(ring, inside_hole, MM)
        assert g.collide(ring, inside_hole, 5 * MM)

    def test_rounded_rectangle_corner(self) -> None:
        rr = g.rectangle((0, 0), (2 * MM, 2 * MM), corner_radius=500_000)
        # a point just outside the rounded corner but inside the sharp one
        p = (0.95 * MM, 0.95 * MM)
        assert not g.hit_test(rr, p)
        assert g.hit_test(g.rectangle((0, 0), (2 * MM, 2 * MM)), p)
        assert g.hit_test(rr, (0.9 * MM, 0))

    def test_rotated_rectangle(self) -> None:
        r = g.rectangle((0, 0), (4 * MM, 2 * MM), angle_deg=90)
        assert g.hit_test(r, (0, 1.9 * MM))
        assert not g.hit_test(r, (1.9 * MM, 0))

    def test_compound(self) -> None:
        c = g.Compound((g.circle((0, 0), MM), g.circle((10 * MM, 0), MM)))
        assert g.collide(c, g.circle((10 * MM, 2.5 * MM), MM), MM)
        assert not g.collide(c, g.circle((5 * MM, 0), MM), 2 * MM)

    def test_polygon_polygon(self) -> None:
        a = g.rectangle((0, 0), (2 * MM, 2 * MM))
        b = g.rectangle((3 * MM, 0), (2 * MM, 2 * MM), angle_deg=45)
        gap = 3 * MM - MM - math.sqrt(2) * MM
        assert g.distance(a, b) == pytest.approx(gap, abs=1)


class TestRotatePoint:
    @pytest.mark.parametrize(
        "angle,expected",
        [(0, (1, 0)), (90, (0, -1)), (180, (-1, 0)), (270, (0, 1)), (-90, (0, 1))],
    )
    def test_quadrants(self, angle, expected) -> None:
        # positive angle turns counter-clockwise on screen (y down), as in KiCad
        assert g.rotate_point((1, 0), angle) == pytest.approx(expected)


class TestOffset:
    SQUARE = [(0, 0), (10 * MM, 0), (10 * MM, 10 * MM), (0, 10 * MM)]

    def test_inflate_chamfers_every_corner(self) -> None:
        out = g.inflate_convex_chamfer(self.SQUARE, MM)
        assert len(out) == 8
        # square join: the cut is at `delta` from the corner along the bisector
        corner = (10 * MM, 10 * MM)
        cut = [p for p in out if p[0] > 10 * MM and p[1] > 10 * MM]
        assert len(cut) == 2
        mid = ((cut[0][0] + cut[1][0]) / 2, (cut[0][1] + cut[1][1]) / 2)
        assert math.dist(mid, corner) == pytest.approx(MM, abs=1)

    def test_deflate_square(self) -> None:
        out = g.deflate_convex(self.SQUARE, MM)
        assert sorted(out) == sorted(
            [(MM, MM), (9 * MM, MM), (9 * MM, 9 * MM), (MM, 9 * MM)]
        )

    def test_deflate_to_nothing(self) -> None:
        assert g.deflate_convex(self.SQUARE, 5 * MM) == []

    def test_keeps_winding(self) -> None:
        cw = list(reversed(self.SQUARE))
        assert g._signed_area(g.inflate_convex_chamfer(cw, MM)) < 0
        assert g._signed_area(g.deflate_convex(cw, MM)) < 0


class TestGeometrySelection:
    @pytest.mark.parametrize("version", [(6, 0, 11), (8, 0, 9), (9, 0, 9), (9, 99, 0)])
    def test_kicad_geometry_before_10(self, version) -> None:
        assert isinstance(geometry_for(version), KicadGeometry)

    @pytest.mark.parametrize(
        "version", [(10, 0, 0), (10, 0, 9), (10, 99, 0), (11, 0, 0)]
    )
    def test_python_geometry_from_10(self, version) -> None:
        assert isinstance(geometry_for(version), PythonGeometry)

    def test_board_modifier_uses_version_default(self) -> None:
        with create_board().kbplacer() as kb:
            modifier = BoardModifier(kb.board)
        assert modifier.geometry is GEOMETRY
        expected = (
            PythonGeometry if KICAD_VERSION >= PYTHON_GEOMETRY_SINCE else KicadGeometry
        )
        assert isinstance(modifier.geometry, expected)


KICAD = KicadGeometry()
PYTHON = PythonGeometry()
requires_kicad_geometry = requires_pcbnew("KiCad's geometry, KiCad 11 uses Python one")


@pytest.mark.parametrize("outline_delta", [1.5, 0, -1.5])
@pytest.mark.parametrize(
    "geometry",
    [
        pytest.param(KICAD, id="kicad", marks=requires_kicad_geometry),
        pytest.param(
            PYTHON,
            id="python",
            marks=pytest.mark.skipif(
                KICAD_VERSION < PYTHON_GEOMETRY_SINCE,
                reason="Python geometry is used from KiCad 10 only",
            ),
        ),
    ],
)
def test_board_outline_is_closed(request, tmpdir, geometry, outline_delta) -> None:
    rng = random.Random(1234)
    board = create_board()
    for i in range(12):
        library, name = rng.choice(_footprint_library(request))
        footprint = board.add_footprint(library, name, f"X{i}")
        footprint.position = Point(
            rng.randint(-100 * MM, 100 * MM), rng.randint(-100 * MM, 100 * MM)
        )
        footprint.orientation = rng.choice([0, 90, 180, 270, rng.uniform(0, 360)])
        if rng.random() < 0.3:
            footprint.side = Side.BACK

    with board.kbplacer() as kb:
        footprints = [kb.item(f) for f in board.footprints]
        build_board_outline_around_footprints(
            kb.board, outline_delta, footprints, geometry
        )

    path = f"{tmpdir}/test.kicad_pcb"
    board.save(path)
    neighbours = defaultdict(list)
    for _, _, start, end in snapshot_board(path)["outline"]:
        neighbours[tuple(start)].append(tuple(end))
        neighbours[tuple(end)].append(tuple(start))
    assert neighbours
    # each corner joins two segments, and all corners are reachable from any of them
    assert all(len(n) == 2 for n in neighbours.values())
    reached, queue = set(), [next(iter(neighbours))]
    while queue:
        corner = queue.pop()
        if corner not in reached:
            reached.add(corner)
            queue.extend(neighbours[corner])
    assert reached == set(neighbours)


# --- shadow tests: KiCad (SWIG) against Python geometry -------------------------

requires_both_geometries = pytest.mark.skipif(
    pcbnew is None or KICAD_VERSION < PYTHON_GEOMETRY_SINCE,
    reason="compares Python implementation with KiCad's own (SWIG pcbnew), "
    "only KiCad 10 has both",
)


def _footprint_library(request) -> List[Tuple[str, str]]:
    """Test footprints plus one with every pad shape kbplacer has to handle."""
    test_lib = Path(get_footprints_dir(request))
    shapes_lib = test_lib.parent / "shapes.pretty"
    return [
        (str(lib), p.stem)
        for lib in (test_lib, shapes_lib)
        for p in sorted(lib.glob("*.kicad_mod"))
    ]


def _random_footprints(
    request, board: pcbnew.BOARD, rng: random.Random, count: int
) -> List[pcbnew.FOOTPRINT]:
    library = _footprint_library(request)
    footprints = []
    for i in range(count):
        f = pcbnew.FootprintLoad(*rng.choice(library))
        f.SetReference(f"X{i}")
        board.Add(f)
        x, y = rng.randint(-100 * MM, 100 * MM), rng.randint(-100 * MM, 100 * MM)
        if KICAD_VERSION < (7, 0, 0):
            f.SetPosition(pcbnew.wxPoint(x, y))
        else:
            f.SetPosition(pcbnew.VECTOR2I(x, y))
        angle = rng.choice([0, 90, 180, 270, rng.uniform(0, 360)])
        if KICAD_VERSION < (7, 0, 0):
            f.SetOrientationDegrees(angle)
        else:
            f.SetOrientation(pcbnew.EDA_ANGLE(angle, pcbnew.DEGREES_T))
        if rng.random() < 0.3:
            f.Flip(f.GetPosition(), False)
        footprints.append(f)
    return footprints


# KiCad deflates through Clipper, which rounds the moved edges before
# intersecting them; on nearly parallel hull edges that moves corners by up to
# ~100 nm compared to the exact result (see `geometry.deflate_convex`)
DEFLATE_TOLERANCE_NM = 250


def _edge_segments(board: pcbnew.BOARD) -> List[Tuple[g.Point, g.Point]]:
    return [
        ((d.GetStart().x, d.GetStart().y), (d.GetEnd().x, d.GetEnd().y))
        for d in board.GetDrawings()
        if d.GetLayer() == pcbnew.Edge_Cuts
    ]


def _ring_segments(ring: Sequence[g.Point]) -> List[Tuple[g.Point, g.Point]]:
    return [(ring[i], ring[(i + 1) % len(ring)]) for i in range(len(ring))]


def _outline_distance(
    s1: Sequence[Tuple[g.Point, g.Point]], s2: Sequence[Tuple[g.Point, g.Point]]
) -> float:
    """Hausdorff distance between two outlines given as segments. Outlines are
    piecewise linear, so checking every vertex against the other outline is
    enough."""

    def _one_way(a, b) -> float:
        return max(
            min(g.point_segment_distance(p, q1, q2) for q1, q2 in b)
            for seg in a
            for p in seg
        )

    return max(_one_way(s1, s2), _one_way(s2, s1))


def _assert_same_ring(
    expected: Sequence[g.Point], actual: Sequence[g.Point], tolerance: int = 2
) -> None:
    """Same closed polygon within ``tolerance`` nm, whatever the start vertex."""
    assert len(actual) == len(expected), (expected, actual)
    n = len(expected)

    def _max_error(candidate: Sequence[g.Point]) -> float:
        return max(
            max(abs(a[0] - b[0]), abs(a[1] - b[1])) for a, b in zip(expected, candidate)
        )

    best = math.inf
    for ring in (list(actual), list(reversed(actual))):
        for i in range(n):
            best = min(best, _max_error(ring[i:] + ring[:i]))
    assert best <= tolerance, (best, expected, actual)


@requires_both_geometries
@pytest.mark.parametrize("seed", range(40))
def test_outline_offset_matches_kicad(request, seed) -> None:
    rng = random.Random(seed)
    board = pcbnew.CreateEmptyBoard()
    footprints = _random_footprints(request, board, rng, rng.randint(1, 8))
    hull = g.convex_hull(p for f in footprints for p in footprint_hull_points(f))

    for delta_mm in (0, 0.5, -0.5, rng.uniform(0.01, 10), -rng.uniform(0.01, 3)):
        delta = g.round_half_away(delta_mm * MM)
        expected = KICAD.offset_outline(hull, delta)
        actual = PYTHON.offset_outline(hull, delta)
        if not expected:
            assert actual == []
        elif delta_mm >= 0:
            _assert_same_ring(expected, actual)
        else:
            assert actual
            assert (
                _outline_distance(_ring_segments(expected), _ring_segments(actual))
                <= DEFLATE_TOLERANCE_NM
            )


@pytest.mark.parametrize("outline_delta", [1.5, 0, -1.5])
@pytest.mark.parametrize(
    "geometry",
    [
        pytest.param(KICAD, id="kicad", marks=requires_kicad_geometry),
        pytest.param(PYTHON, id="python", marks=requires_both_geometries),
    ],
)
def test_board_outline_matches_kicad(request, geometry, outline_delta) -> None:
    rng = random.Random(1234)
    board = pcbnew.CreateEmptyBoard()
    footprints = _random_footprints(request, board, rng, 12)
    hull = g.convex_hull(p for f in footprints for p in footprint_hull_points(f))
    delta = g.round_half_away(outline_delta * MM)
    expected = _ring_segments(KICAD.offset_outline(hull, delta))

    build_board_outline_around_footprints(board, outline_delta, footprints, geometry)
    actual = _edge_segments(board)

    tolerance = DEFLATE_TOLERANCE_NM if outline_delta < 0 else 2
    assert _outline_distance(expected, actual) <= tolerance
    if outline_delta >= 0:
        assert len(actual) == len(expected)


# KiCad polygonizes rounded shapes for some checks (`HitTest`, custom and
# chamfered pads) with up to ~5 um error inside the true outline; disagreements
# that close to the clearance are expected and recorded, not failed
COLLIDE_TOLERANCE_NM = 5_000


def _vector(x: float, y: float):
    if KICAD_VERSION < (7, 0, 0):
        return pcbnew.wxPoint(int(x), int(y))
    return pcbnew.VECTOR2I(int(x), int(y))


def _random_track(
    board: pcbnew.BOARD, rng: random.Random, box: Tuple[int, int, int, int]
) -> pcbnew.PCB_TRACK:
    left, top, right, bottom = box

    def _point():
        return (rng.randint(left - MM, right + MM), rng.randint(top - MM, bottom + MM))

    start = _point()
    if rng.random() < 0.7:
        end = (
            start[0] + rng.randint(-2 * MM, 2 * MM),
            start[1] + rng.randint(-2 * MM, 2 * MM),
        )
    else:
        end = _point()
    kind = rng.random()
    if kind < 0.15:
        via = pcbnew.PCB_VIA(board)
        via.SetPosition(_vector(*start))
        via.SetWidth(rng.choice([600_000, 800_000]))
        via.SetDrill(300_000)
        return via
    if kind < 0.3 and start != end:
        arc = pcbnew.PCB_ARC(board)
        bulge = rng.uniform(-0.5, 0.5)
        mid = (
            (start[0] + end[0]) / 2 - (end[1] - start[1]) * bulge,
            (start[1] + end[1]) / 2 + (end[0] - start[0]) * bulge,
        )
        arc.SetStart(_vector(*start))
        arc.SetMid(_vector(*mid))
        arc.SetEnd(_vector(*end))
        track = arc
    else:
        track = pcbnew.PCB_TRACK(board)
        track.SetStart(_vector(*start))
        track.SetEnd(_vector(*end))
    track.SetWidth(rng.choice([150_000, 250_000, 500_000]))
    track.SetLayer(rng.choice([pcbnew.F_Cu, pcbnew.B_Cu]))
    return track


def _footprint_box(footprint: pcbnew.FOOTPRINT) -> Tuple[int, int, int, int]:
    bbox = footprint.GetBoundingBox()
    return bbox.GetLeft(), bbox.GetTop(), bbox.GetRight(), bbox.GetBottom()


def _kicad_polygon(item: pcbnew.BOARD_ITEM) -> pcbnew.SHAPE_POLY_SET:
    """Copper of ``item`` as KiCad polygonizes it, 1 um max error inside."""
    poly = pcbnew.SHAPE_POLY_SET()
    layer = item.GetLayer()
    if hasattr(item, "TransformShapeToPolygon"):
        item.TransformShapeToPolygon(poly, layer, 0, 1000, pcbnew.ERROR_INSIDE)
    else:
        item.TransformShapeWithClearanceToPolygon(
            poly, layer, 0, 1000, pcbnew.ERROR_INSIDE
        )
    return poly


class _Disagreements:
    """Where SWIG and Python disagree, Python must be within the tolerance band
    of the decision or agree with a referee: KiCad's own polygons of the same
    items. ``SHAPE::Collide`` has bugs the polygons don't, e.g. arc against arc
    and filled-circle primitives of custom pads."""

    def __init__(self) -> None:
        self.within_band = 0
        self.swig_shape_bugs = 0
        self.outside_band: List[str] = []

    def check(
        self,
        swig: bool,
        python: bool,
        margin: float,
        what: str,
        referee: Optional[Callable[[], bool]] = None,
    ) -> None:
        """``margin``: how far from the decision boundary Python's distance is."""
        if swig == python:
            return
        if abs(margin) < COLLIDE_TOLERANCE_NM:
            self.within_band += 1
        elif referee is not None and referee() == python:
            self.swig_shape_bugs += 1
        else:
            self.outside_band.append(f"{what}: swig={swig} python={python}")


@requires_both_geometries
@pytest.mark.parametrize("seed", range(20))
def test_collision_matches_kicad(request, seed) -> None:
    rng = random.Random(seed)
    board = pcbnew.CreateEmptyBoard()
    footprints = _random_footprints(request, board, rng, 3)
    result = _Disagreements()
    for footprint in footprints:
        box = _footprint_box(footprint)
        hull = PYTHON.footprint_hull(footprint)
        swig_hull = KICAD.footprint_hull(footprint)
        pads = [(p, KICAD.pad(p), PYTHON.pad(p)) for p in footprint.Pads()]
        for _ in range(60):
            track = _random_track(board, rng, box)
            swig_track, py_track = KICAD.track(track), PYTHON.track(track)
            name = f"{footprint.GetFPIDAsString()} {track.GetClass()}"
            if hull is not None:
                result.check(
                    swig_hull.Collide(swig_track),
                    g.collide(hull, py_track),
                    g.distance(hull, py_track),
                    f"hull {name}",
                    lambda: swig_hull.Collide(_kicad_polygon(track)),
                )
            for pad, swig_pad, py_pad in pads:
                clearance = rng.choice([0, 100_000, 200_000])
                result.check(
                    swig_pad.Collide(swig_track, clearance),
                    g.collide(py_pad, py_track, clearance),
                    g.distance(py_pad, py_track) - clearance,
                    f"pad {pad.GetName()} {name} clearance {clearance}",
                    lambda: _kicad_polygon(pad).Collide(
                        _kicad_polygon(track), clearance
                    ),
                )
                start = track.GetStart()
                point = (start.x, start.y)
                result.check(
                    pad.HitTest(start),
                    g.hit_test(py_pad, point),
                    g.distance(py_pad, g.Capsule(point, point)),
                    f"hit test pad {pad.GetName()} {name}",
                )
    assert result.outside_band == []


@requires_both_geometries
@pytest.mark.parametrize("seed", range(5))
def test_track_collision_matches_kicad(seed) -> None:
    rng = random.Random(seed)
    board = pcbnew.CreateEmptyBoard()
    box = (-5 * MM, -5 * MM, 5 * MM, 5 * MM)
    tracks = [_random_track(board, rng, box) for _ in range(60)]
    shapes = [(KICAD.track(t), PYTHON.track(t)) for t in tracks]
    result = _Disagreements()
    for i, (swig1, py1) in enumerate(shapes):
        for j in range(i + 1, len(shapes)):
            swig2, py2 = shapes[j]
            clearance = rng.choice([0, 200_000])
            result.check(
                swig1.Collide(swig2, clearance),
                g.collide(py1, py2, clearance),
                g.distance(py1, py2) - clearance,
                f"{tracks[i].GetClass()} {tracks[j].GetClass()} clearance {clearance}",
                lambda i=i, j=j, c=clearance: _kicad_polygon(tracks[i]).Collide(
                    _kicad_polygon(tracks[j]), c
                ),
            )
    assert result.outside_band == []
