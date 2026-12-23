# SPDX-FileCopyrightText: 2026 adamws <adamws@users.noreply.github.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Conversion between switch preset JSON (`preset_format`) and board items.

Usage, converting a `kicad_pcb` template to JSON preset:

    python -m kbplacer.connection_preset to-json template.kicad_pcb > preset.json
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional

from . import backend
from .backend import Vector, duplicate_track, rotate
from .board_modifier import Board, Footprint, Track, get_orientation, get_position
from .element_position import ElementPosition, Side
from .preset_format import (
    DiodePlacement,
    Point,
    PresetItem,
    SwitchPreset,
    TrackSegment,
    Via,
    dump_switch_preset,
)

_LAYER_IDS = {"F.Cu": backend.F_CU, "B.Cu": backend.B_CU}
_LAYER_NAMES = {v: k for k, v in _LAYER_IDS.items()}
_SIDE_BY_LAYER = {"F.Cu": Side.FRONT, "B.Cu": Side.BACK}
_LAYER_BY_SIDE = {v: k for k, v in _SIDE_BY_LAYER.items()}


@dataclass
class ConnectionPreset:
    """Preset loaded from `kicad_pcb` template or JSON file.

    :param diode_positions: Diode positions relative to switch, `None` when
                            preset does not define them (tracks-only preset).
    :param tracks: Tracks and vias normalised to switch position and
                   orientation, with no netcodes and not added to any board.
    :param source_board: Board which `tracks` were copied from. Copies keep
                         pointer to it, so it must outlive them.
    """

    diode_positions: Optional[List[ElementPosition]]
    tracks: List[Track]
    source_board: Optional[Board] = None


def is_json_preset(path: str) -> bool:
    return Path(path).suffix.lower() == ".json"


def _to_vector(point: Point) -> Vector:
    return Vector(point.x_nm, point.y_nm)


def _to_point(vector: Vector) -> Point:
    return Point(int(vector.x), int(vector.y))


def _build_item(board: Board, item: PresetItem) -> Track:
    if isinstance(item, TrackSegment):
        return backend.new_track(
            board,
            _to_vector(item.start),
            _to_vector(item.end),
            layer=_LAYER_IDS[item.layer],
            width=item.width_nm,
        )
    return backend.new_via(
        board,
        _to_vector(item.position),
        diameter=item.diameter_nm,
        drill=item.drill_diameter_nm,
    )


def preset_items_to_tracks(board: Board, preset: SwitchPreset) -> List[Track]:
    """Creates (not added to the board) tracks and vias with no netcodes."""
    return [_build_item(board, item) for item in preset.items]


def preset_diode_positions(preset: SwitchPreset) -> Optional[List[ElementPosition]]:
    if preset.diodes is None:
        return None
    return [
        ElementPosition(
            d.position.x_nm / 1e6,
            d.position.y_nm / 1e6,
            d.orientation_deg,
            _SIDE_BY_LAYER[d.layer],
        )
        for d in preset.diodes
    ]


def normalize_template_tracks(tracks: List[Track], switch: Footprint) -> List[Track]:
    """Returns copies of `tracks`, without netcodes, in coordinates of `switch`
    (centered in switch position and rotated back to 0 degree orientation).
    """
    origin = get_position(switch)
    angle = get_orientation(switch)
    result = []
    for item in tracks:
        item_copy = duplicate_track(item)
        backend.set_net_code(item_copy, 0)
        if angle:
            rotate(item_copy, origin, angle)
        backend.move(item_copy, Vector(-origin.x, -origin.y))
        result.append(item_copy)
    return result


def _track_to_item(track: Track, board: Optional[Board]) -> PresetItem:
    if backend.is_via(track):
        if not backend.is_through_via(track):
            msg = "Only through vias are supported in switch presets"
            raise ValueError(msg)
        return Via(
            _to_point(backend.get_position(track)),
            backend.get_width(track),
            backend.get_drill(track),
        )
    if backend.is_arc(track):
        msg = "Arc tracks are not supported in switch presets yet"
        raise ValueError(msg)
    layer = backend.get_layer(track)
    if layer not in _LAYER_NAMES:
        name = backend.get_layer_name(board, layer) if board else layer
        msg = f"Track on unsupported layer '{name}', only F.Cu and B.Cu allowed"
        raise ValueError(msg)
    return TrackSegment(
        _to_point(backend.get_start(track)),
        _to_point(backend.get_end(track)),
        backend.get_width(track),
        _LAYER_NAMES[layer],
    )


def connection_preset_to_switch_preset(
    preset: ConnectionPreset, basis: Optional[dict] = None
) -> SwitchPreset:
    """Converts loaded (normalised) preset to its JSON representation.

    :raises ValueError: when preset contains items not representable in JSON
                        format (arcs, blind/buried vias, inner layers).
    """
    diodes = None
    if preset.diode_positions is not None:
        diodes = [
            DiodePlacement(
                Point(round(p.x * 1e6), round(p.y * 1e6)),
                p.orientation,
                _LAYER_BY_SIDE[p.side],
            )
            for p in preset.diode_positions
        ]
    items = [_track_to_item(t, preset.source_board) for t in preset.tracks]
    return SwitchPreset(diodes, items, basis)


def _to_json(args: argparse.Namespace) -> int:
    # imported here, `key_placer` depends on this module
    from .key_placer import KeyMatrix, KeyPlacer  # noqa: PLC0415

    board = backend.load_board(args.template)
    placer = KeyPlacer(board)
    preset = placer.load_kicad_pcb_preset(args.template, args.switch, args.diode)

    matrix = KeyMatrix(board, args.switch, args.diode)
    switch_reference = matrix.first_switch_reference()
    switch = matrix.switch_by_reference(switch_reference)
    diodes = matrix.diodes_by_switch_reference(switch_reference)
    basis = {
        "source": Path(args.template).name,
        "switchFootprint": backend.get_library_id(switch),
        "diodeFootprints": [backend.get_library_id(d) for d in diodes],
    }
    try:
        result = connection_preset_to_switch_preset(preset, basis)
    except ValueError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    sys.stdout.write(dump_switch_preset(result))
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m kbplacer.connection_preset",
        description="Switch preset conversion tools",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    to_json = subparsers.add_parser(
        "to-json",
        help="Convert kicad_pcb switch-diode template to JSON preset (stdout)",
    )
    to_json.add_argument("template", help="Path to kicad_pcb template file")
    to_json.add_argument(
        "--switch", default="SW{}", help="Switch annotation format (default SW{})"
    )
    to_json.add_argument(
        "--diode", default="D{}", help="Diode annotation format (default D{})"
    )
    args = parser.parse_args(argv)
    return _to_json(args)


if __name__ == "__main__":
    sys.exit(main())
