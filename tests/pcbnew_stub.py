# SPDX-FileCopyrightText: 2026 adamws <adamws@users.noreply.github.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Stand-in for the SWIG `pcbnew` module on KiCad 11, which does not have it.

Most kbplacer modules import `pcbnew` until they are migrated to the IPC API, without it
tests could not even be collected. Importing them works with this one, but a test ends as
an expected failure as soon as kbplacer uses anything from it. Everything before that is
tested, and tests start to pass on their own when the code which they run is migrated.

To be removed together with the last `import pcbnew`.
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import ModuleType
from typing import Any, NoReturn

import pytest

from .kicad_version import KICAD_VERSION

REASON = "not migrated to IPC API"
ROOT = Path(__file__).parents[1]


def not_migrated(what: str) -> NoReturn:
    # it is not an `Exception`, so `except` in the tested code and `pytest.raises` in tests
    # do not catch it
    raise pytest.xfail.Exception(f"{REASON}: {what}")


def not_migrated_symbol(name: str) -> NoReturn:
    """Blame the closest caller which is not in tests"""
    frame = sys._getframe(1)
    while frame.f_back and Path(frame.f_code.co_filename) == Path(__file__):
        frame = frame.f_back
    caller = Path(frame.f_code.co_filename)
    where = caller.relative_to(ROOT) if ROOT in caller.parents else caller.name
    not_migrated(f"{where} (pcbnew.{name})")


class _Placeholder(type):
    """Class or constant which modules use when they are imported, for example as base
    class or default value of an argument"""

    def __call__(cls, *_args: Any, **_kwargs: Any) -> NoReturn:
        not_migrated_symbol(cls.__name__)

    def __eq__(cls, other: object) -> bool:
        # when modules are imported it is `typing`, later a use of a constant
        if PcbnewStub.importing or isinstance(other, _Placeholder):
            return cls is other
        not_migrated_symbol(cls.__name__)

    __hash__ = type.__hash__


class PcbnewStub(ModuleType):
    # set when tests are collected, using anything is an error since then
    importing = True

    def __init__(self) -> None:
        super().__init__("pcbnew", __doc__)
        self._placeholders: dict = {}

        # kbplacer needs it when it is imported
        version = ".".join(map(str, KICAD_VERSION))
        self.Version = lambda: version

        # these are replaced with mocks by tests, so they must exist
        def _function(name: str) -> Any:
            return lambda *_args, **_kwargs: not_migrated_symbol(name)

        self.Refresh = _function("Refresh")
        self.SaveBoard = _function("SaveBoard")

    def __getattr__(self, name: str) -> Any:
        if name.startswith("__") or name == "SwigPyIterator":
            # the latter is patched by kbplacer if there is any
            raise AttributeError(name)
        if not self.importing:
            not_migrated_symbol(name)
        if name not in self._placeholders:
            self._placeholders[name] = _Placeholder(name, (), {})
        return self._placeholders[name]


def install() -> PcbnewStub:
    stub = PcbnewStub()
    sys.modules["pcbnew"] = stub
    return stub
