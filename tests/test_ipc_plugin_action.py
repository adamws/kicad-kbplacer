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
    KICAD_VERSION < HEADLESS_SINCE, reason="Older KiCads use the SWIG plugin"
)

ROOT = Path(__file__).parents[1]
ENTRYPOINT = ROOT / "kicad11/kbplacer_action.py"

# KiCad has `kbplacer` next to the entrypoint. Dialogs are closed as soon as they show
RUN_PLUGIN = f"""
import runpy, sys, wx
sys.path.insert(0, {str(ROOT)!r})
def accept(dialog):
    print(dialog.GetTitle())
    for child in dialog.GetChildren():
        if isinstance(child, wx.TextCtrl) and "error" in dialog.GetTitle():
            print(child.GetValue())
    return wx.ID_OK
wx.Dialog.ShowModal = accept
runpy.run_path({str(ENTRYPOINT)!r}, run_name="__main__")
"""


@pytest.fixture()
def kicad(tmp_path):
    from .board_api.ipc_server import IpcServer  # noqa: PLC0415

    server = IpcServer(tmp_path, window=True)
    yield server
    server.close()


def run_plugin(kicad) -> str:
    result = subprocess.run(
        [sys.executable, "-c", RUN_PLUGIN],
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


def test_plugin_changes_open_board(kicad, tmp_path) -> None:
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
    assert run_plugin(kicad).splitlines() == ["kbplacer"]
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


def test_plugin_shows_errors(kicad) -> None:
    open_board(kicad, {"layout_path": "missing.json"})
    title, error, message = run_plugin(kicad).splitlines()[:3]
    assert (title, error) == ("kbplacer", "kbplacer error")
    assert "missing.json" in message
