# SPDX-FileCopyrightText: 2026 adamws <adamws@users.noreply.github.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Runs the IPC plugin as KiCad does: as a process connected to its window,
and without KiCad, when it must find the window on its own"""

import json
import re
import shutil
import socket
import subprocess
import sys
from pathlib import Path

import pytest

from kbplacer.defaults import IPC_PLUGIN_SINCE

from .board_snapshot import snapshot_board
from .conftest import KICAD_VERSION

pytestmark = pytest.mark.skipif(
    KICAD_VERSION < (10,) or sys.platform != "linux",
    reason="Needs KiCad with IPC API in a virtual display",
)
requires_supported = pytest.mark.skipif(
    KICAD_VERSION < IPC_PLUGIN_SINCE, reason="Older KiCads use the SWIG plugin"
)

ROOT = Path(__file__).parents[1]

# Same as `python ENTRYPOINT` but dialogs are closed as soon as they show
RUN_PLUGIN = """
import os, pathlib, runpy, sys, wx
entrypoint = sys.argv[1]
sys.path[0] = str(pathlib.Path(entrypoint).parent)
def accept(dialog):
    print(dialog.GetTitle())
    if dialog.GetTitle() == "kbplacer":
        wait_for_connection(dialog)
    for child in dialog.GetChildren():
        if isinstance(child, wx.TextCtrl) and "error" in dialog.GetTitle():
            print(child.GetValue())
    return wx.ID_OK
def find(window, kind):
    return next(i for i in window.GetChildren() if type(i).__name__ == kind)
def wait_for_connection(dialog):
    # only the first status which is not temporary
    widget = find(dialog, "ConnectionWidget")
    ok = wx.FindWindowById(wx.ID_OK, dialog)
    if len(sys.argv) > 2:
        address = find(widget, "ComboBox")
        address.SetValue(sys.argv[2])
        address.ProcessWindowEvent(
            wx.CommandEvent(wx.EVT_TEXT_ENTER.typeId, address.GetId())
        )
        assert not ok.IsEnabled()
    text = widget.GetChildren()[-1]
    loop = wx.GUIEventLoop()
    with wx.EventLoopActivator(loop):
        while text.GetLabel() == "Connecting...":
            loop.Dispatch()
    print(text.GetLabel(), "OK" if ok.IsEnabled() else "blocked")
    if not ok.IsEnabled():
        sys.exit()
wx.Dialog.ShowModal = accept
wx.MessageBox = lambda message, *args: print(message)
if "FAKE_KICAD_VERSION" in os.environ:
    from kipy.kicad import KiCad, KiCadVersion
    version = KiCadVersion.from_git_describe(os.environ["FAKE_KICAD_VERSION"])
    KiCad.get_version = lambda self: version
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


def run_plugin(kicad, entrypoint, *args, env=None, cwd=None) -> str:
    result = subprocess.run(
        [sys.executable, "-c", RUN_PLUGIN, str(entrypoint), *args],
        env=kicad.environment if env is None else env,
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    if env is None:
        # KiCad shows it as an error
        assert result.stderr == ""
    return result.stdout


@pytest.fixture()
def standalone(kicad, tmp_path):
    """Arguments for the plugin which was not started by KiCad"""
    open_board(kicad, {})
    directory = tmp_path / "standalone"
    directory.mkdir()
    missing = f"ipc://{directory / 'missing.sock'}"
    env = {**kicad.environment, "KICAD_API_SOCKET": missing}
    del env["KICAD_API_TOKEN"]
    return {"env": env, "cwd": directory}


def open_board(kicad, state, example="2x2"):
    from kbplacer.kbplacer_dialog import WindowState  # noqa: PLC0415

    state = {**json.loads(str(WindowState())), **state}
    kicad.open(ROOT / "examples" / example / "keyboard-before.kicad_pcb")
    directory = Path(kicad.board.document.project.path)
    # the dialog starts with settings from the previous run
    (directory / "kbplacer.log").write_text(f"INFO: GUI state: {json.dumps(state)}\n")
    return state


def diodes(position_option, template_path):
    return {
        "annotation_format": "D{}",
        "position_option": position_option,
        "position": None,
        "template_path": template_path,
    }


COMPLEX = "2x3-rotations-custom-diode-with-track-and-complex-footprint"


@requires_supported
@pytest.mark.parametrize(
    ("example", "state"),
    [
        pytest.param("2x2", {"generate_outline": True, "outline_delta": 1.0}, id="2x2"),
        pytest.param(
            "2x2", {"template_path": "{example}/keyboard-after.kicad_pcb"}, id="copy"
        ),
        pytest.param(COMPLEX, {"diode_info": diodes("Relative", "")}, id="relative"),
        pytest.param(
            COMPLEX,
            {"diode_info": diodes("Relative", "{output}/saved.kicad_pcb")},
            id="save-template",
        ),
        pytest.param(
            COMPLEX,
            {"diode_info": diodes("Preset", "{example}/diode_template.kicad_pcb")},
            id="load-template",
        ),
    ],
)
def test_plugin_changes_open_board(kicad, entrypoint, tmp_path, example, state) -> None:
    from kbplacer.backend import save_board  # noqa: PLC0415
    from kbplacer.kbplacer_dialog import WindowState  # noqa: PLC0415
    from kbplacer.kbplacer_plugin import run_from_gui  # noqa: PLC0415

    directory = ROOT / "examples" / example

    def _state(output: Path) -> dict:
        output.mkdir()
        text = json.dumps({"layout_path": "{example}/kle.json", **state})
        text = text.replace("{example}", str(directory))
        return json.loads(text.replace("{output}", str(output)))

    open_board(kicad, _state(tmp_path / "plugin"), example)
    before = {i.id.value for i in kicad.board.get_footprints()}
    title, connection, *others = run_plugin(kicad, entrypoint).splitlines()
    assert title == "kbplacer"
    assert others in ([], ["kbplacer warning"])
    assert re.fullmatch(r"KiCad [0-9.]+, board.kicad_pcb OK", connection)
    assert {i.id.value for i in kicad.board.get_footprints()} == before

    result = tmp_path / "result.kicad_pcb"
    kicad.board.save_as(str(result))
    # same as without the window, on KiCad 10 it is also comparison with SWIG
    expected = tmp_path / "expected.kicad_pcb"
    shutil.copyfile(directory / "keyboard-before.kicad_pcb", expected)
    expected_state = {
        **json.loads(str(WindowState())),
        **_state(tmp_path / "expected"),
    }
    save_board(
        run_from_gui(str(expected), WindowState.from_dict(expected_state)),
        str(expected),
    )
    snapshot = snapshot_board(str(result))
    assert snapshot["tracks"]
    assert bool(snapshot["outline"]) == state.get("generate_outline", False)
    assert snapshot == snapshot_board(str(expected))

    saved = [
        f"{d}/saved.kicad_pcb" for d in (tmp_path / "plugin", tmp_path / "expected")
    ]
    if "saved.kicad_pcb" in json.dumps(state):
        template = snapshot_board(saved[0])
        assert template["footprints"]
        assert template["tracks"]
        assert template == snapshot_board(saved[1])


@requires_supported
def test_plugin_shows_errors(kicad, entrypoint) -> None:
    open_board(kicad, {"layout_path": "missing.json"})
    title, _, error, message = run_plugin(kicad, entrypoint).splitlines()[:4]
    assert (title, error) == ("kbplacer", "kbplacer error")
    assert "missing.json" in message


@requires_supported
def test_plugin_uses_language_of_kicad(kicad, entrypoint, tmp_path) -> None:
    open_board(kicad, {})
    (settings,) = (tmp_path / "config").glob("*/kicad_common.json")
    content = json.loads(settings.read_text(encoding="utf-8"))
    content.setdefault("system", {})["language"] = "Deutsch"
    settings.write_text(json.dumps(content), encoding="utf-8")
    run_plugin(kicad, entrypoint)
    directory = Path(kicad.board.document.project.path)
    assert "Language: de\n" in (directory / "kbplacer.log").read_text(encoding="utf-8")


def test_plugin_refuses_older_kicad(kicad, entrypoint) -> None:
    open_board(kicad, {})
    env = {**kicad.environment, "FAKE_KICAD_VERSION": "9.0.9"}
    assert "only with KiCad 10.0.6" in run_plugin(kicad, entrypoint, env=env)


def test_standalone_without_kicad(kicad, entrypoint, standalone) -> None:
    output = run_plugin(kicad, entrypoint, **standalone)
    assert output.splitlines() == ["kbplacer", "Not connected blocked"]


@requires_supported
def test_standalone_with_selected_kicad(kicad, entrypoint, standalone) -> None:
    from kbplacer.kbplacer_dialog import (  # noqa: PLC0415
        WindowState,
        load_window_state_from_log,
    )

    directory = Path(kicad.board.document.project.path)
    (directory / "kbplacer.log").unlink()
    state = json.loads(str(WindowState()))
    state["layout_path"] = str(ROOT / "examples/2x2/kle.json")
    (standalone["cwd"] / "kbplacer.log").write_text(f"GUI state: {json.dumps(state)}")

    assert not kicad.board.get_tracks()
    output = run_plugin(
        kicad, entrypoint, kicad.environment["KICAD_API_SOCKET"], **standalone
    )
    assert "board.kicad_pcb OK" in output
    assert "error" not in output
    assert kicad.board.get_tracks()
    # next to the board, where it is looked for when started from KiCad
    log = load_window_state_from_log(str(directory / "kbplacer.log"))
    assert log == WindowState.from_dict(state)


def test_standalone_refuses_older_kicad(kicad, entrypoint, standalone) -> None:
    standalone["env"]["FAKE_KICAD_VERSION"] = "9.0.9"
    output = run_plugin(
        kicad, entrypoint, kicad.environment["KICAD_API_SOCKET"], **standalone
    )
    assert "is not supported" in output
    assert "blocked" in output


def test_find_running_kicads(kicad, tmp_path, monkeypatch) -> None:
    from kbplacer import ipc_connection  # noqa: PLC0415

    open_board(kicad, {})
    address = kicad.environment["KICAD_API_SOCKET"][len("ipc://") :]
    # what is left by a crashed KiCad
    directory = tmp_path / "kicad"
    directory.mkdir()
    with socket.socket(socket.AF_UNIX) as s:
        s.bind(str(directory / "api.sock"))
    monkeypatch.setattr(
        ipc_connection,
        "_socket_directories",
        lambda: [directory, Path(address).parent],
    )
    addresses = ipc_connection.find_addresses()
    assert address in addresses
    assert str(directory / "api.sock") not in addresses
