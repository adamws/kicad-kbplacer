# SPDX-FileCopyrightText: 2026 adamws <adamws@users.noreply.github.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Tests of `kbplacer.backend`: geometry of footprints is the same as in KiCad 10.

On KiCad >= 11 it is computed by kbplacer. The reference comes from `pcbnew` of KiCad 10,
to get it again run this on KiCad 10:

    python -m tests.test_backend
"""

from __future__ import annotations

import json
import os
import random
from pathlib import Path
from typing import Any, Dict, List

import pytest

from kbplacer import backend
from kbplacer.geometry import hit_test
from kbplacer.kicad_version import KICAD_VERSION

DATA = Path(__file__).parent / "data"
LIBRARY = DATA / "footprints/tests.pretty"
REFERENCE = DATA / "footprint-geometry.json"
NAMES = sorted(p.stem for p in LIBRARY.glob("*.kicad_mod"))
MM = 1_000_000

# (angle, flipped)
PLACEMENTS = [(0, False), (90, True), (33.3, False), (45, True)]


def describe(name: str, directory: str) -> List[Dict[str, Any]]:
    rng = random.Random(name)

    def _random_point(limit: int) -> Any:
        return backend.Vector(rng.randint(-limit, limit), rng.randint(-limit, limit))

    board = backend.create_board(f"{directory}/{name}.kicad_pcb")
    result = []
    for i, (angle, flipped) in enumerate(PLACEMENTS):
        footprint = backend.load_footprint(str(LIBRARY), name, "tests")
        assert footprint
        backend.set_reference(footprint, f"X{i}")
        backend.add_item(board, footprint)
        backend.set_position(footprint, _random_point(100 * MM))
        if flipped:
            backend.flip(footprint)
        if angle:
            backend.rotate(footprint, _random_point(100 * MM), angle)
        pads = []
        for pad in backend.get_pads(footprint):
            position, shape = backend.get_position(pad), backend.pad_shape(pad)
            points = [position + _random_point(MM * 3 // 2) for _ in range(30)]
            hits = [hit_test(shape, (int(p.x), int(p.y))) for p in points]
            orientation = round(backend.get_pad_orientation(pad), 6) % 360
            pads.append(
                {
                    "number": backend.get_pad_number(pad),
                    "position": [int(position.x), int(position.y)],
                    "orientation": orientation,
                    "hits": "".join(str(int(h)) for h in hits),
                }
            )
        hull = sorted(
            [int(x), int(y)] for x, y in backend.footprint_hull_points(footprint)
        )
        result.append({"hull": hull, "pads": pads})
    return result


@pytest.mark.skipif(KICAD_VERSION < (10,), reason="Older KiCads round differently")
@pytest.mark.parametrize("name", NAMES)
def test_footprint_geometry(name, tmpdir) -> None:
    reference = json.loads(REFERENCE.read_text(encoding="utf-8"))[name]
    results = describe(name, str(tmpdir))
    assert len(results) == len(reference)
    for result, expected in zip(results, reference):
        assert result["pads"] == expected["pads"]
        # KiCad approximates the margin around texts
        tolerance = 2000 if KICAD_VERSION >= (11,) else 0
        for a, b in ((result, expected), (expected, result)):
            for x, y in a["hull"]:
                distance = min(max(abs(x - p), abs(y - q)) for p, q in b["hull"])
                assert distance <= tolerance


if __name__ == "__main__":
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        data = {name: describe(name, tmp) for name in NAMES}
    text = json.dumps(data, separators=(",", ":")).replace('{"hull"', '\n{"hull"')
    REFERENCE.write_text(text + os.linesep, encoding="utf-8")
