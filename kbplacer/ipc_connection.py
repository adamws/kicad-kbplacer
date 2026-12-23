# SPDX-FileCopyrightText: 2026 adamws <adamws@users.noreply.github.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Connection with KiCad's window over the IPC API: finding running KiCads and watching if
the chosen one still answers.

Does not import anything what depends on the version of KiCad. It is not known until there
is a connection, see `kicad_version.py`.
"""

from __future__ import annotations

import logging
import os
import socket
import sys
import tempfile
import threading
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any, Callable, List, Optional

from .defaults import IPC_PLUGIN_SINCE

logger = logging.getLogger(__name__)

SOCKET_VARIABLE = "KICAD_API_SOCKET"
TOKEN_VARIABLE = "KICAD_API_TOKEN"
SCHEME = "ipc://"

TIMEOUT_MS = 2000
INTERVAL_S = 2.0


class ConnectionState(Enum):
    CONNECTING = "connecting"
    READY = "ready"
    NO_BOARD = "no board"
    BUSY = "busy"
    UNSUPPORTED = "unsupported"
    DISCONNECTED = "disconnected"


@dataclass(frozen=True)
class ConnectionStatus:
    address: str
    state: ConnectionState
    version: str = ""
    board_path: str = ""


def _socket_directories() -> List[Path]:
    # KiCad uses the system's temporary directory, except on macOS
    directories = [Path("/tmp/kicad")]
    if sys.platform != "darwin":
        directories.append(Path(tempfile.gettempdir()) / "kicad")
    directories.append(Path.home() / ".var/app/org.kicad.KiCad/cache/tmp/kicad")
    return list(dict.fromkeys(directories))


def _is_listening(path: Path) -> bool:
    """Files of sockets stay when KiCad crashes"""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        try:
            s.connect(str(path))
        except OSError:
            return False
    return True


def find_addresses() -> List[str]:
    """Sockets of all running KiCads. The first KiCad uses `api.sock`, next ones
    `api-PID.sock`. On Windows these are not files and only the first KiCad has it."""
    if sys.platform == "win32":
        return [default_address()]
    return [
        str(path)
        for directory in _socket_directories()
        for path in sorted(directory.glob("api*.sock"), key=lambda p: (len(p.name), p))
        if _is_listening(path)
    ]


def default_address() -> str:
    if sys.platform == "win32":
        return str(Path(tempfile.gettempdir()) / "kicad" / "api.sock")
    return str(_socket_directories()[0] / "api.sock")


def _strip_scheme(address: str) -> str:
    address = address.strip()
    return address[len(SCHEME) :] if address.startswith(SCHEME) else address


def _to_url(address: str) -> str:
    return address if "://" in address else SCHEME + address


def connect(address: str) -> Any:
    """Without token, it is accepted also by KiCad which was started later on the same
    socket"""
    from kipy import KiCad  # noqa: PLC0415

    return KiCad(_to_url(address), kicad_token="", timeout_ms=TIMEOUT_MS)


def check_connection(address: str) -> ConnectionStatus:
    """Ask KiCad about its version and the open board"""
    import pynng  # noqa: PLC0415
    from kipy.errors import ApiError, ConnectionError  # noqa: PLC0415
    from kipy.proto.common import ApiStatusCode  # noqa: PLC0415
    from kipy.proto.common.types import DocumentType  # noqa: PLC0415

    def _status(state: ConnectionState, board_path: str = "") -> ConnectionStatus:
        return ConnectionStatus(address, state, version, board_path)

    version = ""
    kicad = connect(address)
    try:
        kicad_version = kicad.get_version()
        version = f"{kicad_version.major}.{kicad_version.minor}.{kicad_version.patch}"
        if (
            kicad_version.major,
            kicad_version.minor,
            kicad_version.patch,
        ) < IPC_PLUGIN_SINCE:
            return _status(ConnectionState.UNSUPPORTED)
        documents = kicad.get_open_documents(DocumentType.DOCTYPE_PCB)
    except ApiError as e:
        if e.code in (ApiStatusCode.AS_BUSY, ApiStatusCode.AS_NOT_READY):
            return _status(ConnectionState.BUSY)
        # it does not know this request when PCB editor is closed
        return _status(ConnectionState.NO_BOARD)
    except ConnectionError as e:
        if isinstance(e.__context__, pynng.exceptions.Timeout):
            return _status(ConnectionState.BUSY)
        return _status(ConnectionState.DISCONNECTED)
    finally:
        kicad.close()

    # there is no file name when the board was never saved
    if not documents or not documents[0].board_filename:
        return _status(ConnectionState.NO_BOARD)
    board = documents[0]
    return _status(
        ConnectionState.READY, str(Path(board.project.path) / board.board_filename)
    )


class KicadConnection:
    """Chosen KiCad, watched in a thread because it can answer with a delay"""

    def __init__(self) -> None:
        address = _strip_scheme(os.environ.get(SOCKET_VARIABLE, ""))
        if not address:
            address = next(iter(find_addresses()), default_address())
        self.address = address
        self._wake_up = threading.Event()
        self._stopped = False
        self._thread: Optional[threading.Thread] = None

    def check(self) -> ConnectionStatus:
        return check_connection(self.address)

    def select(self, address: str) -> None:
        self.address = _strip_scheme(address)
        self._wake_up.set()

    def watch(self, callback: Callable[[ConnectionStatus, List[str]], None]) -> None:
        """Call `callback` with status and addresses of running KiCads, from the thread"""

        def _run() -> None:
            while not self._stopped:
                self._wake_up.clear()
                try:
                    status = self.check()
                    addresses = find_addresses()
                except Exception:
                    # must not end silently, the status would never change again
                    logger.exception("Could not check connection with KiCad")
                    status = ConnectionStatus(
                        self.address, ConnectionState.DISCONNECTED
                    )
                    addresses = []
                if not self._stopped:
                    callback(status, addresses)
                self._wake_up.wait(INTERVAL_S)

        self._thread = threading.Thread(target=_run, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stopped = True
        self._wake_up.set()
        if self._thread:
            self._thread.join()

    def use(self) -> None:
        """Make the chosen KiCad the default one of this process"""
        os.environ[SOCKET_VARIABLE] = _to_url(self.address)
        os.environ.pop(TOKEN_VARIABLE, None)
