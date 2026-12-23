# SPDX-FileCopyrightText: 2025 adamws <adamws@users.noreply.github.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

from . import backend
from .backend import duplicate_track
from .board_modifier import (
    Board,
    get_footprint,
    get_orientation,
    get_position,
    get_side,
    set_position,
    set_rotation,
    set_side,
)


def copy_from_template_to_board(
    board: Board,
    template_path: str,
    route_tracks: bool,
) -> None:
    """Copy positions of elements and tracks from template to board.
    This method does not copy parts itself - parts to be positioned
    need to be present in board prior to calling this.
    """
    template = backend.load_board(template_path)

    for footprint in backend.get_footprints(template):
        reference = backend.get_reference(footprint)
        destination_footprint = get_footprint(board, reference)

        side = get_side(footprint)
        position = get_position(footprint)
        orientation = get_orientation(footprint)

        set_side(destination_footprint, side)
        set_position(destination_footprint, position)
        set_rotation(destination_footprint, orientation)

    if route_tracks:
        for track in backend.get_tracks(template):
            clone = duplicate_track(track)
            backend.move_to_net_of_board(board, clone)
            backend.add_item(board, clone)
