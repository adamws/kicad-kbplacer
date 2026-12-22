# SPDX-FileCopyrightText: 2026 adamws <adamws@users.noreply.github.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""The only way kbplacer talks to KiCad, see "Target architecture" in
`docs/ipc-migration-plan.md`. `swig` is the only module importing `pcbnew`,
the future `ipc` the only one importing `kipy`.
"""

from __future__ import annotations

import logging
import re
import subprocess
from typing import Tuple

logger = logging.getLogger(__name__)


def _kicad_cli_version() -> str:
    try:
        result = subprocess.run(
            ["kicad-cli", "version"], capture_output=True, text=True, check=False
        )
    except OSError:
        return ""
    return result.stdout


def _version_string() -> str:
    try:
        from . import swig
    except ImportError:
        # KiCad without SWIG bindings (nightly, >= 11), no server is running yet
        return _kicad_cli_version()
    return swig.version()


def _parse_version(version: str) -> Tuple[int, ...]:
    match = re.search(r"(\d+)\.(\d+)\.(\d+)", version)
    return tuple(map(int, match.groups())) if match else ()


KICAD_VERSION = _parse_version(_version_string())
if KICAD_VERSION == ():
    logger.warning("Could not determine KiCad version")
