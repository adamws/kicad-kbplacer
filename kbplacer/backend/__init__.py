# SPDX-FileCopyrightText: 2026 adamws <adamws@users.noreply.github.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""The only way kbplacer talks to KiCad: functions on boards and their items, which are
objects of the API in use and should be passed around without looking inside.

- KiCad < 11: ``swig``, the ``pcbnew`` module

Everything else in kbplacer must not depend on the KiCad version or its API.
"""

from __future__ import annotations

from ..swig_geometry import (
    connectivity_items,
    footprint_hull_points,
    pad_shape,
    track_shape,
)
from .swig import *  # noqa: F403

__all__ = [  # noqa: PLE0604
    "connectivity_items",
    "footprint_hull_points",
    "pad_shape",
    "track_shape",
]
