# SPDX-FileCopyrightText: 2026 adamws <adamws@users.noreply.github.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Version of KiCad which kbplacer works with, and which of its APIs that means.

Needs neither ``pcbnew`` nor the IPC API client, so what does not touch boards
(schematics, dialog) works without them.
"""

from __future__ import annotations

import logging
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Tuple

from .defaults import IPC_SINCE

logger = logging.getLogger(__name__)


def find_kicad_cli() -> str:
    if path := shutil.which("kicad-cli"):
        return path
    if sys.platform == "darwin":
        path = "/Applications/KiCad/KiCad.app/Contents/MacOS/kicad-cli"
    elif sys.platform == "win32":
        # python bundled with KiCad is next to it
        path = str(Path(sys.executable).with_name("kicad-cli.exe"))
    else:
        path = ""
    return path if path and Path(path).is_file() else ""


def _kicad_cli_version() -> str:
    path = find_kicad_cli()
    if not path:
        return ""
    result = subprocess.run(
        [path, "version"], capture_output=True, text=True, check=False
    )
    return result.stdout


def _version_string() -> str:
    try:
        import pcbnew  # noqa: PLC0415
    except ImportError:
        return _kicad_cli_version()
    return pcbnew.Version()


def _parse_version(version: str) -> Tuple[int, ...]:
    match = re.search(r"(\d+)\.(\d+)\.(\d+)", version)
    return tuple(map(int, match.groups())) if match else ()


KICAD_VERSION_STRING = _version_string().strip()
KICAD_VERSION = _parse_version(KICAD_VERSION_STRING)
if KICAD_VERSION == ():
    logger.warning("Could not determine KiCad version")

# KiCad 10 has both APIs. SWIG is used there, unless `ipc_plugin_action.py` blocked the import
_is_pcbnew_blocked = "pcbnew" in sys.modules and sys.modules["pcbnew"] is None
USE_IPC = KICAD_VERSION >= IPC_SINCE or _is_pcbnew_blocked
