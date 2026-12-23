# SPDX-FileCopyrightText: 2025 adamws <adamws@users.noreply.github.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

from __future__ import annotations

import builtins
import itertools
import logging
import math
from collections import defaultdict
from typing import Any, Dict, List, Optional, Tuple, Union

from . import backend
from .backend import (
    B_CU,
    Vector,
    duplicate_footprint,  # noqa: F401, used by key_placer
    duplicate_track,  # noqa: F401, used by key_placer
    get_clearance,
    get_orientation,
    rotate,
)
from .element_position import Side
from .geometry_backend import (
    GEOMETRY,
    Geometry,
    KicadConnectivity,
    PythonConnectivity,
    Shape,
)

logger = logging.getLogger(__name__)

# items of a board, objects of the API in use, see `backend`
Board = Any
Item = Any
Footprint = Any
Pad = Any
Track = Any


def position_in_rotated_coordinates(point: Vector, angle: float) -> Vector:
    """
    Map position in xy-Cartesian coordinate system to x'y'-Cartesian which
    has same origin but axes are rotated by angle

    :param point: A point to be mapped
    :param angle: Rotation angle (in degrees) of x'y'-Cartesian coordinates
    :type point: Vector
    :type angle: float
    :return: Result position in x'y'-Cartesian coordinates
    :rtype: Vector
    """
    x, y = point.x, point.y
    angle = math.radians(angle)
    xr = (x * math.cos(angle)) + (y * math.sin(angle))
    yr = (-x * math.sin(angle)) + (y * math.cos(angle))
    return Vector(int(xr), int(yr))


def position_in_cartesian_coordinates(point: Vector, angle: float) -> Vector:
    """Performs inverse operation to position_in_rotated_coordinates i.e.
    map position in rotated (by angle) x'y'-Cartesian to xy-Cartesian

    :param point: A point to be mapped
    :param angle: Rotation angle (in degrees) of x'y'-Cartesian coordinates
    :type point: Vector
    :type angle: float
    :return: Result position in xy-Cartesian coordinates
    :rtype: Vector
    """
    xr, yr = point.x, point.y
    angle = math.radians(angle)
    x = (xr * math.cos(angle)) - (yr * math.sin(angle))
    y = (xr * math.sin(angle)) + (yr * math.cos(angle))
    return Vector(int(x), int(y))


def __get_filename(board: Board) -> str:
    filename = backend.get_board_path(board)
    return filename if filename != "" else "<unsaved>"


def get_footprint(board: Board, reference: str) -> Footprint:
    logger.debug(f"Searching for {reference} footprint in {__get_filename(board)}")
    footprint = backend.find_footprint(board, reference)
    if footprint is None:
        msg = f"Cannot find footprint {reference}"
        raise RuntimeError(msg)
    return footprint


def get_optional_footprint(board: Board, reference: str) -> Optional[Footprint]:
    logger.debug(
        f"Searching for optional {reference} footprint in {__get_filename(board)}"
    )
    footprint = backend.find_footprint(board, reference)
    if footprint is None:
        logger.debug("Footprint not found")
    return footprint


def set_position(footprint: Footprint, position: Vector) -> None:
    reference = backend.get_reference(footprint)
    logger.debug(f"Setting {reference} footprint position: {position}")
    backend.set_position(footprint, position)


def set_position_by_points(footprint: Footprint, x: int, y: int) -> None:
    set_position(footprint, Vector(x, y))


def get_position(footprint: Footprint) -> Vector:
    position = backend.get_position(footprint)
    reference = backend.get_reference(footprint)
    logger.debug(f"Getting {reference} footprint position: {position}")
    return position


def set_side(footprint: Footprint, side: Side) -> None:
    if side != get_side(footprint):
        backend.flip(footprint)


def get_side(footprint: Footprint) -> Side:
    if backend.is_flipped(footprint):
        return Side.BACK
    else:
        return Side.FRONT


def set_rotation(footprint: Footprint, angle: float) -> None:
    current = get_orientation(footprint)
    diff = current - angle
    if diff != 0:
        rotate(footprint, backend.get_position(footprint), diff)


def reset_rotation(footprint: Footprint) -> None:
    set_rotation(footprint, 0)


def get_distance(i1: Item, i2: Item) -> int:
    """Calculate distance between two board items"""
    center1 = backend.get_position(i1)
    center2 = backend.get_position(i2)
    return int(((center1.x - center2.x) ** 2 + (center1.y - center2.y) ** 2) ** 0.5)


def get_common_layers(p1: Pad, p2: Pad) -> list[int]:
    """Returns list of common layer ids for both of the given pads,
    may be empty if no common layers found
    """
    return sorted(
        set(backend.get_copper_layers(p1)).intersection(backend.get_copper_layers(p2))
    )


def get_common_nets(f1: Footprint, f2: Footprint) -> list[int]:
    """Returns list of netcodes which are used by both of the
    given footprints, may be empty if no common nets found
    """
    return list(
        set(backend.get_net_code(p) for p in backend.get_pads(f1)).intersection(
            backend.get_net_code(p) for p in backend.get_pads(f2)
        )
    )


def get_closest(pads1: list[Pad], pads2: list[Pad]) -> Tuple[int, Tuple[Pad, Pad]]:
    all_pairs = itertools.product(pads1, pads2)
    min_distance, closest_pair = min(
        ((get_distance(obj1, obj2), (obj1, obj2)) for obj1, obj2 in all_pairs),
        key=lambda x: x[0],
    )
    return min_distance, closest_pair


def get_closest_pads_on_same_net(
    f1: Footprint, f2: Footprint
) -> Tuple[Pad, Pad] | None:
    """Return pair of closest, same net pads of two given footprints
    or None if footprints do not use common net
    """
    pads1 = {}
    for p in backend.get_pads(f1):
        if netname := backend.get_net_name(p):
            pads1.setdefault(netname, []).append(p)

    pads2 = {}
    for p in backend.get_pads(f2):
        netname = backend.get_net_name(p)
        if netname in pads1:
            pads2.setdefault(netname, []).append(p)

    result = None
    closest = float("inf")
    for key, value in pads2.items():
        distance, result_temp = get_closest(value, pads1[key])
        if distance < closest:
            closest = distance
            result = result_temp

    # We iterated with pads2 so we need to swap result to keep original
    # order in tuple, first pad should be from f1, second from f2
    # Some caller might require proper order
    if result:
        return result[1], result[0]
    return result


def get_pads_by_net(board: Board) -> Dict[str, List[Pad]]:
    matrix_pads: Dict[str, List[Pad]] = defaultdict(list)
    for pad in backend.get_sorted_pads(board):
        matrix_pads[backend.get_net_name(pad)].append(pad)
    return matrix_pads


def calculate_distance_matrix(elements: List[Item]) -> List[List[int]]:
    distances = []
    for e1 in elements:
        distances1 = []
        for e2 in elements:
            distance = get_distance(e1, e2)
            distances1.append(distance)
        distances.append(distances1)
    return distances


def prim_mst(distances: List[List[int]]) -> List[Tuple[int, int]]:
    """Find minimum spanning tree (MST) using Prim's algorithm"""
    # TODO: KiCad uses Kruskal's algorithm for ratsnests, check which one is better
    # for kbplacer usecase
    n = len(distances)
    in_mst = [False] * n  # Track nodes that are already in MST
    mst_edges = []  # List to store the edges of the MST
    key = [float("inf")] * n  # Used to pick minimum weight edge
    parent = [-1] * n  # Array to store constructed MST

    key[0] = 0  # Start from the first node
    for _ in range(n):
        # Pick the minimum key vertex from the set of vertices not yet in MST
        min_key = float("inf")
        u = -1
        for i in range(n):
            if not in_mst[i] and key[i] < min_key:
                min_key = key[i]
                u = i

        # Include the picked vertex in the MST
        in_mst[u] = True

        # Update key and parent for adjacent vertices of the picked vertex
        for v in range(n):
            if distances[u][v] > 0 and not in_mst[v] and distances[u][v] < key[v]:
                key[v] = distances[u][v]
                parent[v] = u

    # Construct the list of MST edges
    for i in range(1, n):
        if parent[i] != -1:
            mst_edges.append((parent[i], i))  # Add edge (parent, child)

    return mst_edges


# footprint, its hull, and its pads with their shapes
_FootprintShapes = Tuple[Footprint, Optional[Shape], List[Tuple[Pad, Shape]]]


class BoardModifier:
    def __init__(self, board: Board, geometry: Optional[Geometry] = None) -> None:
        self.board = board
        # KiCad's own geometry before 10, kbplacer's from 10 (see geometry_backend)
        self.geometry = geometry if geometry is not None else GEOMETRY
        self._shapes: Optional[List[_FootprintShapes]] = None

    def get_connectivity(self) -> Union[KicadConnectivity, PythonConnectivity]:
        """Connectivity of the board as it is now (KiCad's before 10, kbplacer's
        from 10, as the geometry)."""
        return self.geometry.connectivity(self.board)

    def _footprint_shapes(self) -> List[_FootprintShapes]:
        """Hull and pad shapes of every footprint, read at the first collision
        check and reused after: kbplacer routes only once all footprints are
        placed, and nothing moves while it routes."""
        if self._shapes is None:
            geometry = self.geometry
            self._shapes = [
                (
                    f,
                    geometry.footprint_hull(f),
                    [(p, geometry.pad(p)) for p in backend.get_pads(f)],
                )
                for f in backend.get_footprints(self.board)
            ]
        return self._shapes

    def _test_collision_track_without_net(self, track: Track) -> bool:
        geometry = self.geometry
        collide_list = []
        shape = geometry.track(track)
        track_layer = backend.get_layer(track)
        track_id = backend.get_id(track)
        track_start = backend.get_start(track)
        track_end = backend.get_end(track)
        # connectivity needs to be last,
        # otherwise it will update track net name before we want it to:
        connectivity = self.get_connectivity()
        for f, hull, pads in self._footprint_shapes():
            if hull is not None and geometry.collide(hull, shape):
                reference = backend.get_reference(f)
                for p, p_shape in pads:
                    pad_name = backend.get_pad_number(p)

                    # if track starts or ends in pad then assume that
                    # this collision is expected, with the exception of case
                    # where track already has netlist set and it is different
                    # than pad's netlist or pad has `NPTH` attribute
                    if geometry.pad_hit_test(
                        p, p_shape, track_start
                    ) or geometry.pad_hit_test(p, p_shape, track_end):
                        logger.debug(
                            "Track collision ignored, track starts or ends "
                            f"in pad {reference}:{pad_name}"
                        )
                    else:
                        hit_test_result = geometry.collide(
                            p_shape, shape, get_clearance(p, track)
                        )
                        on_same_layer = backend.is_on_layer(p, track_layer)
                        if hit_test_result and on_same_layer:
                            logger.debug(
                                f"Track collide with pad {reference}:{pad_name}"
                            )
                            collide_list.append(p)
        # track ids to clear at the end:
        tracks_to_clear = []
        for t in backend.get_tracks(self.board):
            # check collision if not itself and on same layer
            track_uuid = backend.get_id(t)
            if track_uuid != track_id and backend.is_on_layer(t, track_layer):
                start, end = backend.get_start(t), backend.get_end(t)
                if (
                    track_start == start
                    or track_start == end
                    or track_end == start
                    or track_end == end
                ):
                    logger.debug(
                        "Track collision ignored, track starts or ends "
                        f"at the end of {track_uuid} track"
                    )
                    # ignoring one track means that we can ignore
                    # all other connected to it:
                    tracks_to_clear += [
                        backend.get_id(x) for x in connectivity.connected_tracks(t)
                    ]
                    # check if connection to this track clears pad collision:
                    connected_pads_ids = [
                        backend.get_id(x) for x in connectivity.connected_pads(t)
                    ]
                    for collision in list(collide_list):
                        if backend.get_id(collision) in connected_pads_ids:
                            logger.debug(
                                "Pad collision removed due to connection with track "
                                "which leads to that pad"
                            )
                            collide_list.remove(collision)
                elif geometry.collide(
                    geometry.track(t), shape, get_clearance(t, track)
                ):
                    logger.debug(f"Track collide with another track: {track_uuid}")
                    collide_list.append(t)
        for collision in list(collide_list):
            collision_uuid = backend.get_id(collision)
            if collision_uuid in tracks_to_clear:
                logger.debug(
                    f"Track collision with {collision_uuid} removed due to "
                    "connection with track which leads to it"
                )
                collide_list.remove(collision)
        return len(collide_list) != 0

    def _test_collision_track_with_net(self, track: Track) -> bool:
        geometry = self.geometry
        track_netcode = backend.get_net_code(track)
        shape = geometry.track(track)
        track_layer = backend.get_layer(track)
        # only pads, tracks, arcs and vias block a track, so these are walked
        # instead of AllConnectedItems(), which adds zones and, on KiCad 10,
        # graphic shapes; the layer is checked before the geometry, it is
        # cheaper and both must match
        for _, _, pads in self._footprint_shapes():
            for pad, p_shape in pads:
                if track_netcode == backend.get_net_code(pad):
                    continue
                if not backend.is_on_layer(pad, track_layer):
                    continue
                if geometry.collide(p_shape, shape, get_clearance(pad, track)):
                    return True
        for t in backend.get_tracks(self.board):
            if (
                track_netcode == backend.get_net_code(t)
                or backend.get_layer(t) != track_layer
            ):
                continue
            if geometry.collide(geometry.track(t), shape, get_clearance(t, track)):
                return True
        return False

    def test_track_collision(self, track: Track) -> bool:
        if backend.get_net_code(track) == 0:
            return self._test_collision_track_without_net(track)
        return self._test_collision_track_with_net(track)

    def add_track_to_board(self, track: Track) -> Optional[Vector]:
        """Add track to the board if track passes collision check.
        If track has no set netlist, it would get netlist of a pad
        or other track, on which it started or ended.
        Collision with element of the same netlist will be ignored
        unless it is default '0' netlist.
        This exception about '0' netlist is important because it helps
        to detect collisions with holes.

        :param track: A track to be added to board
        :return: End position of added track or None if failed to add.
        """
        layer_name = backend.get_layer_name(self.board, backend.get_layer(track))
        start = backend.get_start(track)
        stop = backend.get_end(track)
        logger.info(
            f"Adding track segment ({layer_name}): [{start}, {stop}]",
        )
        if not self.test_track_collision(track):
            backend.add_item(self.board, track)
            return Vector(stop.x, stop.y)
        else:
            logger.info("Could not add track segment due to detected collision")
            return None

    def add_track_segment_by_points(
        self,
        start: Vector,
        end: Vector,
        *,
        layer: int = B_CU,
        netcode: int = 0,
        width: int = 200000,
    ) -> Optional[Vector]:
        track = backend.new_track(
            self.board, start, end, layer=layer, net_code=netcode, width=width
        )
        return self.add_track_to_board(track)

    def route(self, pad1: Pad, pad2: Pad) -> bool:
        r"""Simple track router
        If pads are collinear, it will use single track segment.
        If pads are not collinear it will try use two segments track,
        in first try, it will fanout straight segment from `pad1` to
        `pad2` direction and then it will end it with second segment
        at 45degree angle:

        |pad| ____
        | 1 |     \
                   \
                  |pad|
                  | 2 |

        If this does not succeed (it is not possible using 45degree angles
        and two segments only or there is collision detected),
        then it will try to switch track posture:

        |pad|
        | 1 |
          \
           \______|pad|
                  | 2 |

        If this is not possible as well, it will leave pads unconnected
        and will not try another route.

        If both parent footprint are rotated the same, it might
        route track at that angle.
        Footprint is considered rotated, if its orientation is different than
        0, 90, 180 and 270. When comparing rotations use angle to closest
        quarter, i.e. footprints with orientation 10 and 190 (190-180=10) are
        considered to be rotated the same.

        Returns True if routing done, False otherwise
        """

        def _pad_str(pad: Pad) -> str:
            return f"{backend.get_parent_id(pad)}:{backend.get_pad_number(pad)}"

        layers = get_common_layers(pad1, pad2)
        if not layers:
            logger.warning(
                "Could not route pads, no common layers found. "
                f"Pads: '{_pad_str(pad1)}', '{_pad_str(pad2)}'"
            )
            return False

        layer = layers[0]
        logger.debug(f"Routing at {backend.get_layer_name(self.board, layer)} layer")

        netcode = backend.get_net_code(pad1)
        if netcode != backend.get_net_code(pad2):
            logger.warning("Could not route pads of different nets")
            return False

        track_width = backend.get_track_width(self.board, pad1)
        track_args = {"layer": layer, "netcode": netcode, "width": track_width}

        def _new_track(start: Vector, end: Vector) -> Track:
            return backend.new_track(
                self.board, start, end, layer=layer, net_code=netcode, width=track_width
            )

        def _calculate_corners(pos1: Vector, pos2: Vector) -> Tuple[Vector, Vector]:
            x_diff = pos2.x - pos1.x
            y_diff = pos2.y - pos1.y
            x_diff_abs = builtins.abs(x_diff)
            y_diff_abs = builtins.abs(y_diff)
            if x_diff_abs < y_diff_abs:
                up_or_down = -1 if y_diff > 0 else 1
                return (
                    Vector(pos1.x, pos2.y + (up_or_down * x_diff_abs)),
                    Vector(pos2.x, pos1.y - (up_or_down * x_diff_abs)),
                )
            else:
                left_or_right = -1 if x_diff > 0 else 1
                return (
                    Vector(pos2.x + (left_or_right * y_diff_abs), pos1.y),
                    Vector(pos1.x - (left_or_right * y_diff_abs), pos2.y),
                )

        def _route(pos1: Vector, pos2: Vector, corner: Vector) -> bool:
            track1 = _new_track(pos1, corner)
            track2 = _new_track(corner, pos2)
            if self.test_track_collision(track1) or self.test_track_collision(track2):
                return False
            self.add_track_to_board(track1)
            self.add_track_to_board(track2)
            return True

        def _angles_equal(angle1: float, angle2: float) -> bool:
            return abs(angle1 - angle2) <= 0.1

        pos1 = backend.get_position(pad1)
        pos2 = backend.get_position(pad2)

        parent1 = backend.get_pad_footprint(pad1)
        parent2 = backend.get_pad_footprint(pad2)

        orientation1 = get_orientation(parent1)
        orientation2 = get_orientation(parent2)

        if _angles_equal(orientation1 % 90, 0) and _angles_equal(orientation2 % 90, 0):
            # this could be merged with next elif but being close to zero is special
            # i.e. we clamp to 0 when near:
            angle = 0
        elif _angles_equal(orientation1 % 90, orientation2 % 90):
            # if rotations are considered the same use the angle
            angle = (-1 * orientation1 + 360) % 360
        else:
            logger.warning(
                "Could not route pads when parent footprints not rotated the same, "
                f"footprint1: {backend.get_reference(parent1)} at {orientation1} degree(s) and "
                f"footprint2: {backend.get_reference(parent2)} at {orientation2} degree(s)"
            )
            return False

        logger.info(
            f"Routing pad '{_pad_str(pad1)}' at {pos1} "
            f"with pad '{_pad_str(pad2)}' at {pos2} "
            f"using coordinate system rotated by {angle} degree(s)"
        )

        end = None
        # if in line, use one track segment
        if pos1.x == pos2.x or pos1.y == pos2.y:
            end = self.add_track_segment_by_points(pos1, pos2, **track_args)
        else:
            # pads are not in single line, attempt routing with two segment track
            if angle != 0:
                pos1_r = position_in_rotated_coordinates(pos1, angle)
                pos2_r = position_in_rotated_coordinates(pos2, angle)
                corners = _calculate_corners(pos1_r, pos2_r)
                corners = (
                    position_in_cartesian_coordinates(corners[0], angle),
                    position_in_cartesian_coordinates(corners[1], angle),
                )
            else:
                corners = _calculate_corners(pos1, pos2)

            for corner in corners:
                if end := _route(pos1, pos2, corner):
                    break

        return end is not None
