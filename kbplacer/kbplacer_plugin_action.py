# SPDX-FileCopyrightText: 2025 adamws <adamws@users.noreply.github.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Plugin which uses SWIG, for KiCad < 11. The other one is `ipc_plugin_action.py`"""

from __future__ import annotations

import os
import sys

import pcbnew
import wx

from . import plugin_dialog
from .error_dialog import ErrorDialog
from .kbplacer_plugin import run_from_gui
from .warning_dialog import get_warnings_from_log


class KbplacerPluginAction(pcbnew.ActionPlugin):
    def defaults(self) -> None:
        self.name = "Keyboard Plugin"
        self.category = "Mechanical Keyboard Helper"
        self.description = "Automated placement and routing for keyboard PCBs"
        self.show_toolbar_button = True
        self.icon_file_name = os.path.join(os.path.dirname(__file__), "icon.png")

    def initialize(self) -> None:
        version = pcbnew.Version()
        if int(version.split(".")[0]) < 6:
            msg = f"KiCad version {version} is not supported"
            raise RuntimeError(msg)
        if sys.version_info < (3, 8):
            vinfo = sys.version_info
            version_str = f"{vinfo.major}.{vinfo.minor}.{vinfo.micro}"
            msg = f"Python {version_str} is not supported"
            raise RuntimeError(msg)

        board_filename = pcbnew.GetBoard().GetFileName()
        if board_filename:
            board_filename = os.path.abspath(board_filename)
        self.pcb_file_path = board_filename
        self.window_state = plugin_dialog.initialize(board_filename, version)

    def __run(self) -> None:
        self.window = wx.GetActiveWindow()
        self.initialize()
        plugin_dialog.show(
            self.window,
            self.window_state,
            lambda state: run_from_gui(self.pcb_file_path, state),
        )

    def Run(self) -> None:
        try:
            self.__run()
            if warning := get_warnings_from_log(self.window, plugin_dialog.LOG_FILE):
                warning.ShowModal()
        except Exception as e:
            error = ErrorDialog(self.window, e)
            error.ShowModal()
