# SPDX-FileCopyrightText: 2026 adamws <adamws@users.noreply.github.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

from __future__ import annotations

import pytest

from kbplacer.backend import KICAD_VERSION, _kicad_cli_version, _parse_version

# version detection must work on nightly, which has no `pcbnew`
pytestmark = pytest.mark.no_ignore_nightly


@pytest.mark.parametrize(
    "version,expected",
    [
        ("10.0.6", (10, 0, 6)),
        ("6.0.11+dfsg-1", (6, 0, 11)),
        ("10.99.0\n", (10, 99, 0)),
        ("10.99.0-1234-g0123abcd", (10, 99, 0)),
        ("", ()),
        ("unknown", ()),
    ],
)
def test_parse_version(version, expected) -> None:
    assert _parse_version(version) == expected


def test_kicad_cli_version_matches_backend_version() -> None:
    # `kicad-cli` is the version source when there is no `pcbnew` (KiCad >= 11)
    cli_version = _parse_version(_kicad_cli_version())
    if not cli_version:
        pytest.skip("`kicad-cli` not on PATH (KiCad 6, or not installed system-wide)")
    assert cli_version == KICAD_VERSION
