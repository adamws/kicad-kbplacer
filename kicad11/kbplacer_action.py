# SPDX-FileCopyrightText: 2026 adamws <adamws@users.noreply.github.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Started by KiCad >= 11. In the installed plugin it is inside of the `kbplacer` package,
whose directory has a different name (older KiCads import the package by that name)"""

import sys
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path


def load_package(directory: Path) -> None:
    spec = spec_from_file_location(
        "kbplacer",
        directory / "__init__.py",
        submodule_search_locations=[str(directory)],
    )
    assert spec and spec.loader
    package = module_from_spec(spec)
    sys.modules["kbplacer"] = package
    spec.loader.exec_module(package)


if __name__ == "__main__":
    # directory of this file, modules must be imported only as a part of the package
    del sys.path[0]
    load_package(Path(__file__).resolve().parent)

    from kbplacer.ipc_plugin_action import main

    main()
