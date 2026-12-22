# SPDX-FileCopyrightText: 2026 adamws <adamws@users.noreply.github.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""SWIG `pcbnew` backend, removed at the KiCad 11 cutover"""

import pcbnew


def version() -> str:
    return pcbnew.Version()
