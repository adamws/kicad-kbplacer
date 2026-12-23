# SPDX-FileCopyrightText: 2026 adamws <adamws@users.noreply.github.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Translations of the plugin, in the language which KiCad uses.

Most of the phrases used in this plugin are already in use in KiCad. It means that we get
translations for free using `wx.GetTranslation`. The remaining are translated with own
files, from `translation/pofiles`.
"""

from __future__ import annotations

import gettext
import json
import logging
import os
from pathlib import Path
from typing import Callable, Optional

import wx

logger = logging.getLogger(__name__)

KICAD_DOMAIN = "kicad"

# How KiCad calls languages in its settings, with names of directories with translations.
# Must have all from translation/pofiles/LINGUAS_INSTALL
KICAD_LANGUAGES = {
    "العربية": "ar",
    "Български": "bg",
    "Català": "ca",
    "Čeština": "cs",
    "Dansk": "da",
    "Deutsch": "de",
    "Ελληνικά": "el",
    "English": "en",
    "Español": "es",
    "Español (Latinoamericano)": "es_MX",
    "Eesti": "et",
    "Suomi": "fi",
    "Français": "fr",
    "Magyar": "hu",
    "Bahasa Indonesia": "id",
    "Italiano": "it",
    "日本語": "ja",
    "ქართული": "ka",
    "한국어": "ko",
    "Lietuvių": "lt",
    "Latviešu": "lv",
    "Nederlands": "nl",
    "Norsk Bokmål": "no",
    "Polski": "pl",
    "Português": "pt",
    "Português (Brasil)": "pt_BR",
    "Română": "ro",
    "Русский": "ru",
    "Slovenčina": "sk",
    "Slovenščina": "sl",
    "Српски": "sr",
    "Svenska": "sv",
    "தமிழ்": "ta",
    "ภาษาไทย": "th",
    "Türkçe": "tr",
    "Українська": "uk",
    "Tiếng Việt": "vi",
    "简体中文": "zh_CN",
    "繁體中文": "zh_TW",
}


def get_current_kicad_language() -> str:
    """From the header of the translation file loaded by KiCad, there is no file when it is
    in English. May have a region, like `fr_FR`."""
    translations = wx.Translations.Get()
    if not translations:
        return "en"
    return translations.GetHeaderValue("Language", KICAD_DOMAIN) or "en"


def get_plugin_translator(lang: str = "en") -> Callable[[str], str]:
    localedir = os.path.join(os.path.dirname(__file__), "locale")
    # when there is nothing for the region it looks for the language without it
    trans = gettext.translation(
        "kbplacer", localedir=localedir, languages=(lang,), fallback=True
    )
    return trans.gettext


def read_language(settings_file: Path) -> Optional[str]:
    """Selected in KiCad's settings, None when it is the one of the system or unknown"""
    try:
        settings = json.loads(settings_file.read_text(encoding="utf-8"))
        return KICAD_LANGUAGES.get(settings["system"]["language"])
    except (OSError, ValueError, KeyError) as e:
        logger.info(f"Could not read language from {settings_file}: {e!r}")
        return None


def load_kicad_translations(kicad_cli: str, language: Optional[str]) -> None:
    """Do what KiCad does when it starts, for a process where it is not loaded"""
    root = Path(kicad_cli).parent.parent
    for directory in ["share/kicad/internat", "SharedSupport/internat"]:
        if (root / directory).is_dir():
            wx.FileTranslationsLoader.AddCatalogLookupPathPrefix(str(root / directory))
    translations = wx.Translations()
    if language:
        translations.SetLanguage(language)
    wx.Translations.Set(translations)
    translations.AddStdCatalog()
    translations.AddCatalog(KICAD_DOMAIN)
