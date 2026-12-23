# SPDX-FileCopyrightText: 2026 adamws <adamws@users.noreply.github.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""KiCad boards for tests, independent of the KiCad API used underneath.

See `interface.py` for what a board can do.
"""

from __future__ import annotations

import sys
from typing import Any, Optional

from ..kicad_version import KICAD_VERSION
from .interface import (
    Board,
    BoardApi,
    Box,
    Footprint,
    KbplacerView,
    Layer,
    Net,
    Pad,
    PathLike,
    Point,
    Track,
    TrackKind,
    from_mm,
    point_mm,
)

__all__ = [
    "HEADLESS_SINCE",
    "Board",
    "Box",
    "Footprint",
    "KbplacerView",
    "Layer",
    "Net",
    "Pad",
    "Point",
    "Track",
    "TrackKind",
    "close_board_api",
    "create_board",
    "from_mm",
    "get_board_api",
    "load_board",
    "point_mm",
    "select_board_api",
    "wrap_board",
]

# KiCad with `kicad-cli api-server` and without `pcbnew` module, X.99 are nightly builds
HEADLESS_SINCE = (10, 99)

_api: Optional[BoardApi] = None
_name = "auto"


def select_board_api(name: str) -> None:
    """Set which implementation to use: swig, ipc or auto"""
    global _name  # noqa: PLW0603
    _name = name


def _default_name() -> str:
    # KiCad 10 has both, IPC only on Linux where a virtual display hides its window
    first_ipc = (10,) if sys.platform == "linux" else HEADLESS_SINCE
    return "ipc" if first_ipc <= KICAD_VERSION else "swig"


def get_board_api() -> BoardApi:
    global _api  # noqa: PLW0603
    if _api is None:
        # only one of them can be imported on some versions
        if (_default_name() if _name == "auto" else _name) == "ipc":
            from .ipc import IpcBoardApi  # noqa: PLC0415

            _api = IpcBoardApi()
        else:
            from .swig import SwigBoardApi  # noqa: PLC0415

            _api = SwigBoardApi()
    return _api


def close_board_api() -> None:
    global _api  # noqa: PLW0603
    if _api is not None:
        _api.close()
        _api = None


def create_board(project_file: Optional[PathLike] = None) -> Board:
    return get_board_api().create_board(project_file)


def load_board(path: PathLike) -> Board:
    return get_board_api().load_board(path)


def wrap_board(board: Any) -> Board:
    return get_board_api().wrap_board(board)
