# SPDX-FileCopyrightText: 2025 adamws <adamws@users.noreply.github.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

from .element_position import ElementPosition, Side

DEFAULT_DIODE_POSITION = ElementPosition(5.08, 4.0, 90.0, Side.BACK)
ZERO_POSITION = ElementPosition(0, 0, 0, Side.FRONT)

# KiCad 11 (10.99 are its development builds) has no SWIG `pcbnew` module, the IPC
# API is the only one. Older versions keep using SWIG.
IPC_SINCE = (10, 99, 0)
# Both can be used there. Items can't be flipped over the IPC API of older versions
IPC_PLUGIN_SINCE = (10, 0, 6)
