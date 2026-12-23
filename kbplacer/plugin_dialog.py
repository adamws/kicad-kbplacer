# SPDX-FileCopyrightText: 2025 adamws <adamws@users.noreply.github.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Everything what happens after starting the plugin from KiCad's window, the same for
both plugin systems of KiCad (`kbplacer_plugin_action.py` and `ipc_plugin_action.py`)"""

from __future__ import annotations

import logging
import os
import sys
from typing import Any, Callable

import wx

from . import __version__
from .kbplacer_dialog import (
    KbplacerDialog,
    WindowState,
    load_window_state_from_log,
)
from .plugin_error import PluginError

logger = logging.getLogger(__name__)

LOG_FILE = "kbplacer.log"


def initialize(board_path: str, kicad_version: str) -> WindowState:
    """Go to directory of the board and start logging there"""
    if not board_path:
        msg = "Could not locate .kicad_pcb file, open or create it first"
        raise PluginError(msg)

    # go to the project folder - so that log will be in proper place
    os.chdir(os.path.dirname(os.path.abspath(board_path)))

    # Remove all handlers associated with the root logger object.
    for handler in logging.root.handlers[:]:
        logging.root.removeHandler(handler)

    # if log file already exist (from previous plugin run),
    # try to get window state from it, must be done before setting up new logger
    window_state = load_window_state_from_log(LOG_FILE)

    if window_state.key_info.start_index < 0:
        window_state.key_info.start_index = 1

    # set up logger
    logging.basicConfig(
        level=logging.DEBUG,
        filename=LOG_FILE,
        filemode="w",
        format="%(levelname)s: %(filename)s:%(lineno)d: %(message)s",
    )
    logger.info(f"Plugin version: {__version__}")
    logger.info(f"Python version: {repr(sys.version)}")
    logger.info(f"KiCad version: {kicad_version} with {wx.version()}")
    return window_state


def show(
    parent: Any, window_state: WindowState, run: Callable[[WindowState], Any]
) -> None:
    """Show the dialog and `run` when it was accepted"""
    dlg = KbplacerDialog(parent, "kbplacer", initial_state=window_state)
    if dlg.ShowModal() == wx.ID_OK:
        gui_state = dlg.get_window_state()
        logger.info(f"GUI state: {gui_state}")
        run(gui_state)
    else:
        # field validators are not executed on cancel so getting window
        # state might raise an exception. Since we are cancelling,
        # do not bother user with them.
        try:
            gui_state = dlg.get_window_state()
            logger.info(f"GUI state: {gui_state}")
        except Exception:
            pass

    dlg.Destroy()
    logging.shutdown()
