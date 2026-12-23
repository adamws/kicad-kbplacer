# SPDX-FileCopyrightText: 2026 adamws <adamws@users.noreply.github.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Version of the tested KiCad, also when it has no `pcbnew` module (KiCad >= 11)"""

import re
import subprocess
from typing import Tuple

try:
    from pcbnew import Version as _version_string
except ImportError:

    def _version_string() -> str:
        command = ["kicad-cli", "version"]
        return subprocess.run(
            command, capture_output=True, text=True, check=True
        ).stdout


_match = re.search(r"(\d+)\.(\d+)\.(\d+)", _version_string())
KICAD_VERSION: Tuple[int, ...] = tuple(map(int, _match.groups())) if _match else ()
