# SPDX-FileCopyrightText: 2026 adamws <adamws@users.noreply.github.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""The only way kbplacer talks to KiCad: functions on boards and their items, which
are objects of the API in use and should be passed around without looking inside.

- KiCad < 11: ``swig``, the ``pcbnew`` module
- KiCad >= 11: ``model``, board in memory, which ``ipc`` reads from KiCad and writes back
  using its IPC API

Everything else in kbplacer must not depend on the KiCad version or its API.
"""

from __future__ import annotations

from typing import Any, NoReturn

from ..kicad_version import USE_IPC

if USE_IPC:
    from .model import *  # noqa: F403
    from .model import B_CU, F_CU, Vector, duplicate_track, rotate
    from .shapes import (
        connectivity_items,
        get_clearance,
        get_track_width,
        is_inside_pad,
        pad_shape,
        track_shape,
    )

    try:
        from .ipc import (
            create_board,
            footprint_hull_points,
            get_selected_footprints,
            load_board,
            load_footprint,
            load_template,
            save_board,
            save_template,
        )
    except ModuleNotFoundError as e:
        if e.name != "kipy":
            raise

        # fail only when it is needed, schematics can be created without it
        def _no_client(*_args: Any, **_kwargs: Any) -> NoReturn:
            msg = (
                "KiCad API client is needed to work with boards of KiCad 11, "
                "install it with `pip install kbplacer[ipc]`"
            )
            raise RuntimeError(msg)

        create_board = _no_client
        footprint_hull_points = _no_client
        get_selected_footprints = _no_client
        load_board = _no_client
        load_footprint = _no_client
        load_template = _no_client
        save_board = _no_client
        save_template = _no_client
else:
    from ..swig_geometry import (  # type: ignore[assignment]
        connectivity_items,
        footprint_hull_points,
        pad_shape,
        track_shape,
    )
    from .swig import *  # type: ignore[assignment] # noqa: F403
