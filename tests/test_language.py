# SPDX-FileCopyrightText: 2026 adamws <adamws@users.noreply.github.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

import json
import subprocess
import sys
from pathlib import Path

import pytest

from kbplacer.language import read_language

ROOT = Path(__file__).parents[1]
KICAD_TRANSLATIONS = Path("/usr/share/kicad/internat")


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        ({"system": {"language": "Polski"}}, "pl"),
        ({"system": {"language": "Português (Brasil)"}}, "pt_BR"),
        ({"system": {"language": "Default"}}, None),
        ({"system": {}}, None),
        (None, None),
    ],
)
def test_read_language(tmp_path, content, expected) -> None:
    settings = tmp_path / "kicad_common.json"
    if content is not None:
        settings.write_text(json.dumps(content), encoding="utf-8")
    assert read_language(settings) == expected


@pytest.mark.skipif(not KICAD_TRANSLATIONS.is_dir(), reason="Needs KiCad translations")
@pytest.mark.parametrize("language", ["de", "fr", "pt_BR", "zh_CN", "zh_TW"])
def test_language_of_kicad(language) -> None:
    if not (KICAD_TRANSLATIONS / language).is_dir():
        pytest.skip("KiCad does not have it")
    # in a new process, it changes the global state of wxWidgets
    script = (
        "import wx\n"
        "from kbplacer.language import *\n"
        "app = wx.AppConsole()\n"
        "print(get_current_kicad_language())\n"
        f"load_kicad_translations('/usr/bin/kicad-cli', '{language}')\n"
        "print(get_current_kicad_language())\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    before, after = result.stdout.split()
    assert before == "en"
    assert after in (language, f"{language}_{language.upper()}")
