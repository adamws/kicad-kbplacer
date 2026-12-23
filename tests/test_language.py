# SPDX-FileCopyrightText: 2026 adamws <adamws@users.noreply.github.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

from kbplacer.language import KICAD_LANGUAGES, read_language

ROOT = Path(__file__).parents[1]
PO_FILES = ROOT / "translation/pofiles"
KICAD_TRANSLATIONS = Path("/usr/share/kicad/internat")


def installed_languages():
    lines = (PO_FILES / "LINGUAS_INSTALL").read_text().splitlines()
    return [i for i in lines if i and not i.startswith("#")]


def test_installed_languages_can_be_selected() -> None:
    installed = {i.lower() for i in installed_languages()}
    assert installed == {i.lower() for i in KICAD_LANGUAGES.values()}


@pytest.mark.parametrize("language", installed_languages())
def test_translations_have_the_same_fields(language) -> None:
    def _text(lines: str) -> str:
        return "".join(re.findall(r'"(.*)"', lines))

    content = (PO_FILES / f"{language}.po").read_text(encoding="utf-8")
    # the first one is a header
    for entry in content.strip().split("\n\n")[1:]:
        source, translation = map(_text, entry.split("\nmsgstr "))
        assert translation, source
        fields = [sorted(re.findall(r"{\w*}", i)) for i in (source, translation)]
        assert fields[0] == fields[1], source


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
