# SPDX-FileCopyrightText: 2026 adamws <adamws@users.noreply.github.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Plugin which uses the IPC API: the only one for KiCad 11, on KiCad 10 the user can choose
between it and `kbplacer_plugin_action.py`. KiCad starts it in a new process and gives it
access to the API with environment variables.

It can be also started without KiCad (`python -m kbplacer.ipc_plugin_action`), then it
connects to KiCad which is already running or waits for it.
"""

from __future__ import annotations

import logging
import os
import shutil
import sys
from pathlib import Path

import wx
from kipy import KiCad

from .ipc_connection import (
    TOKEN_VARIABLE,
    ConnectionState,
    ConnectionStatus,
    KicadConnection,
    connect,
)
from .language import load_kicad_translations, read_language

APP_NAME = "kbplacer"
IDENTIFIER = "com.github.adamws.kicad-kbplacer"

logger = logging.getLogger(__name__)

UNSUPPORTED_MESSAGE = (
    "This button works only with KiCad 10.0.6 and newer.\n"
    "Use the other button of the plugin, which does not need KiCad API.\n\n"
    "This one can be hidden in Preferences > PCB Editor > Plugins."
)


def _prefer_running_kicad() -> None:
    """KiCad does not have to be in PATH, and there may be more than one version of it"""
    kicad_cli = KiCad().get_kicad_binary_path("kicad-cli")
    directory = str(Path(kicad_cli).parent)
    os.environ["PATH"] = os.pathsep.join([directory, os.environ.get("PATH", "")])


def _use_only_ipc() -> None:
    """Without this `pcbnew` module would be used when there is one: always on KiCad 10. On
    KiCad 11 it may belong to another KiCad, installed in the same system"""
    sys.modules["pcbnew"] = None  # type: ignore[assignment]


def _use_kicad_language(status: ConnectionStatus) -> None:
    """Without connection it is the language of the system"""
    kicad_cli = shutil.which("kicad-cli") or ""
    language = None
    if status.version:
        try:
            kicad = connect(status.address)
            kicad_cli = kicad.get_kicad_binary_path("kicad-cli")
            # there is no request for the language, but its settings are in the same place
            settings = Path(kicad.get_plugin_settings_path(IDENTIFIER)).parents[1]
            language = read_language(settings / "kicad_common.json")
        except Exception as e:  # noqa: BLE001
            # not important enough to stop
            logger.info(f"Could not get language of KiCad: {e!r}")
    load_kicad_translations(kicad_cli, language)


def _run(*, started_by_kicad: bool) -> None:
    from . import plugin_dialog  # noqa: PLC0415
    from .kbplacer_dialog import WindowState  # noqa: PLC0415
    from .warning_dialog import get_warnings_from_log  # noqa: PLC0415

    connection = KicadConnection()
    status = connection.check()
    # KiCad 9 shows the button of this plugin too when its API is enabled, next to the
    # button of the SWIG plugin. `plugin.json` can't tell which version is required.
    if started_by_kicad and status.state == ConnectionState.UNSUPPORTED:
        wx.MessageBox(UNSUPPORTED_MESSAGE, APP_NAME, wx.OK | wx.ICON_INFORMATION)
        return

    log_file = Path(plugin_dialog.LOG_FILE)

    def _run_on_open_board(state: WindowState) -> None:
        nonlocal log_file

        connection.stop()
        connection.use()
        # version of KiCad is checked by import, when the right one must be already in PATH
        _prefer_running_kicad()
        from .backend.ipc import (  # noqa: PLC0415
            get_open_document,
            push,
            read_open_board,
        )
        from .kbplacer_plugin import run_from_gui  # noqa: PLC0415
        from .kicad_version import KICAD_VERSION_STRING  # noqa: PLC0415

        document = get_open_document()
        # another board could be selected in the dialog, log belongs next to it. Do not
        # change the directory, there may be paths relative to it in `state`.
        board_log = Path(document.path).with_name(plugin_dialog.LOG_FILE)
        if document.path and board_log.resolve() != log_file.resolve():
            plugin_dialog.start_logging(str(board_log), KICAD_VERSION_STRING)
            logger.info(f"GUI state: {state}")
            log_file = board_log

        # the board can be edited when the dialog is open, so read it just now
        board = read_open_board(document)
        push(run_from_gui(board.path, state, board))

    # it logs each message
    logging.getLogger("pynng").setLevel(logging.WARNING)
    if status.board_path or (
        started_by_kicad and status.state == ConnectionState.NO_BOARD
    ):
        initial_state = plugin_dialog.initialize(status.board_path, status.version)
    else:
        initial_state = plugin_dialog.initialize_here("unknown")
    log_file = log_file.absolute()
    _use_kicad_language(status)
    try:
        plugin_dialog.show(None, initial_state, _run_on_open_board, connection)
    finally:
        connection.stop()
    if warning := get_warnings_from_log(None, str(log_file)):
        warning.ShowModal()


def _silence_stderr() -> None:
    """KiCad shows an error when a plugin writes anything there and GTK does it often,
    about unimportant things. Errors of the plugin have their own dialog."""
    devnull = os.open(os.devnull, os.O_WRONLY)
    os.dup2(devnull, 2)
    os.close(devnull)


def main() -> None:
    started_by_kicad = TOKEN_VARIABLE in os.environ
    if started_by_kicad:
        _silence_stderr()
    _use_only_ipc()
    app = wx.App()
    app.SetAppName(APP_NAME)
    try:
        _run(started_by_kicad=started_by_kicad)
    except Exception as e:  # noqa: BLE001
        from .error_dialog import ErrorDialog  # noqa: PLC0415

        ErrorDialog(None, e).ShowModal()


if __name__ == "__main__":
    main()
