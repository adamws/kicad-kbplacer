# SPDX-FileCopyrightText: 2026 adamws <adamws@users.noreply.github.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Conversion between millimetres and KiCad internal units (nanometres)"""

IU_PER_MM = 1_000_000


def from_mm(value: float) -> int:
    # truncates, the same as `pcbnew.FromMM`
    return int(float(value) * IU_PER_MM)


def to_mm(value: int) -> float:
    return value / IU_PER_MM
