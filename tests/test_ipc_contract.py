# SPDX-FileCopyrightText: 2026 adamws <adamws@users.noreply.github.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Contract tests for the kipy / IPC API behaviour kbplacer's IPC backend relies on.

See "IPC write model" in `docs/ipc-migration-plan.md`. These pin down current
upstream behaviour, so a failure here means KiCad or kicad-python changed and the write
model has to be revisited. Ported from `tools/ipc_spike/probe_batching.py`.
"""

import logging
import shutil
import subprocess
import uuid
from contextlib import contextmanager
from pathlib import Path

import pytest

from .board_snapshot import snapshot_board

try:
    from kipy import KiCad
    from kipy.board_types import BoardLayer, Net, Track, Via
    from kipy.errors import ApiError
    from kipy.geometry import Angle, Vector2
    from kipy.kicad import find_kicad_cli
    from kipy.proto.board import board_commands_pb2
    from kipy.proto.board.board_commands_pb2 import BoardFlipDirection
    from kipy.proto.common.commands import editor_commands_pb2
    from kipy.proto.common.types import DocumentType
    from kipy.util import pack_any
except ImportError:
    pytest.skip("skipping tests due to missing kipy package", allow_module_level=True)


def _has_api_server() -> bool:
    try:
        cli = find_kicad_cli(None)
        result = subprocess.run(
            [cli, "api-server", "--help"], capture_output=True, check=False
        )
    except Exception:
        return False
    return result.returncode == 0


pytestmark = [
    pytest.mark.ipc,
    pytest.mark.no_ignore_nightly,
    pytest.mark.skipif(
        not _has_api_server(), reason="headless `kicad-cli api-server` not available"
    ),
]

logger = logging.getLogger(__name__)

EXAMPLES = Path(__file__).parents[1] / "examples"
TOP_BOTTOM = BoardFlipDirection.BFD_TOP_BOTTOM
DY = 40_000_000

FOOTPRINTS = Path(__file__).parent / "data/footprints/tests.pretty"
TOP_BOTTOM = BoardFlipDirection.BFD_TOP_BOTTOM
DY = 40_000_000

# kbplacer's SWIG transforms of SW1 in examples/2x2 on KiCad 10.0.6, numbered pads
# (tools/ipc_spike/swig_reference.kicad-10.0.6.json)
SWIG_BACK_SW1 = {
    "1": (-3810000, -17610000),
    "2": (2540000, -15070000),
}
SWIG_ROTATE90_SW1 = {
    "1": (-2540000, -16340000),
    "2": (-5080000, -22690000),
}


def start_server(pcb=None):
    return KiCad(headless=True, file_path=str(pcb) if pcb else None, timeout_ms=20000)


@pytest.fixture
def ipc_board(tmpdir):
    """Headless server with a fresh copy of examples/2x2; one project per server"""

    @contextmanager
    def _start(name="2x2"):
        root = Path(tmpdir)
        shutil.copytree(
            EXAMPLES / "examples.pretty", root / "examples.pretty", dirs_exist_ok=True
        )
        project = root / name
        project.mkdir()
        for f in ["keyboard-before.kicad_pcb", "fp-lib-table"]:
            shutil.copy(EXAMPLES / "2x2" / f, project / f)
        pcb = project / "keyboard-before.kicad_pcb"
        with start_server(pcb) as kicad:
            yield kicad, kicad.get_board()

    return _start


class RequestCounter:
    """Counts IPC requests sent by `kicad` (each command is one request, W1)"""

    def __init__(self, kicad) -> None:
        self.total = 0
        send = kicad._client.send

        def _counting(*args, **kwargs):
            self.total += 1
            return send(*args, **kwargs)

        kicad._client.send = _counting

    @contextmanager
    def measure(self):
        result = {"requests": 0}
        start = self.total
        yield result
        result["requests"] = self.total - start


def board_path(board) -> Path:
    doc = board.document
    return Path(doc.project.path) / doc.board_filename


def footprints(board):
    return {f.reference_field.text.value: f for f in board.get_footprints()}


def numbered_pads(fp):
    return {
        p.number: (p.position.x, p.position.y) for p in fp.definition.pads if p.number
    }


def all_pads(fp):
    """Sorted multiset; keying by number would collapse the unnumbered NPTH holes"""
    return sorted((p.number, p.position.x, p.position.y) for p in fp.definition.pads)


def shifted(pads, dy=DY, dx=0):
    return sorted((n, x + dx, y + dy) for n, x, y in pads)


def track(x0, y0, x1, y1, net=""):
    t = Track()
    t.start = Vector2.from_xy_mm(x0, y0)
    t.end = Vector2.from_xy_mm(x1, y1)
    t.width = 200_000
    t.layer = BoardLayer.BL_B_Cu
    if net:
        t.net = Net(name=net)
    return t


def flipped_sw1_pads(board):
    """SW1 pads after a top-bottom flip, read back from the server (rolled back)"""
    commit = board.begin_commit()
    board.flip_items([footprints(board)["SW1"]], TOP_BOTTOM)
    pads = all_pads(footprints(board)["SW1"])
    board.drop_commit(commit)
    return pads


def copy_of(fp, dy=0):
    fp.proto.ClearField("id")
    fp.reference_field.text.value = "SW9"
    fp.position = Vector2.from_xy(fp.position.x, fp.position.y + dy)
    return fp


def status_names(results):
    return [editor_commands_pb2.ItemStatusCode.Name(r.status.code) for r in results]


def raw_flip(kicad, board, ids):
    """FlipItems with per-item status, kipy's `flip_items` silently skips failures"""
    cmd = board_commands_pb2.FlipItems()
    cmd.header.document.CopyFrom(board.document)
    cmd.direction = TOP_BOTTOM
    cmd.items.extend(ids)
    resp = kicad._client.send(cmd, board_commands_pb2.FlipItemsResponse)
    return status_names(resp.flipped_items)


def raw_update(kicad, board, items):
    """UpdateItems with per-item status, kipy's `update_items` discards them"""
    cmd = editor_commands_pb2.UpdateItems()
    cmd.header.document.CopyFrom(board.document)
    cmd.items.extend([pack_any(i.proto) for i in items])
    resp = kicad._client.send(cmd, editor_commands_pb2.UpdateItemsResponse)
    return status_names(resp.updated_items)


def raw_create(kicad, board, items):
    """CreateItems with per-item status, kipy's `create_items` discards them"""
    cmd = editor_commands_pb2.CreateItems()
    cmd.header.document.CopyFrom(board.document)
    cmd.items.extend([pack_any(i.proto) for i in items])
    resp = kicad._client.send(cmd, editor_commands_pb2.CreateItemsResponse)
    return status_names(resp.created_items)


def test_flip_top_bottom_matches_swig_set_side(ipc_board) -> None:
    # reference for every flip test below
    with ipc_board() as (_, board):
        board.flip_items([footprints(board)["SW1"]], TOP_BOTTOM)
        sw1 = footprints(board)["SW1"]
        assert BoardLayer.Name(sw1.layer) == "BL_B_Cu"
        assert sw1.orientation.degrees == 0
        assert {n: (x, y) for n, x, y in all_pads(sw1) if n} == SWIG_BACK_SW1


def test_move_carries_pads(ipc_board) -> None:
    # headless counterpart of `test_ipc.py::test_footprint_move` (xfail since KiCad 9.0.2)
    with ipc_board() as (_, board):
        sw1 = footprints(board)["SW1"]
        original = all_pads(sw1)
        x, y = sw1.position.x, sw1.position.y
        # kipy units are nm
        sw1.position = sw1.position + Vector2.from_xy_mm(5, 3)
        board.update_items(sw1)
        board.save()

        sw1 = footprints(board)["SW1"]
        assert (sw1.position.x, sw1.position.y) == (x + 5_000_000, y + 3_000_000)
        assert all_pads(sw1) == shifted(original, dy=3_000_000, dx=5_000_000)

    saved = {f["reference"]: f for f in snapshot_board(board_path(board))["footprints"]}
    assert saved["SW1"]["position"] == [x + 5_000_000, y + 3_000_000]
    assert sorted((n, px, py) for n, px, py, _ in saved["SW1"]["pads"]) == shifted(
        original, dy=3_000_000, dx=5_000_000
    )


def test_rotate_matches_swig(ipc_board) -> None:
    # positive angle is counter-clockwise on screen, as with kbplacer's `set_rotation`
    with ipc_board() as (_, board):
        sw1 = footprints(board)["SW1"]
        sw1.orientation = Angle.from_degrees(90)
        board.update_items(sw1)

        sw1 = footprints(board)["SW1"]
        assert sw1.orientation.degrees == 90
        assert numbered_pads(sw1) == SWIG_ROTATE90_SW1


def test_flip_default_direction_differs_from_swig_set_side(ipc_board) -> None:
    # W4: kipy's default is BFD_LEFT_RIGHT, kbplacer must pass BFD_TOP_BOTTOM
    with ipc_board() as (_, board):
        board.flip_items([footprints(board)["SW1"]])
        sw1 = footprints(board)["SW1"]
        assert BoardLayer.Name(sw1.layer) == "BL_B_Cu"
        assert sw1.orientation.degrees == 180
        assert numbered_pads(sw1) != SWIG_BACK_SW1


def test_layer_setter_does_not_flip_pads(ipc_board) -> None:
    # W4: flip can't be expressed as an update
    with ipc_board() as (_, board):
        sw1 = footprints(board)["SW1"]
        original = all_pads(sw1)
        sw1.layer = BoardLayer.BL_B_Cu
        board.update_items(sw1)

        sw1 = footprints(board)["SW1"]
        assert BoardLayer.Name(sw1.layer) == "BL_B_Cu"
        assert all_pads(sw1) == original


def test_net_of_new_track_is_created(ipc_board) -> None:
    with ipc_board() as (_, board):
        board.create_items([track(10, 10, 20, 10, "KBPLACER_NEW_NET")])
        assert "KBPLACER_NEW_NET" in {n.name for n in board.get_nets()}
        assert [t.net.name for t in board.get_tracks()] == ["KBPLACER_NEW_NET"]


def test_pad_nets_set_by_footprint_update(ipc_board) -> None:
    # W3: one footprint update carries pad nets, missing nets are created
    with ipc_board() as (_, board):
        changed = []
        for ref in ["SW1", "SW2", "SW3", "SW4"]:
            fp = footprints(board)[ref]
            for pad in fp.definition.pads:
                if pad.number == "1":
                    pad.net = Net(name=f"NEW_{ref}")
            changed.append(fp)
        board.update_items(changed)

        sw4 = footprints(board)["SW4"]
        assert {p.number: p.net.name for p in sw4.definition.pads if p.number} == {
            "1": "NEW_SW4",
            "2": "N$4",
        }
        assert sorted(
            n.name for n in board.get_nets() if n.name.startswith("NEW_")
        ) == [
            "NEW_SW1",
            "NEW_SW2",
            "NEW_SW3",
            "NEW_SW4",
        ]


# W5: UpdateItems replaces the whole item, updates must come from post-flip re-read


def test_update_from_stale_object_reverts_flip(ipc_board) -> None:
    with ipc_board() as (_, board):
        stale = footprints(board)["SW1"]
        original = all_pads(stale)
        board.flip_items([footprints(board)["SW1"]], TOP_BOTTOM)

        stale.position = Vector2.from_xy(stale.position.x, stale.position.y + DY)
        board.update_items(stale)

        sw1 = footprints(board)["SW1"]
        assert BoardLayer.Name(sw1.layer) == "BL_F_Cu"
        assert all_pads(sw1) == shifted(original)


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="kipy `flip_items` refreshes passed objects with pre-flip pad positions; "
    "updating such object moves footprint but not its pads. "
    "If this passes, upstream fixed it and the W5 re-read can be dropped",
)
def test_flip_items_refreshes_passed_object(ipc_board) -> None:
    with ipc_board() as (_, board):
        sw1 = footprints(board)["SW1"]
        board.flip_items([sw1], TOP_BOTTOM)
        assert all_pads(sw1) == all_pads(footprints(board)["SW1"])


@pytest.mark.parametrize("in_commit", [False, True])
def test_update_after_flip_from_reread(ipc_board, in_commit) -> None:
    with ipc_board() as (_, board):
        commit = board.begin_commit() if in_commit else None
        board.flip_items([footprints(board)["SW1"]], TOP_BOTTOM)
        # flips are visible to reads inside an open commit (W7)
        sw1 = footprints(board)["SW1"]
        expected = shifted(all_pads(sw1))

        sw1.position = Vector2.from_xy(sw1.position.x, sw1.position.y + DY)
        board.update_items(sw1)
        if commit:
            board.push_commit(commit, "kbplacer")

        sw1 = footprints(board)["SW1"]
        assert BoardLayer.Name(sw1.layer) == "BL_B_Cu"
        assert all_pads(sw1) == expected


# W11: new back-side footprints have to be created in their final state


def test_flip_and_update_of_item_created_in_same_commit_fail(ipc_board) -> None:
    with ipc_board() as (kicad, board):
        original = all_pads(footprints(board)["SW1"])
        commit = board.begin_commit()
        created = board.create_items([copy_of(footprints(board)["SW1"])])[0]

        assert raw_flip(kicad, board, [created.id]) == ["ISC_NONEXISTENT"]
        created.position = Vector2.from_xy(created.position.x, created.position.y + DY)
        assert raw_update(kicad, board, [created]) == ["ISC_NONEXISTENT"]
        board.push_commit(commit, "kbplacer")

        sw9 = footprints(board)["SW9"]
        assert BoardLayer.Name(sw9.layer) == "BL_F_Cu"
        assert all_pads(sw9) == original


def test_create_already_flipped_copy(ipc_board) -> None:
    with ipc_board() as (_, board):
        expected = shifted(flipped_sw1_pads(board))
        # kbplacer would flip the source on the auxiliary server instead
        commit = board.begin_commit()
        board.flip_items([footprints(board)["SW1"]], TOP_BOTTOM)
        source = footprints(board)["SW1"]  # re-read, see W5
        board.drop_commit(commit)
        target_y = source.position.y + DY

        commit = board.begin_commit()
        board.create_items([copy_of(source, DY)])
        board.push_commit(commit, "kbplacer")

        sw9 = footprints(board)["SW9"]
        assert BoardLayer.Name(sw9.layer) == "BL_B_Cu"
        assert sw9.position.y == target_y
        assert all_pads(sw9) == expected


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="kipy `flip_items` refreshes passed objects with pre-flip pad positions, "
    "a copy created from such object gets pads mirrored at the old position",
)
def test_create_copy_of_flip_refreshed_object(ipc_board) -> None:
    with ipc_board() as (_, board):
        expected = shifted(flipped_sw1_pads(board))
        commit = board.begin_commit()
        source = footprints(board)["SW1"]
        board.flip_items([source], TOP_BOTTOM)
        board.drop_commit(commit)

        board.create_items([copy_of(source, DY)])

        assert all_pads(footprints(board)["SW9"]) == expected


def test_create_then_flip_in_second_commit(ipc_board) -> None:
    # works, but costs two undo steps in the GUI
    with ipc_board() as (kicad, board):
        expected = shifted(flipped_sw1_pads(board))
        commit = board.begin_commit()
        created = board.create_items([copy_of(footprints(board)["SW1"], DY)])[0]
        board.push_commit(commit, "kbplacer: create")

        commit = board.begin_commit()
        assert raw_flip(kicad, board, [created.id]) == ["ISC_OK"]
        board.push_commit(commit, "kbplacer: flip")

        sw9 = footprints(board)["SW9"]
        assert BoardLayer.Name(sw9.layer) == "BL_B_Cu"
        assert all_pads(sw9) == expected


# W1, W2, W9, W10: one request per command type, whatever the item count


def test_bulk_move_and_rotate_in_one_request(ipc_board) -> None:
    with ipc_board() as (kicad, board):
        counter = RequestCounter(kicad)
        fps = footprints(board)
        before = {ref: all_pads(fp) for ref, fp in fps.items()}
        for i, fp in enumerate(fps.values()):
            fp.position = Vector2.from_xy_mm(20 * i, 10)
            fp.orientation = Angle.from_degrees(30 * i)
        with counter.measure() as m:
            board.update_items(list(fps.values()))
        assert m["requests"] == 1

        def pad_distances(pads):
            return sorted(
                round(((x0 - x1) ** 2 + (y0 - y1) ** 2) ** 0.5)
                for i, (_, x0, y0) in enumerate(pads)
                for _, x1, y1 in pads[i + 1 :]
            )

        for ref, fp in footprints(board).items():
            assert (fp.position.x, fp.position.y) == (
                fps[ref].position.x,
                fps[ref].position.y,
            )
            assert fp.orientation.degrees == pytest.approx(fps[ref].orientation.degrees)
            # pads follow rigidly
            got, expected = pad_distances(all_pads(fp)), pad_distances(before[ref])
            assert max(abs(a - b) for a, b in zip(got, expected)) <= 2


def test_mixed_type_batches(ipc_board) -> None:
    with ipc_board() as (kicad, board):
        counter = RequestCounter(kicad)
        via = Via()
        via.position = Vector2.from_xy_mm(5, 5)
        via.net = Net(name="ROW0")
        items = [copy_of(footprints(board)["SW1"]), track(0, 0, 5, 5, "ROW0"), via]

        with counter.measure() as create:
            created = board.create_items(items)
        assert [type(c).__name__ for c in created] == [
            "FootprintInstance",
            "Track",
            "Via",
        ]

        fp, tr = created[0], created[1]
        fp.position = Vector2.from_xy_mm(40, 40)
        tr.end = Vector2.from_xy_mm(7, 7)
        with counter.measure() as update:
            board.update_items([fp, tr])
        assert footprints(board)["SW9"].position.x == 40_000_000
        assert board.get_tracks()[0].end.x == 7_000_000

        with counter.measure() as remove:
            board.remove_items(created)
        assert (create["requests"], update["requests"], remove["requests"]) == (1, 1, 1)
        assert board.get_tracks() == []
        assert len(board.get_footprints()) == 8


def test_bulk_flip_in_one_request(ipc_board) -> None:
    with ipc_board() as (kicad, board):
        counter = RequestCounter(kicad)
        switches = [fp for ref, fp in footprints(board).items() if ref.startswith("SW")]
        with counter.measure() as m:
            board.flip_items(switches, TOP_BOTTOM)
        assert m["requests"] == 1
        layers = {
            BoardLayer.Name(fp.layer)
            for ref, fp in footprints(board).items()
            if ref.startswith("SW")
        }
        assert layers == {"BL_B_Cu"}


def test_large_create_in_one_request(ipc_board) -> None:
    with ipc_board() as (kicad, board):
        counter = RequestCounter(kicad)
        with counter.measure() as m:
            created = board.create_items(
                [track(0, i * 0.01, 1, i * 0.01) for i in range(5000)]
            )
        assert m["requests"] == 1
        assert len(created) == 5000


def test_kbplacer_like_run_request_count(ipc_board) -> None:
    # the fixed sequence of "IPC write model" in docs/ipc-migration-plan.md
    with ipc_board() as (kicad, board):
        counter = RequestCounter(kicad)
        with counter.measure() as m:
            # snapshot
            fps = footprints(board)
            board.get_tracks()
            board.get_nets()
            # apply
            commit = board.begin_commit()
            diodes = [fp for ref, fp in fps.items() if ref.startswith("D")]
            board.flip_items(diodes, TOP_BOTTOM)
            fps = footprints(board)  # re-read flipped state (W5)
            diodes = {ref: fp for ref, fp in fps.items() if ref.startswith("D")}
            flipped = {ref: all_pads(fp) for ref, fp in diodes.items()}
            for fp in diodes.values():
                fp.position = fp.position + Vector2.from_xy_mm(0, 5)
            for i, ref in enumerate(sorted(r for r in fps if r.startswith("SW"))):
                fps[ref].position = Vector2.from_xy_mm(19.05 * i, 0)
            board.update_items(list(fps.values()))
            board.create_items(
                [track(19.05 * i, 0, 19.05 * i + 5, 5, "ROW0") for i in range(4)]
            )
            board.push_commit(commit, "kbplacer")
            board.save()
        assert m["requests"] <= 10

        after = footprints(board)
        for ref, pads in flipped.items():
            assert BoardLayer.Name(after[ref].layer) == "BL_B_Cu"
            assert all_pads(after[ref]) == shifted(pads, dy=5_000_000)
        assert len(board.get_tracks()) == 4


# W6, W7, W8: commits are undo units, staged changes are invisible, no atomicity


def test_commit_visibility(ipc_board) -> None:
    with ipc_board() as (_, board):
        x0 = footprints(board)["SW1"].position.x
        commit = board.begin_commit()
        board.flip_items([footprints(board)["SW1"]], TOP_BOTTOM)
        sw1 = footprints(board)["SW1"]
        assert BoardLayer.Name(sw1.layer) == "BL_B_Cu"  # flips are visible

        sw1.position = Vector2.from_xy_mm(30, 30)
        board.update_items(sw1)
        assert footprints(board)["SW1"].position.x == x0  # updates are not
        board.create_items([track(30, 30, 35, 30, "COL0")])
        assert board.get_tracks() == []  # creates are not
        board.push_commit(commit, "kbplacer")

        sw1 = footprints(board)["SW1"]
        assert BoardLayer.Name(sw1.layer) == "BL_B_Cu"
        assert sw1.position.x == 30_000_000
        assert len(board.get_tracks()) == 1


def test_drop_commit_rolls_back_moves_creates_and_flips(ipc_board) -> None:
    with ipc_board() as (_, board):
        original = {ref: all_pads(fp) for ref, fp in footprints(board).items()}
        commit = board.begin_commit()
        board.flip_items([footprints(board)["SW1"]], TOP_BOTTOM)
        sw2 = footprints(board)["SW2"]
        sw2.position = Vector2.from_xy_mm(50, 50)
        board.update_items(sw2)
        board.create_items([track(0, 0, 1, 1)])
        board.drop_commit(commit)

        after = footprints(board)
        assert BoardLayer.Name(after["SW1"].layer) == "BL_F_Cu"
        assert after["SW1"].orientation.degrees == 0
        assert {ref: all_pads(fp) for ref, fp in after.items()} == original
        assert board.get_tracks() == []


def test_partial_failure_reports_per_item_status(ipc_board) -> None:
    with ipc_board() as (kicad, board):
        fps = footprints(board)
        good = fps["SW1"]
        good.position = Vector2.from_xy_mm(60, 60)
        bogus = fps["SW2"]
        bogus.proto.id.value = str(uuid.uuid4())
        assert raw_update(kicad, board, [good, bogus]) == ["ISC_OK", "ISC_NONEXISTENT"]
        # the good item is applied anyway
        assert footprints(board)["SW1"].position.x == 60_000_000

        existing = board.create_items([track(0, 0, 3, 3)])[0]
        duplicate = track(0, 0, 4, 4)
        duplicate.proto.id.CopyFrom(existing.id)
        statuses = raw_create(kicad, board, [track(0, 0, 2, 2), duplicate])
        assert statuses == ["ISC_OK", "ISC_EXISTING"]
        assert len(board.get_tracks()) == 2

        # kipy hides the failure: no exception, the failed item is just missing
        created = board.create_items([track(0, 0, 5, 5), duplicate])
        assert len(created) == 2
        assert len(board.get_tracks()) == 3


# Documents and footprints: auxiliary servers instead of a second open document


def test_second_document_in_one_server_is_refused(ipc_board, tmpdir) -> None:
    other = Path(tmpdir) / "other"
    other.mkdir()
    shutil.copy(
        EXAMPLES / "2x3-rotations/keyboard-before.kicad_pcb",
        other / "template.kicad_pcb",
    )
    with ipc_board() as (kicad, _):
        with pytest.raises(ApiError, match="already open"):
            kicad.open_document(
                str(other / "template.kicad_pcb"), DocumentType.DOCTYPE_PCB
            )


def test_create_document(tmpdir) -> None:
    directory = Path(tmpdir) / "new"
    directory.mkdir()
    path = directory / "new.kicad_pcb"
    with start_server() as kicad:
        kicad.create_document(str(path), DocumentType.DOCTYPE_PCB)
        board = kicad.get_board()
        board.create_items([track(0, 0, 5, 5, "ROW0")])
        board.save()
    # kbplacer's secondary boards (`save_connection_template`) must delete it
    assert sorted(p.name for p in directory.iterdir()) == [
        "new.kicad_pcb",
        "new.kicad_prl",
        "new.kicad_pro",
    ]
    # [layer, width, net, start, end]
    assert [t[2] for t in snapshot_board(path)["tracks"]] == ["ROW0"]


def test_copy_items_from_auxiliary_server(ipc_board, tmpdir) -> None:
    # connection templates and presets are read in an auxiliary server
    template = Path(tmpdir) / "template"
    template.mkdir()
    shutil.copy(
        EXAMPLES / "2x3-rotations-custom-diode-with-track/keyboard-before.kicad_pcb",
        template / "template.kicad_pcb",
    )
    with ipc_board() as (_, board), start_server(
        template / "template.kicad_pcb"
    ) as aux:
        source = aux.get_board()
        tracks = source.get_tracks()
        assert len(tracks) == 3
        sw = copy_of(footprints(source)["SW1"])
        expected = all_pads(sw)
        board.create_items([sw, *tracks])

        assert all_pads(footprints(board)["SW9"]) == expected
        assert len(board.get_tracks()) == 3


def test_footprint_from_pretty_path_via_wrapper_board(ipc_board, tmpdir) -> None:
    # `FootprintLoad(path, name)` replacement: wrap .kicad_mod in a board file
    wrapper = Path(tmpdir) / "wrapper"
    wrapper.mkdir()
    name = "SW_Cherry_MX_PCB_1.00u"
    body = (FOOTPRINTS / f"{name}.kicad_mod").read_text().strip()
    (wrapper / "wrap.kicad_pcb").write_text(
        f'(kicad_pcb (version 20240108) (generator "kbplacer")\n{body}\n)\n'
    )
    with ipc_board() as (_, board), start_server(wrapper / "wrap.kicad_pcb") as aux:
        loaded = aux.get_board().get_footprints()
        assert len(loaded) == 1
        fp = copy_of(loaded[0])
        fp.position = Vector2.from_xy_mm(60, 60)
        board.create_items([fp])
        board.save()

    saved = {f["reference"]: f for f in snapshot_board(board_path(board))["footprints"]}
    assert saved["SW9"]["position"] == [60_000_000, 60_000_000]
    assert sorted(n for n, *_ in saved["SW9"]["pads"]) == ["", "", "", "1", "2"]
    # the library nickname is lost, kbplacer has to set the lib id itself
    assert saved["SW9"]["lib_id"] == name
