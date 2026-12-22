# SPDX-FileCopyrightText: 2025 adamws <adamws@users.noreply.github.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

from __future__ import annotations

import glob
import logging
import os
import re
import shutil
import subprocess
import textwrap
from contextlib import contextmanager
from pathlib import Path

import pcbnew
import pytest

from .board_snapshot import (
    compare_snapshots,
    save_snapshot,
    snapshot_board,
)
from .conftest import (
    KICAD_VERSION,
    add_track,
    assert_no_kicad_assertion_errors,
    filter_kiacd10_errs,
    generate_drc,
    generate_render,
    get_footprints_dir,
    pointMM,
    prepare_project_file,
    rotate,
    write_fp_lib_table,
)

logger = logging.getLogger(__name__)

PROJECT_NAME = "keyboard"

REFERENCES_DIR = Path(__file__).parent / "data/examples-references"
# KiCad 8, 9 and 10 produce identical boards. On KiCad 6/7 the board outline offsetting
# differs, so the outline is not compared there
SNAPSHOT_IGNORED = ("outline",) if KICAD_VERSION and KICAD_VERSION < (8, 0, 0) else ()


@pytest.fixture
def kbplacer_process(
    package_path,
    package_name,
    profile_args,
):
    def _process(
        route,
        diode_position,
        layout_file,
        pcb_path,
        flags: list[str] = [],
        args: dict[str, str] = {},
    ):

        kbplacer_args = [
            "python3",
        ]
        if profile_args:
            kbplacer_args += profile_args
        kbplacer_args += [
            "-m",
            package_name,
            "--pcb-file",
            pcb_path,
        ]
        if layout_file:
            kbplacer_args.append("-l")
            kbplacer_args.append(layout_file)
        if route:
            kbplacer_args.append("--route-switches-with-diodes")
            kbplacer_args.append("--route-rows-and-columns")
        if diode_position:
            kbplacer_args.append("--diode")
            kbplacer_args.append(diode_position)
        for v in flags:
            kbplacer_args.append(v)
        for k, v in args.items():
            kbplacer_args.append(k)
            kbplacer_args.append(v)
        kbplacer_args.append("--log-level")
        kbplacer_args.append("DEBUG")

        p = subprocess.Popen(
            kbplacer_args,
            cwd=package_path,
            stderr=subprocess.PIPE,
            text=True,
        )
        _, stderr = p.communicate()
        if p.returncode != 0:
            msg = "Switch placement failed"
            if stderr:
                msg += ": " + stderr
            raise Exception(msg)
        assert_no_kicad_assertion_errors(stderr or "")

    return _process


@pytest.fixture
def kbplacer_gui_process(
    package_path,
    package_name,
    tmpdir,
):
    def _process(
        pcb_path,
        gui_state_file,
    ):
        kbplacer_args = [
            "python3",
            "-m",
            f"{package_name}.kbplacer_dialog",
            "--pcb-file",
            pcb_path,
            "--run-without-dialog",
            "--initial-state-file",
            gui_state_file,
            "-o",
            tmpdir,
        ]
        p = subprocess.Popen(
            kbplacer_args,
            cwd=package_path,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            stdin=subprocess.PIPE,
            text=True,
        )
        _, stderr = p.communicate()
        if p.returncode != 0:
            msg = "Switch placement failed"
            if stderr:
                msg += ": " + stderr
            raise Exception(msg)
        assert_no_kicad_assertion_errors(stderr or "")

    return _process


def get_reference_board(
    request, example: str, tracks_variant: str, diode_variant: str, name: str = ""
) -> Path:
    # one per test function (or per parameter when given `name`): tests of one
    # example and variant may still differ in net names or footprint library nicknames
    return (
        REFERENCES_DIR
        / f"{example}/{tracks_variant}-{diode_variant}"
        / f"{name or request.node.originalname}.kicad_pcb"
    )


def assert_board_snapshot(
    request,
    tmpdir,
    pcb_path,
    example: str,
    tracks_variant: str,
    diode_variant: str,
    reference_name: str = "",
) -> None:
    """Compare the board with the reference board, exactly. Both are reduced to
    snapshots (`board_snapshot.py`) first, so only what kbplacer changes is compared"""
    actual = snapshot_board(pcb_path)
    reference = get_reference_board(
        request, example, tracks_variant, diode_variant, reference_name
    )
    save_snapshot(actual, Path(tmpdir) / f"report/{reference.stem}.snapshot.json")
    if request.config.getoption("--save-boards-as-reference") and (
        not reference.is_file()
        or compare_snapshots(snapshot_board(reference), actual) != []
    ):
        # KiCad writes new UUIDs on every save, overwrite only real changes
        reference.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(pcb_path, reference)
    assert reference.is_file(), f"Reference board '{reference}' not found"
    differences = compare_snapshots(snapshot_board(reference), actual, SNAPSHOT_IGNORED)
    # render the reference only when boards differ, otherwise it duplicates the
    # actual board in the report. References are saved by KiCad 10, older versions
    # can't load them
    if differences and KICAD_VERSION >= (10, 0, 0):
        expected_copy = Path(tmpdir) / "expected.kicad_pcb"
        shutil.copy(reference, expected_copy)
        generate_render(request, expected_copy)
    assert differences == [], "\n".join(differences)


def __get_parameters():
    examples = ["2x2", "3x2-sizes", "2x3-rotations", "1x4-rotations-90-step"]
    route_options = {"NoTracks": False, "Tracks": True}
    diode_options = {"DefaultDiode": None, "DiodeOption1": "D{} CUSTOM 0 4.5 0 BACK"}
    layout_options = {"RAW": "kle.json", "RAW_ANNOTATED": "kle-annotated.json"}
    test_params = []
    for example in examples:
        for route_option_name, route_option in route_options.items():
            for diode_option_name, diode_option in diode_options.items():
                for layout_option_name, layout_option in layout_options.items():
                    test_id = (
                        f"{example};{route_option_name};"
                        f"{diode_option_name};{layout_option_name}"
                    )
                    param = pytest.param(
                        example,
                        (route_option_name, route_option),
                        (diode_option_name, diode_option),
                        layout_option,
                        id=test_id,
                    )
                    test_params.append(param)

    # this special examples can't be used with all option combinations, appended here:
    for layout_option_name, layout_option in layout_options.items():
        test_id = (
            f"2x3-rotations-custom-diode-with-track;"
            f"Tracks;DiodeOption2;{layout_option_name}"
        )
        param = pytest.param(
            "2x3-rotations-custom-diode-with-track",
            ("Tracks", True),
            ("DiodeOption2", "D{} RELATIVE"),
            layout_option,
            id=test_id,
        )
        test_params.append(param)

    # add test with complex footprint
    example = "2x3-rotations-custom-diode-with-track-and-complex-footprint"
    param = pytest.param(
        example,
        ("Tracks", True),
        ("DiodeOption2", "D{} RELATIVE"),
        "kle.json",
        id=f"{example};Tracks;DiodeOption2;RAW",
    )
    test_params.append(param)

    # add test with complex footprint
    param = pytest.param(
        example,
        ("Tracks", True),
        ("DiodeOption2", "D{} PRESET diode_template.kicad_pcb"),
        "kle.json",
        id=f"{example};Tracks;DiodeOption2;RAW;PRESET",
    )
    test_params.append(param)

    # same preset converted to JSON format, must produce identical result
    param = pytest.param(
        example,
        ("Tracks", True),
        ("DiodeOption2", "D{} PRESET diode_template.json"),
        "kle.json",
        id=f"{example};Tracks;DiodeOption2;RAW;PRESET-JSON",
    )
    test_params.append(param)

    # add one test for via layout
    param = pytest.param(
        "2x2",
        ("Tracks", True),
        ("DefaultDiode", None),
        "via.json",
        id="2x2;Tracks;DefaultDiode;VIA",
    )
    test_params.append(param)

    # add one test with layout where each switch have two diodes
    param = pytest.param(
        "2x3-rotations-double-diodes",
        ("Tracks", True),
        ("DiodeOption2", "D{} RELATIVE"),
        "kle.json",
        id="2x3-rotations-double-diodes;Tracks;DiodeOption2;RAW",
    )
    test_params.append(param)

    # add one test alternative keys and via annotated layout
    param = pytest.param(
        "2x2-with-alternative-layout",
        ("Tracks", True),
        ("DefaultDiode", None),
        "via.json",
        id="2x2-with-alternative-layout;Tracks;DefaultDiode;VIA",
    )
    test_params.append(param)

    # same as above but with qmk layout file
    param = pytest.param(
        "2x2-with-alternative-layout",
        ("Tracks", True),
        ("DefaultDiode", None),
        "qmk.json",
        id="2x2-with-alternative-layout;Tracks;DefaultDiode;QMK",
    )
    test_params.append(param)

    param = pytest.param(
        "1x4-rotations-90-step",
        ("Tracks", True),
        ("DefaultDiode", None),
        "kle-new.json",
        id="1x4-rotations-90-step-rotation-property;Tracks;DiodeOption2;RAW",
    )
    test_params.append(param)

    return test_params


def prepare_fp_lib_table(request, tmpdir) -> None:
    test_dir = request.fspath.dirname

    libs = [
        ("examples", Path(f"{test_dir}/../examples/examples.pretty").absolute()),
    ]
    write_fp_lib_table(tmpdir, libs)


def prepare_project(request, tmpdir, example: str, layout_file: str) -> None:
    test_dir = request.fspath.dirname

    source_dir = f"{test_dir}/../examples/{example}"
    pcb_path = f"{tmpdir}/{PROJECT_NAME}.kicad_pcb"
    pcb_path = shutil.copy(f"{source_dir}/keyboard-before.kicad_pcb", pcb_path)
    prepare_project_file(request, pcb_path)

    shutil.copy(f"{source_dir}/{layout_file}", tmpdir)
    for template in glob.glob(f"{source_dir}/*_template.kicad_pcb"):
        pcb_path = shutil.copy(template, tmpdir)
        # each template require own poject file, having one project file and many kicad_pcb
        # will lead to crash on some platforms
        prepare_project_file(request, pcb_path)
    for template in glob.glob(f"{source_dir}/*_template.json"):
        shutil.copy(template, tmpdir)

    prepare_fp_lib_table(request, tmpdir)


def common_board_checks(pcb_path: str) -> None:
    snapshot = snapshot_board(pcb_path)
    for t in snapshot["tracks"] + snapshot["arcs"]:
        assert t[2], f"track without net: {t}"
    for v in snapshot["vias"]:
        assert v[5], f"via without net: {v}"


@pytest.fixture
def example_isolation(request, tmpdir):
    @contextmanager
    def _isolation(
        example: str,
        layout_file: str,
        tracks_variant: str,
        diode_variant: str,
        reference_name: str = "",
    ):
        prepare_project(request, tmpdir, example, layout_file)
        pcb_path = f"{tmpdir}/{PROJECT_NAME}.kicad_pcb"
        layout_path = f"{tmpdir}/{layout_file}"

        yield layout_path, pcb_path

        generate_render(request, pcb_path)
        generate_drc(tmpdir, pcb_path)
        assert_board_snapshot(
            request,
            tmpdir,
            pcb_path,
            example,
            tracks_variant,
            diode_variant,
            reference_name,
        )
        common_board_checks(pcb_path)

    yield _isolation


@pytest.mark.parametrize(
    "example,route,diode_position,layout_option", __get_parameters()
)
def test_with_examples(
    example, route, diode_position, layout_option, example_isolation, kbplacer_process
) -> None:
    with example_isolation(example, layout_option, route[0], diode_position[0]) as e:
        layout_path, pcb_path = e
        kbplacer_process(route[1], diode_position[1], layout_path, pcb_path)


def test_with_examples_offset_diode_references(
    example_isolation, kbplacer_process
) -> None:
    example = "2x3-rotations"
    layout_file = "kle-annotated.json"
    with example_isolation(example, layout_file, "Tracks", "DefaultDiode") as e:
        layout_path, pcb_path = e
        board = pcbnew.LoadBoard(pcb_path)
        # diode references no longer must match 1-to-1 with key annotations
        # the diode-switch associated is inferred from netlists
        for i, f in enumerate(board.GetFootprints()):
            if f.GetReference().startswith("D"):
                f.SetReference(f"D{10 + i}")
        pcbnew.SaveBoard(pcb_path, board)

        kbplacer_process(True, None, layout_path, pcb_path)


def test_with_examples_annotated_layout_shuffled_references(
    example_isolation, kbplacer_process
) -> None:
    example = "2x3-rotations"
    layout_file = "kle-annotated.json"
    with example_isolation(example, layout_file, "Tracks", "DefaultDiode") as e:
        layout_path, pcb_path = e
        board = pcbnew.LoadBoard(pcb_path)

        # switches references no longer must match kle order if kle
        # file has row,column annotation labels
        def _swap_references(ref1, ref2) -> None:
            f1 = board.FindFootprintByReference(ref1)
            f2 = board.FindFootprintByReference(ref2)
            f1.SetReference("temp")
            f2.SetReference(ref1)
            f1.SetReference(ref2)

        _swap_references("SW1", "SW5")
        _swap_references("SW2", "SW3")
        # remember to modify stabilizer reference number which must match key
        board.FindFootprintByReference("ST3").SetReference("ST2")
        pcbnew.SaveBoard(pcb_path, board)

        kbplacer_process(True, None, layout_path, pcb_path)


def __get_optimize_diodes_orientation_parameters():
    examples = ["2x2-japanese-duplex-matrix", "2x2"]
    test_params = []
    for example in examples:
        param = pytest.param(
            example,
            ("Tracks", True),
            ("DefaultDiode", None),
            "kle.json",
            id=f"{example};Tracks;DefaultDiode;RAW",
        )
        test_params.append(param)
    return test_params


@pytest.mark.parametrize(
    "example,route,diode_position,layout_option",
    __get_optimize_diodes_orientation_parameters(),
)
def test_with_examples_optimize_diodes_orientation(
    example, route, diode_position, layout_option, example_isolation, kbplacer_process
) -> None:
    with example_isolation(example, layout_option, route[0], diode_position[0]) as e:
        layout_path, pcb_path = e
        kbplacer_process(
            True,
            None,
            layout_path,
            pcb_path,
            flags=["--optimize-diodes-orientation"],
        )


def test_saving_connection_template(
    request, example_isolation, kbplacer_process
) -> None:
    example = "2x3-rotations-custom-diode-with-track-and-complex-footprint"
    layout_option = "kle.json"
    with example_isolation(example, layout_option, "Tracks", "DiodeOption2") as e:
        layout_path, pcb_path = e

        template_destination = Path(pcb_path).parent / "temp.kicad_pcb"
        kbplacer_process(
            True, f"D{{}} RELATIVE {template_destination}", layout_path, pcb_path
        )
        for t in snapshot_board(template_destination)["tracks"]:
            assert t[2], f"track without net: {t}"
    generate_render(request, template_destination)


def test_placing_and_routing_separately(example_isolation, kbplacer_process) -> None:
    # It should be possible to run placing only (in first kbplacer invoke) and
    # then routing only (in second invoke).
    # Result should be the same as running all at once.
    # This tests if running routing without layout defined works
    example = "2x3-rotations"
    layout_file = "kle.json"
    with example_isolation(example, layout_file, "Tracks", "DefaultDiode") as e:
        layout_path, pcb_path = e
        # run without routing:
        kbplacer_process(False, None, layout_path, pcb_path)
        # run with routing, without layout
        kbplacer_process(True, None, None, pcb_path)


@pytest.mark.parametrize("test_type", ["CLI", "GUI"])
def test_empty_run(
    request, tmpdir, kbplacer_process, kbplacer_gui_process, test_type: str
) -> None:
    test_dir = request.fspath.dirname
    # FIXME: there is no way to define empty 'additional-elements' with CLI
    # so must use example where there are no stabilizer footprints which would
    # be moved by this 'empty run'
    example = "2x2"

    reference = f"{test_dir}/../examples/{example}/keyboard-before.kicad_pcb"
    reference_copy = f"{tmpdir}/keyboard-before.kicad_pcb"
    working_copy = f"{tmpdir}/keyboard-after.kicad_pcb"

    shutil.copy(reference, reference_copy)
    shutil.copy(reference, working_copy)
    prepare_fp_lib_table(request, tmpdir)

    # empty run:
    if test_type == "CLI":
        kbplacer_process(False, "D{} UNCHANGED", None, working_copy)
    else:
        # this is same as test_empty_run with CLI but targets specific bug
        # which was caused by wrong translation between GUI window state
        # and run settings
        state_str = """
            GUI state: {"layout_path": "", "key_distance": [19.05, 19.05],
            "key_info": {"annotation_format": "SW{}", "position_option": "Default",
            "position": {"x": 0.0, "y": 0.0, "orientation": 0.0, "side": "Front"},
            "template_path": ""}, "enable_diode_placement": false,
            "route_switches_with_diodes": false,
            "diode_info": {"annotation_format": "D{}", "position_option": "Default",
            "position": {"x": 5.08, "y": 3.03, "orientation": 90.0, "side": "Back"},
            "template_path": ""}, "additional_elements": [],
            "route_rows_and_columns": false, "template_path": "",
            "generate_outline": false, "outline_delta": 0.0}"""

        state_str = textwrap.dedent(state_str).replace("\n", " ")
        logger.info(state_str)

        gui_state_file = f"{tmpdir}/guistate.log"
        with open(gui_state_file, "w") as f:
            f.write(state_str)
        kbplacer_gui_process(working_copy, gui_state_file)

    generate_render(request, working_copy)
    generate_drc(tmpdir, working_copy)

    differences = compare_snapshots(
        snapshot_board(reference_copy), snapshot_board(working_copy)
    )
    if differences:
        # render the unchanged board only when it differs, to keep the report small
        generate_render(request, reference_copy)
    assert differences == [], "\n".join(differences)


def test_empty_run_after_placing_and_routing(
    example_isolation, kbplacer_process
) -> None:
    # The 'empty run' is when user deselects all options but still clicks OK
    # instead of Cancel (if using GUI). This should not change the state of
    # previously placed & routed PCB. Simulate this scenario with CLI subprocess:
    example = "2x3-rotations"
    layout_file = "kle.json"
    with example_isolation(example, layout_file, "Tracks", "DefaultDiode") as e:
        layout_path, pcb_path = e
        # run without routing:
        kbplacer_process(True, None, layout_path, pcb_path)
        # 'empty run':
        kbplacer_process(False, "D{} UNCHANGED", None, pcb_path)


def test_routing_with_template_without_diode_placement(
    example_isolation, kbplacer_process
) -> None:
    example = "2x3-rotations-custom-diode-with-track"
    layout_file = "kle.json"
    with example_isolation(example, layout_file, "Tracks", "DiodeOption2") as e:
        layout_path, pcb_path = e

        # run without routing:
        kbplacer_process(
            False, "D{} CUSTOM -5.197 4.503 90 BACK", layout_path, pcb_path
        )

        # add expected tracks template
        board = pcbnew.LoadBoard(pcb_path)
        for track in board.GetTracks():
            board.RemoveNative(track)
        assert len(board.GetTracks()) == 0

        add_track(board, pointMM(32.903, 41.503), pointMM(39.718, 41.503), pcbnew.B_Cu)
        add_track(board, pointMM(39.718, 41.503), pointMM(40.64, 40.581), pcbnew.B_Cu)
        add_track(board, pointMM(40.64, 40.581), pointMM(40.64, 33.02), pcbnew.B_Cu)

        board.Save(pcb_path)

        # run with routing, without layout and without diode placement,
        # template should be applied
        kbplacer_process(True, "D{} UNCHANGED", None, pcb_path)


@pytest.mark.parametrize(
    "angle",
    [90, 180, 270, 360, 60, -60, 30, -30, 10, -10, 5, -5],
)
def test_placing_and_routing_when_reference_pair_rotated(
    example_isolation, kbplacer_process, angle
) -> None:
    if KICAD_VERSION < (7, 0, 0) and angle in [60, 10, -60]:
        # the differences are not noticible, not worth creating dedicated
        # reference files support for KiCad 6 should be dropped soon anyway.
        pytest.skip(
            "These angles fail on KiCad 6 due to some rounding errors... ignoring"
        )
    if KICAD_VERSION < (8, 0, 0) and angle in [60, -30]:
        # one pad and its track end 1 nm away from the KiCad 8-10 result
        pytest.skip("These angles differ by 1 nm on KiCad 6 and 7... ignoring")

    # this scenario reproduces https://github.com/adamws/kicad-kbplacer/issues/17
    example = "2x3-rotations-custom-diode-with-track"
    layout_file = "kle.json"
    with example_isolation(
        example,
        layout_file,
        "Tracks",
        "DiodeOption2",
        # result depends on the angle by 1 nm (rotating there and back)
        reference_name=f"test_placing_and_routing_when_reference_pair_rotated[{angle}]",
    ) as e:
        layout_path, pcb_path = e
        saved_template_path = Path(pcb_path).parent / "template.kicad_pcb"

        board = pcbnew.LoadBoard(pcb_path)
        switch = board.FindFootprintByReference("SW1")
        diode = board.FindFootprintByReference("D1")
        rotation_center = switch.GetPosition()

        for footprint in [switch, diode]:
            rotate(footprint, rotation_center, angle)
        for track in board.GetTracks():
            rotate(track, rotation_center, angle)

        board.Save(pcb_path)

        kbplacer_process(
            True, f"D{{}} RELATIVE {saved_template_path}", layout_path, pcb_path
        )

    # note that template is always the same because we normalize it
    # (it does not depend on initial rotation)
    assert Path(saved_template_path).is_file()
    template = snapshot_board(saved_template_path)
    positions = {f["reference"]: f["position"] for f in template["footprints"]}
    assert positions["SW1"] == [0, 0]
    assert positions["D1"] == [-5197000, 4503000]

    segments = sorted(t[3:] for t in template["tracks"])
    assert segments == sorted(
        [
            [[-5197000, 3403000], [1618000, 3403000]],
            [[1618000, 3403000], [2540000, 2481000]],
            [[2540000, -5080000], [2540000, 2481000]],
        ]
    )


def __filter_for_board_creation(parameters):
    new_parameters = []
    for p in parameters:
        example, route_option, diode_option, layout_option = p.values
        # 2x3-rotations excluded because adding stabilizers not yet supported
        if (
            example != "2x3-rotations"
            and route_option[0] == "Tracks"
            and diode_option[0] != "DiodeOption2"
            and layout_option in ["kle-annotated.json", "via.json"]
        ):
            new_parameters.append(p)
    return new_parameters


@pytest.mark.parametrize(
    "example,route,diode_position,layout_option",
    __filter_for_board_creation(__get_parameters()),
)
def test_board_creation(
    request,
    example,
    route,
    diode_position,
    layout_option,
    example_isolation,
    kbplacer_process,
) -> None:
    with example_isolation(example, layout_option, route[0], diode_position[0]) as e:
        layout_path, pcb_path = e
        # remove board file, it should be created from scratch
        os.remove(pcb_path)

        kbplacer_process(
            route[1],
            diode_position[1],
            layout_path,
            pcb_path,
            flags=["--create-pcb-file"],
            args={
                "--switch-footprint": f"{get_footprints_dir(request)}:SW_Cherry_MX_PCB_1.00u",
                "--diode-footprint": f"{get_footprints_dir(request)}:D_SOD-323F",
                # TODO: handle stabilizer footprints
            },
        )


def __get_json_preset_parameters():
    example = "2x3-rotations-custom-diode-with-track"
    layout_options = {"RAW": "kle.json", "RAW_ANNOTATED": "kle-annotated.json"}
    return [
        pytest.param(
            example,
            layout_option,
            id=f"{example};Tracks;DiodeOption2;{layout_option_name};PRESET-JSON",
        )
        for layout_option_name, layout_option in layout_options.items()
    ]


@pytest.mark.parametrize("example,layout_option", __get_json_preset_parameters())
def test_with_examples_json_preset(
    example, layout_option, example_isolation, kbplacer_process
) -> None:
    """JSON preset with the switch-diode pair which is pre-routed in the example
    must give the same result as `D{} RELATIVE` run, which captures that pair
    from the board, hence the same references are used.
    The `diode_template.json` was obtained from the pre-routed pair.
    """
    with example_isolation(example, layout_option, "Tracks", "DiodeOption2") as e:
        layout_path, pcb_path = e

        # the pair comes from the preset, remove pre-routed tracks
        # (RELATIVE option removes them as well before replicating them):
        board = pcbnew.LoadBoard(pcb_path)
        segments = [t for t in board.GetTracks() if t.Type() == pcbnew.PCB_TRACE_T]
        assert len(segments) == 3
        for t in segments:
            board.RemoveNative(t)
        pcbnew.SaveBoard(pcb_path, board)

        kbplacer_process(True, "D{} PRESET diode_template.json", layout_path, pcb_path)


# Use area of board edges bounding box to test if outline is generated.
# Before plugin run, the area must be zero, then it must be approximately
# equal reference.
# References were obtained by dry-running and manual inspection of resulting PCBs
@pytest.mark.parametrize(
    "delta,expected_area",
    [(0, 1490), (2, 1815), (-2, 1197)],
)
def test_board_outline_building(
    example_isolation, kbplacer_process, delta, expected_area
) -> None:
    def get_area():
        # bounding box of Edge.Cuts including stroke, like `GetBoardEdgesBoundingBox`
        outline = snapshot_board(pcb_path)["outline"]
        if not outline:
            return 0
        xs, ys = [], []
        for _, stroke, *points in outline:
            for x, y in points:
                xs += [x - stroke / 2, x + stroke / 2]
                ys += [y - stroke / 2, y + stroke / 2]
        return ((max(xs) - min(xs)) / 1e6) * ((max(ys) - min(ys)) / 1e6)

    example = "2x2"
    layout_file = "kle.json"
    with example_isolation(
        example,
        layout_file,
        "NoTracks",
        "DefaultDiode",
        reference_name=f"test_board_outline_building[{delta}]",
    ) as e:
        layout_path, pcb_path = e
        assert get_area() == 0

        kbplacer_process(
            False,
            None,
            layout_path,
            pcb_path,
            flags=["--build-board-outline"],
            args={"--outline-delta": str(delta)},
        )

        error_margin = expected_area * (1 / 100.0)
        assert abs(get_area() - expected_area) <= error_margin


def test_template_copy_complex(request, tmpdir, kbplacer_process) -> None:
    test_dir = request.fspath.dirname
    example = "2x3-rotations"

    example_dir = f"{test_dir}/../examples/{example}"
    initial_board = f"{example_dir}/keyboard-before.kicad_pcb"

    working_copy = f"{tmpdir}/{PROJECT_NAME}.kicad_pcb"
    template_copy = f"{tmpdir}/template.kicad_pcb"

    shutil.copy(f"{example_dir}/kle.json", tmpdir)
    shutil.copy(initial_board, working_copy)
    shutil.copy(initial_board, template_copy)
    prepare_fp_lib_table(request, tmpdir)

    # prepare template
    kbplacer_process(False, None, f"{tmpdir}/kle.json", template_copy)

    # this is not really the purpose of --template flag but if can
    # replicate key-matrix as well (meant for microcontroller circuits templates)
    kbplacer_process(
        False, "D{} UNCHANGED", None, working_copy, args={"--template": template_copy}
    )

    for pcb in [template_copy, working_copy]:
        generate_render(request, pcb)
        generate_drc(tmpdir, pcb)

    assert_board_snapshot(
        request, tmpdir, working_copy, example, "NoTracks", "DefaultDiode"
    )


def test_version(request, package_name, package_path) -> None:
    kbplacer_args = ["python3", "-m", package_name, "--version"]

    p = subprocess.run(
        kbplacer_args,
        cwd=package_path,
        capture_output=True,
        text=True,
        check=False,
    )
    logger.info(f"Version: {p.stdout}")
    if request.config.getoption("--test-plugin-installation"):
        assert re.match(r"^0\.\d+(\.dev\d+)?(.*)?$", p.stdout)
    p.stderr = filter_kiacd10_errs(p.stderr)
    assert p.stderr == ""
