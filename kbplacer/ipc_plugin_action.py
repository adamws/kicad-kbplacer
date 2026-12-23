# SPDX-FileCopyrightText: 2026 adamws <adamws@users.noreply.github.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Plugin for KiCad >= 11, which starts it in a new process and gives it access to the IPC
API with environment variables"""

from __future__ import annotations

import logging
import os
from pathlib import Path

import wx
from kipy import KiCad

APP_NAME = "kbplacer"


def _prefer_running_kicad() -> None:
    """KiCad does not have to be in PATH, and there may be more than one version of it"""
    kicad_cli = KiCad().get_kicad_binary_path("kicad-cli")
    directory = str(Path(kicad_cli).parent)
    os.environ["PATH"] = os.pathsep.join([directory, os.environ.get("PATH", "")])


def _run() -> None:
    # version of KiCad is checked by import, when the right one must be already in PATH
    _prefer_running_kicad()

    from . import plugin_dialog  # noqa: PLC0415
    from .backend.ipc import (  # noqa: PLC0415
        get_open_document,
        push,
        read_open_board,
    )
    from .kbplacer_dialog import WindowState  # noqa: PLC0415
    from .kbplacer_plugin import run_from_gui  # noqa: PLC0415
    from .kicad_version import KICAD_VERSION_STRING  # noqa: PLC0415
    from .warning_dialog import get_warnings_from_log  # noqa: PLC0415

    document = get_open_document()

    def _run_on_open_board(state: WindowState) -> None:
        # the board can be edited when the dialog is open, so read it just now
        board = read_open_board(document)
        push(run_from_gui(board.path, state, board))

    # it logs each message
    logging.getLogger("pynng").setLevel(logging.WARNING)
    initial_state = plugin_dialog.initialize(document.path, KICAD_VERSION_STRING)
    plugin_dialog.show(None, initial_state, _run_on_open_board)
    if warning := get_warnings_from_log(None, plugin_dialog.LOG_FILE):
        warning.ShowModal()


def _silence_stderr() -> None:
    """KiCad shows an error when a plugin writes anything there and GTK does it often,
    about unimportant things. Errors of the plugin have their own dialog."""
    devnull = os.open(os.devnull, os.O_WRONLY)
    os.dup2(devnull, 2)
    os.close(devnull)


def main() -> None:
    _silence_stderr()
    app = wx.App()
    app.SetAppName(APP_NAME)
    try:
        _run()
    except Exception as e:  # noqa: BLE001
        from .error_dialog import ErrorDialog  # noqa: PLC0415

        ErrorDialog(None, e).ShowModal()
