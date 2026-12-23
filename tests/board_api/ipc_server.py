# SPDX-FileCopyrightText: 2026 adamws <adamws@users.noreply.github.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""KiCad running in the background and serving the IPC API to tests.

- KiCad 11: headless `kicad-cli api-server`
- KiCad 10: has no headless mode, so it is `pcbnew` in a virtual display

A server has one board open. Starting it takes seconds, so there is one per test
session and boards are swapped by replacing the file and reverting to it.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
import time
import weakref
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, Optional

from kipy import KiCad
from kipy.board import Board as KiCadBoard
from kipy.board_types import FootprintInstance
from kipy.errors import ApiError, ConnectionError

from ..kicad_version import KICAD_VERSION
from . import HEADLESS_SINCE

if TYPE_CHECKING:
    from .ipc import IpcBoard

EMPTY_BOARD = Path(__file__).parents[1] / "data/boards/empty.kicad_pcb"
TIMEOUT_MS = 20_000
START_TIMEOUT_S = 60
LOCK = Path(tempfile.gettempdir()) / "kbplacer-tests-pcbnew.lock"


class IpcServer:
    def __init__(self, directory: Path, *, window: bool = False) -> None:
        """With `window` it is `pcbnew` also when KiCad has the headless mode"""
        self._window = window or KICAD_VERSION < HEADLESS_SINCE
        self._directory = directory
        self._slot = directory / "slot" / "board.kicad_pcb"
        self._slot.parent.mkdir()
        self._kicad: Optional[KiCad] = None
        self._board: Optional[KiCadBoard] = None
        # only with window:
        self._display: Any = None
        self._process: Optional[subprocess.Popen] = None
        # for plugins, which are started as separate processes
        self.environment: Dict[str, str] = {}
        self._footprints: Dict[Path, FootprintInstance] = {}
        # weak, there is no need to keep the content of boards which nobody uses
        self._active: Optional[weakref.ReferenceType[IpcBoard]] = None

    @property
    def board(self) -> KiCadBoard:
        assert self._board is not None
        return self._board

    @property
    def active(self) -> Optional[IpcBoard]:
        """Owner of the open board"""
        return self._active() if self._active else None

    def release(self, owner: IpcBoard) -> None:
        """Content of the open board is not needed anymore"""
        if self.active is owner:
            self._active = None

    def open(self, path: Path, owner: Optional[IpcBoard] = None) -> None:
        """Replace the open board with a copy of `path`"""
        if self.active is not None:
            self.active.deactivate()
        self._open(path)
        self._active = weakref.ref(owner) if owner else None

    def _open(self, path: Path) -> None:
        shutil.copyfile(path, self._slot)
        if self._board is not None:
            try:
                self._board.revert()
                return
            except (ApiError, ConnectionError):
                # do not let one crash fail all remaining tests
                self.close()
        self._start()

    def footprint(self, library: Path, name: str) -> FootprintInstance:
        """Footprint from a `.pretty` directory. There is no API for that, so it is
        loaded as a board with nothing else, which closes the open one"""
        path = library / f"{name}.kicad_mod"
        if path not in self._footprints:
            content = path.read_text(encoding="utf-8")
            # Content is parsed according to the version of the board. Files without
            # version are from KiCad 5
            version = re.search(r"\(version (\d+)\)", content)
            wrapper = self._directory / "footprint.kicad_pcb"
            wrapper.write_text(
                f"(kicad_pcb (version {version[1] if version else 20171130})"
                f' (generator "kbplacer-tests") {content})',
                encoding="utf-8",
            )
            self.open(wrapper)
            (footprint,) = self.board.get_footprints()
            # as KiCad does, name of the file is the name of the footprint
            footprint.definition.id.library = ""
            footprint.definition.id.name = name
            self._footprints[path] = footprint
        return self._footprints[path]

    def _start(self) -> None:
        if not self._window:
            self._kicad = KiCad(
                headless=True, file_path=str(self._slot), timeout_ms=TIMEOUT_MS
            )
            self._board = self._kicad.get_board()
        else:
            import fcntl  # noqa: PLC0415, not on Windows

            # KiCad instances started at the same moment compete for the same socket,
            # wait for other test sessions
            with open(LOCK, "w", encoding="utf-8") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                self._start_gui()

    def _start_gui(self) -> None:
        from pyvirtualdisplay.display import Display  # noqa: PLC0415

        # separate configuration, with the API enabled and nothing to ask about
        config = self._directory / "config"
        version_config = config / f"{KICAD_VERSION[0]}.0"
        version_config.mkdir(parents=True, exist_ok=True)
        settings = {
            "api": {"enable_server": True, "interpreter_path": ""},
            "do_not_show_again": {
                "data_collection_prompt": True,
                "update_check_prompt": True,
            },
        }
        (version_config / "kicad_common.json").write_text(json.dumps(settings))
        for table in ["fp-lib-table", "sym-lib-table", "design-block-lib-table"]:
            content = f"({table.replace('-', '_')})"
            (version_config / table).write_text(content)

        # `DISPLAY` of this process must not change, tests start displays on their own.
        # Small window redraws faster.
        self._display = Display(
            backend="xvfb", size=(320, 240), manage_global_env=False
        )
        self._display.start()
        env = {**self._display.env(), "KICAD_CONFIG_HOME": str(config)}
        # path of the test's virtual environment breaks python inside of KiCad
        env.pop("PYTHONPATH", None)
        log = self._directory / "pcbnew.log"
        with open(log, "a", encoding="utf-8") as f:
            self._process = subprocess.Popen(
                ["pcbnew", str(self._slot)],
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=f,
                stderr=f,
            )
        deadline = time.monotonic() + START_TIMEOUT_S
        while time.monotonic() < deadline and self._process.poll() is None:
            if self._connect():
                return
            time.sleep(0.1)
        self.close()
        msg = f"pcbnew with IPC API did not start:\n{log.read_text(encoding='utf-8')}"
        raise RuntimeError(msg)

    def _connect(self) -> bool:
        """KiCad listens on `api.sock`, or on `api-PID.sock` when there is another KiCad.
        Make sure that it is the one started here and not somebody's work"""
        assert self._process is not None
        sockets = Path("/tmp/kicad")
        for name in [f"api-{self._process.pid}.sock", "api.sock"]:
            if not (sockets / name).exists():
                continue
            socket = f"ipc://{sockets / name}"
            kicad = KiCad(socket_path=socket, timeout_ms=TIMEOUT_MS)
            try:
                board = kicad.get_board()
            except (ApiError, ConnectionError):
                kicad.close()
                continue
            document = board.document
            if Path(document.project.path) == self._slot.parent:
                self._kicad, self._board = kicad, board
                self.environment = {
                    **self._display.env(),
                    "KICAD_API_SOCKET": socket,
                    "KICAD_API_TOKEN": kicad._client._kicad_token,
                }
                return True
            kicad.close()
        return False

    def close(self) -> None:
        self._active = None
        self._board = None
        if self._kicad is not None:
            self._kicad.close()
            self._kicad = None
        if self._process is not None:
            self._process.kill()
            self._process.wait()
            self._process = None
        if self._display is not None:
            self._display.stop()
            self._display = None


def copy_of(footprint: FootprintInstance, new_id: str) -> FootprintInstance:
    # the wrapper reads pads from the proto only when it is created
    proto = type(footprint.proto)()
    proto.CopyFrom(footprint.proto)
    proto.id.value = new_id
    return FootprintInstance(proto)
