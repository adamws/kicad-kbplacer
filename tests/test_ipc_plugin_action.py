# SPDX-FileCopyrightText: 2026 adamws <adamws@users.noreply.github.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Runs the plugin of KiCad >= 11 as KiCad does: as a process connected to its window"""

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from .board_api import HEADLESS_SINCE
from .board_snapshot import snapshot_board
from .conftest import KICAD_VERSION

pytestmark = pytest.mark.skipif(
    KICAD_VERSION < (10,) or sys.platform != "linux",
    reason="Needs KiCad with IPC API in a virtual display",
)
requires_supported = pytest.mark.skipif(
    KICAD_VERSION < HEADLESS_SINCE, reason="Older KiCads use the SWIG plugin"
)

ROOT = Path(__file__).parents[1]

# Same as `python ENTRYPOINT` but dialogs are closed as soon as they show
RUN_PLUGIN = """
import pathlib, runpy, sys, wx
entrypoint = sys.argv[1]
sys.path[0] = str(pathlib.Path(entrypoint).parent)
def accept(dialog):
    print(dialog.GetTitle())
    for child in dialog.GetChildren():
        if isinstance(child, wx.TextCtrl) and "error" in dialog.GetTitle():
            print(child.GetValue())
    return wx.ID_OK
wx.Dialog.ShowModal = accept
wx.MessageBox = lambda message, *args: print(message)
runpy.run_path(entrypoint, run_name="__main__")
"""


@pytest.fixture()
def entrypoint(tmp_path) -> Path:
    """Files placed as in the package installed by KiCad"""
    directory = tmp_path / "com_github_adamws_kicad-kbplacer"
    shutil.copytree(
        ROOT / "kbplacer",
        directory,
        ignore=shutil.ignore_patterns("__pycache__", "presets"),
    )
    return Path(shutil.copy(ROOT / "kicad11/kbplacer_action.py", directory))


@pytest.fixture()
def kicad(tmp_path):
    from .board_api.ipc_server import IpcServer  # noqa: PLC0415

    server = IpcServer(tmp_path, window=True)
    yield server
    server.close()


def run_plugin(kicad, entrypoint) -> str:
    result = subprocess.run(
        [sys.executable, "-c", RUN_PLUGIN, str(entrypoint)],
        env=kicad.environment,
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )
    # KiCad shows it as an error
    assert result.stderr == ""
    return result.stdout


def open_board(kicad, state):
    from kbplacer.kbplacer_dialog import WindowState  # noqa: PLC0415

    state = {**json.loads(str(WindowState())), **state}
    kicad.open(ROOT / "examples/2x2/keyboard-before.kicad_pcb")
    directory = Path(kicad.board.document.project.path)
    # the dialog starts with settings from the previous run
    (directory / "kbplacer.log").write_text(f"INFO: GUI state: {json.dumps(state)}\n")
    return state


@requires_supported
def test_plugin_changes_open_board(kicad, entrypoint, tmp_path) -> None:
    from kbplacer.backend import save_board  # noqa: PLC0415
    from kbplacer.kbplacer_dialog import WindowState  # noqa: PLC0415
    from kbplacer.kbplacer_plugin import run_from_gui  # noqa: PLC0415

    example = ROOT / "examples/2x2"
    state = {
        "layout_path": str(example / "kle.json"),
        "route_rows_and_columns": True,
        "generate_outline": True,
        "outline_delta": 1.0,
    }
    state = open_board(kicad, state)

    before = {i.id.value for i in kicad.board.get_footprints()}
    assert run_plugin(kicad, entrypoint).splitlines() == ["kbplacer"]
    assert {i.id.value for i in kicad.board.get_footprints()} == before

    result = tmp_path / "result.kicad_pcb"
    kicad.board.save_as(str(result))
    # same as without the window
    expected = tmp_path / "expected.kicad_pcb"
    shutil.copyfile(example / "keyboard-before.kicad_pcb", expected)
    save_board(run_from_gui(str(expected), WindowState.from_dict(state)), str(expected))
    snapshot = snapshot_board(str(result))
    assert snapshot["tracks"]
    assert snapshot["outline"]
    assert snapshot == snapshot_board(str(expected))


@requires_supported
def test_plugin_shows_errors(kicad, entrypoint) -> None:
    open_board(kicad, {"layout_path": "missing.json"})
    title, error, message = run_plugin(kicad, entrypoint).splitlines()[:3]
    assert (title, error) == ("kbplacer", "kbplacer error")
    assert "missing.json" in message


@pytest.mark.skipif(KICAD_VERSION >= HEADLESS_SINCE, reason="KiCad is supported")
def test_plugin_refuses_older_kicad(kicad, entrypoint) -> None:
    open_board(kicad, {})
    assert "only with KiCad 11" in run_plugin(kicad, entrypoint)
