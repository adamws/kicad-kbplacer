# SPDX-FileCopyrightText: 2025 adamws <adamws@users.noreply.github.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

from __future__ import annotations

import base64
import ctypes
import glob
import json
import logging
import mimetypes
import os
import re
import shutil
import subprocess
import sys
import time
import uuid
import xml.etree.ElementTree as ET
from collections import Counter
from html import escape
from pathlib import Path
from typing import Tuple, Union

import pytest
from PIL import ImageGrab
from pyvirtualdisplay.smartdisplay import DisplayTimeoutError, SmartDisplay

if sys.platform == "win32":
    from ctypes.wintypes import DWORD, HWND, RECT

import svgpathtools

from . import pcbnew_stub
from .board_api import (
    Board,
    Footprint,
    close_board_api,
    select_board_api,
)
from .kicad_version import KICAD_VERSION

try:
    import pcbnew
except ImportError:
    # KiCad >= 11 has no SWIG bindings
    pcbnew = None
    pcbnew_stub.install()

Numeric = Union[int, float]
Box = Tuple[Numeric, Numeric, Numeric, Numeric]

logger = logging.getLogger(__name__)

# The `skip` package (used by the schematic builder) is very chatty at DEBUG/INFO
# and floods the HTML test report. Only surface its warnings and above.
logging.getLogger("skip").setLevel(logging.WARNING)


def pytest_collection_modifyitems(items) -> None:
    try:
        is_nightly = pcbnew.IsNightlyVersion()
    except AttributeError:
        # KiCad 6 has no `IsNightlyVersion`, nightly without `pcbnew` is X.99
        is_nightly = pcbnew is None and KICAD_VERSION[1:2] == (99,)

    for i, item in enumerate(items):
        if item.get_closest_marker("run_first"):
            items.insert(0, items.pop(i))
            break

    if is_nightly:
        for item in items:
            if not item.get_closest_marker("no_ignore_nightly"):
                item.add_marker(
                    pytest.mark.xfail(reason="Failures on nightly version ignored")
                )


def pytest_collection_finish() -> None:
    if pcbnew is None:
        pcbnew_stub.PcbnewStub.importing = False


def pytest_terminal_summary(terminalreporter) -> None:
    """Progress of the migration to the IPC API"""
    reasons = [r.wasxfail for r in terminalreporter.stats.get("xfailed", [])]
    prefix = f"{pcbnew_stub.REASON}: "
    # symbols do not matter here, they are in results of tests
    todo = Counter(
        r[r.index(prefix) + len(prefix) :].partition(" (")[0]
        for r in reasons
        if prefix in r
    )
    if todo:
        terminalreporter.section(f"tests waiting for migration: {todo.total()}")
        for what, count in todo.most_common():
            terminalreporter.line(f"{count:5} {what}")


def xfail_if_not_migrated(stderr: str) -> None:
    """For kbplacer started as a separate process"""
    if pcbnew is None and "No module named 'pcbnew'" in stderr:
        pcbnew_stub.not_migrated("kbplacer as a process")


def communicate(process: subprocess.Popen, *args, **kwargs) -> Tuple[str, str]:
    """`Popen.communicate` for processes of kbplacer"""
    stdout, stderr = process.communicate(*args, **kwargs)
    xfail_if_not_migrated(stderr or "")
    return stdout, stderr


def pytest_configure(config) -> None:
    select_board_api(config.getoption("--board-api"))


def pytest_addoption(parser) -> None:
    parser.addoption(
        "--board-api",
        choices=["auto", "swig", "ipc"],
        default="auto",
        help="KiCad API used by tests to prepare and check boards (tests/board_api). "
        "Default: ipc since KiCad 10 (on Windows and macOS since 11), swig before",
    )
    parser.addoption(
        "--test-plugin-installation",
        action="store_true",
        help="Run tests using ~/.local/share/kicad/[major].0/3rdparty/plugins instance instead of local one",
        default=False,
    )
    parser.addoption(
        "--save-results-as-reference",
        action="store_true",
        help="Save test results as expected results."
        "This option is for updating expected results and NOT for testing",
        default=False,
    )
    parser.addoption(
        "--save-boards-as-reference",
        action="store_true",
        help="Save boards produced by example tests as reference boards, only those "
        "whose snapshot (tests/board_snapshot.py) changed. Record them on KiCad 10. "
        "This option is for updating expected results and NOT for testing",
        default=False,
    )
    parser.addoption(
        "--profile",
        action="store_true",
        help="Run example tests with cProfile",
        default=False,
    )
    parser.addoption(
        "--benchmark-rounds",
        type=int,
        default=50,
        help="Number of rounds for performance benchmark tests (default: 50)",
    )


def requires_pcbnew(reason: str):
    """For tests which are about SWIG `pcbnew` itself and end with it"""
    return pytest.mark.skipif(pcbnew is None, reason=f"needs SWIG pcbnew: {reason}")


def get_kicad_major() -> int:
    return KICAD_VERSION[0] if KICAD_VERSION else 0


@pytest.fixture(scope="session")
def package_path(request):
    if request.config.getoption("--test-plugin-installation"):
        home_directory = Path.home()
        major = get_kicad_major()
        return f"{home_directory}/.local/share/kicad/{major}.0/3rdparty/plugins"
    return Path(os.path.realpath(__file__)).parents[1]


@pytest.fixture(scope="session")
def package_name(request):
    if request.config.getoption("--test-plugin-installation"):
        return "com_github_adamws_kicad-kbplacer"
    return "kbplacer"


@pytest.fixture(scope="session")
def profile_args(request):
    if request.config.getoption("--profile"):
        return "-m", "cProfile"
    return None


@pytest.fixture(autouse=True, scope="session")
def prepare_ci_machine() -> None:
    # when running on CircleCI's Windows machine, there is annoying
    # notification po-up opened which may obstruct tested plugin window
    # when GUI testing. When running on Windows and CI, simulate single
    # 'ESC' press to close notification. Do this once before testing starts.
    if "CIRCLECI" in os.environ and sys.platform == "win32":
        VK_ESCAPE = 0x1B
        KEYEVENTF_EXTENDEDKEY = 0x0001
        KEYEVENTF_KEYUP = 0x0002
        user32 = ctypes.windll.user32
        user32.keybd_event(VK_ESCAPE, 0, KEYEVENTF_EXTENDEDKEY, 0)
        time.sleep(0.1)
        user32.keybd_event(VK_ESCAPE, 0, KEYEVENTF_EXTENDEDKEY | KEYEVENTF_KEYUP, 0)


def get_kicad_config_dir() -> Path:
    """User settings directory, as KiCad's `SETTINGS_MANAGER.GetUserSettingsPath`"""
    if pcbnew:
        return Path(pcbnew.SETTINGS_MANAGER.GetUserSettingsPath())
    major, minor = KICAD_VERSION[:2]
    version = f"{major}.{minor}" if minor == 99 else f"{major}.0"
    if "KICAD_CONFIG_HOME" in os.environ:
        return Path(os.environ["KICAD_CONFIG_HOME"]) / version
    if sys.platform == "win32":
        base = Path(os.environ["APPDATA"])
    elif sys.platform == "darwin":
        base = Path.home() / "Library/Preferences"
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    return base / "kicad" / version


@pytest.fixture(autouse=True, scope="session")
def prepare_kicad_config() -> None:
    if not KICAD_VERSION:
        return
    test_dir = Path(__file__).parent
    colors_path = get_kicad_config_dir() / "colors"
    os.makedirs(colors_path, exist_ok=True)
    if not os.path.exists(f"{colors_path}/user.json"):
        shutil.copy(f"{test_dir}/colors/user.json", colors_path)


@pytest.fixture(autouse=True, scope="session")
def board_api():
    yield
    close_board_api()


@pytest.fixture(autouse=True, scope="function")
def prepare_report_dir(tmpdir) -> None:
    os.mkdir(f"{tmpdir}/report")


def get_footprints_dir(request):
    test_dir = Path(request.module.__file__).parent
    return test_dir / "data/footprints/tests.pretty"


def merge_bbox(left: Box, right: Box) -> Box:
    """
    Merge bounding boxes in format (xmin, xmax, ymin, ymax)
    """
    return tuple([f(l, r) for l, r, f in zip(left, right, [min, max, min, max])])


def shrink_svg(svg: ET.ElementTree, margin: int = 0) -> None:
    """
    Shrink the SVG canvas to the size of the drawing.
    """
    root = svg.getroot()
    paths = svgpathtools.document.flattened_paths(root)

    if len(paths) == 0:
        return
    bbox = paths[0].bbox()
    for x in paths:
        bbox = merge_bbox(bbox, x.bbox())
    bbox = list(bbox)
    bbox[0] -= int(margin)
    bbox[1] += int(margin)
    bbox[2] -= int(margin)
    bbox[3] += int(margin)

    root.set(
        "viewBox",
        f"{bbox[0]} {bbox[2]} {bbox[1] - bbox[0]} {bbox[3] - bbox[2]}",
    )

    root.set("width", f"{float(bbox[1] - bbox[0])}mm")
    root.set("height", f"{float(bbox[3] - bbox[2])}mm")


def remove_empty_groups(root) -> None:
    name = "{http://www.w3.org/2000/svg}g"
    for elem in root.findall(name):
        if len(elem) == 0:
            root.remove(elem)
    for child in root:
        remove_empty_groups(child)


def remove_tags(root, name) -> None:
    for elem in root.findall(name):
        root.remove(elem)


# file name suffix of each rendered layer -> layer name accepted by `kicad-cli`
RENDER_LAYERS = {
    "B_Cu": "B.Cu",
    "F_Cu": "F.Cu",
    "B_Silkscreen": "B.SilkS",
    "F_Silkscreen": "F.SilkS",
    # on Kicad6 always printed in black, see: https://gitlab.com/kicad/code/kicad/-/issues/10293:
    "B_Mask": "B.Mask",
    "F_Mask": "F.Mask",
}


def _render_layer_names() -> list:
    """Rendered layers in KiCad layer id order, which is the stacking order of the
    merged report image (ids were renumbered in KiCad 9)"""
    if KICAD_VERSION >= (9, 0, 0):
        order = ["F_Cu", "F_Mask", "B_Cu", "B_Mask", "F_Silkscreen", "B_Silkscreen"]
    else:
        order = ["F_Cu", "B_Cu", "B_Silkscreen", "F_Silkscreen", "B_Mask", "F_Mask"]
    return order


def _plot_with_kicad_cli(pcb_path: Path, destination_dir: Path) -> None:
    """For KiCad without `pcbnew`. Same drawing as `_plot_with_plot_controller`,
    but numbers have 4 decimals instead of 3"""
    common = [
        "--exclude-drawing-sheet",
        "--drill-shape-opt",
        "0",
        "--theme",
        "user",
    ]
    # one file per layer, named like the GUI plot: <board>-<Layer_Name>.svg
    args = [
        "--mode-multi",
        "--layers",
        ",".join(RENDER_LAYERS[name] for name in _render_layer_names()),
        "--output",
        f"{destination_dir}/",
    ]
    subprocess.run(
        [kicad_cli(), "pcb", "export", "svg", *args, *common, str(pcb_path)],
        check=True,
        capture_output=True,
    )


# pcb plotting based on https://github.com/kitspace/kitspace-v2/tree/master/processor/src/tasks/processKicadPCB
# and https://gitlab.com/kicad/code/kicad/-/blob/master/demos/python_scripts_examples/plot_board.py
def _plot_with_plot_controller(pcb_path: Path, destination_dir: Path) -> None:
    board = pcbnew.LoadBoard(str(pcb_path))
    plot_control = pcbnew.PLOT_CONTROLLER(board)
    plot_options = plot_control.GetPlotOptions()
    plot_options.SetOutputDirectory(destination_dir)
    plot_options.SetColorSettings(pcbnew.GetSettingsManager().GetColorSettings("user"))
    plot_options.SetPlotFrameRef(False)
    plot_options.SetSketchPadLineWidth(pcbnew.FromMM(0.35))
    plot_options.SetAutoScale(False)
    plot_options.SetMirror(False)
    plot_options.SetUseGerberAttributes(False)
    plot_options.SetScale(1)
    plot_options.SetUseAuxOrigin(True)
    plot_options.SetNegative(False)
    plot_options.SetPlotReference(True)
    plot_options.SetPlotValue(True)
    if KICAD_VERSION < (9, 0, 1):
        plot_options.SetPlotInvisibleText(False)
    if KICAD_VERSION >= (7, 0, 0):
        plot_options.SetDrillMarksType(pcbnew.DRILL_MARKS_NO_DRILL_SHAPE)
        plot_options.SetSvgPrecision(aPrecision=1)
    else:
        plot_options.SetDrillMarksType(pcbnew.PCB_PLOT_PARAMS.NO_DRILL_SHAPE)
        plot_options.SetSvgPrecision(aPrecision=1, aUseInch=False)

    layer_ids = {
        pcbnew.LayerName(i).replace(".", "_"): i
        for i in range(
            pcbnew.PCBNEW_LAYER_ID_START,
            pcbnew.PCBNEW_LAYER_ID_START + pcbnew.PCB_LAYER_ID_COUNT,
        )
    }
    for layer_name in _render_layer_names():
        plot_control.SetLayer(layer_ids[layer_name])
        if KICAD_VERSION >= (7, 0, 0):
            plot_control.OpenPlotfile(layer_name, pcbnew.PLOT_FORMAT_SVG)
        else:
            plot_control.OpenPlotfile(
                layer_name, pcbnew.PLOT_FORMAT_SVG, aSheetDesc=layer_name
            )
        plot_control.SetColorMode(True)
        plot_control.PlotLayer()
        plot_control.ClosePlot()


def generate_render(
    request,
    pcb_path: Union[str, os.PathLike],
    *,
    destination_dir: Union[str, os.PathLike] = "",
) -> None:
    pcb_path = Path(pcb_path)
    pcb_name = pcb_path.stem
    if destination_dir == "":
        destination_dir = pcb_path.parent

    destination_dir = Path(destination_dir)
    layers_dir = destination_dir / f"{pcb_name}-layers"
    assert destination_dir.is_dir()
    assert not layers_dir.is_dir()

    os.mkdir(layers_dir)

    # starting `kicad-cli` takes longer than most of the tests which draw something
    if pcbnew is None:
        _plot_with_kicad_cli(pcb_path, destination_dir)
    else:
        _plot_with_plot_controller(pcb_path, destination_dir)

    plot_plan = [(name, None) for name in _render_layer_names()]
    for layer_name, _ in plot_plan:
        filepath = os.path.join(destination_dir, f"{pcb_name}-{layer_name}.svg")
        tree = ET.parse(filepath)
        root = tree.getroot()
        # for some reason there is plenty empty groups in generated svg's (kicad bug?)
        # remove for clarity:
        remove_empty_groups(root)
        shrink_svg(tree, margin=1)
        tree.write(f"{layers_dir}/{layer_name}.svg")
        os.remove(f"{destination_dir}/{pcb_name}-{layer_name}.svg")

    new_tree = None
    new_root = None
    for i, (layer_name, _) in enumerate(plot_plan):
        filepath = os.path.join(layers_dir, f"{layer_name}.svg")
        tree = ET.parse(filepath)
        layer = tree.getroot()
        if i == 0:
            new_tree = tree
            new_root = layer
        else:
            for child in layer:
                new_root.append(child)

    # due to merging of multiple files we have multiple titles/descriptions,
    # remove all title/desc from root since we do not care about them:
    remove_tags(new_root, "{http://www.w3.org/2000/svg}title")
    remove_tags(new_root, "{http://www.w3.org/2000/svg}desc")

    shrink_svg(new_tree, margin=1)

    if not (destination_dir / "report").is_dir:
        os.mkdir(f"{destination_dir}/report")
    new_tree.write(f"{destination_dir}/report/{pcb_name}.svg")


def save_and_render(board: Board, tmpdir, request) -> None:
    pcb_path = f"{tmpdir}/test.kicad_pcb"
    board.save(pcb_path)
    generate_render(request, pcb_path)


def ignore_selected_drc_rules(board_path: Union[str, os.PathLike]) -> None:
    project_file = Path(board_path).with_suffix(".kicad_pro")
    assert project_file.exists(), "Could not ignore DRC rules without .kicad_pro file"
    with open(project_file, "r") as f:
        project_data = json.load(f)
    rules_to_ignore = ["lib_footprint_mismatch", "invalid_outline", "silk_overlap"]
    for rule in rules_to_ignore:
        project_data["board"]["design_settings"]["rule_severities"][rule] = "ignore"
    with open(project_file, "w") as f:
        json.dump(project_data, f, indent=2)


def kicad_cli() -> str:
    if sys.platform == "darwin":
        return "/opt/homebrew/bin/kicad-cli"
    return "kicad-cli"


def generate_drc(tmpdir, board_path: Union[str, os.PathLike]) -> None:
    board_path = Path(board_path)
    board_name = board_path.stem
    drc_path = tmpdir / f"report/{board_name}-drc.log"

    ignore_selected_drc_rules(board_path)

    if KICAD_VERSION >= (8, 0, 1):
        # there is some kind of KiCad regression, running WriteDRCReport function
        # causes assertion fail randomly, see
        # https://gitlab.com/kicad/code/kicad/-/issues/17504
        # use kicad-cli via subprocess instead:
        subprocess.run(
            f"{kicad_cli()} pcb drc --output {drc_path} {board_path}",
            shell=True,
            check=False,
        )
    else:
        board = pcbnew.LoadBoard(str(board_path))
        pcbnew.WriteDRCReport(board, drc_path, pcbnew.EDA_UNITS_MILLIMETRES, True)

    with open(drc_path, "r") as f:
        logger.debug(f.read())


def default_schematic_kwargs(**overrides) -> dict:
    """Default `project_name`/`own_uuid`/`sheet_page` kwargs for tests that call
    `create_key_matrix_schematic`/`create_led_chain_schematic` directly and don't
    care about multi-sheet bundling specifics.
    """
    kwargs = {
        "project_name": "test",
        "own_uuid": str(uuid.uuid4()),
        "sheet_page": 1,
    }
    kwargs.update(overrides)
    return kwargs


def write_fp_lib_table(tmpdir, libs) -> None:
    """Write a project-local ``fp-lib-table`` registering footprint libraries.

    ``libs`` is an iterable of ``(nickname, uri)`` pairs, where ``nickname`` is
    the library nickname used in footprint FPIDs (e.g. ``tests`` for
    ``tests:D_SOD-323``). Registering the libraries is required for
    ``kicad-cli pcb drc --schematic-parity`` to resolve board footprints and
    compare them against the schematic symbols.
    """
    with open(f"{tmpdir}/fp-lib-table", "w") as f:
        f.write("(fp_lib_table\n")
        for name, uri in libs:
            f.write(
                f'  (lib (name {name})(type KiCad)(uri {uri})(options "")(descr ""))\n'
            )
        f.write(")")


def run_schematic_parity_drc(tmpdir, board_path: Union[str, os.PathLike]) -> dict:
    """Run schematic-parity DRC via kicad-cli and return the parsed JSON report.

    The board and its schematic must share the same base name and directory, and
    the footprint libraries referenced by the board FPIDs must be registered in a
    project-local ``fp-lib-table`` (see :func:`write_fp_lib_table`).
    """
    if KICAD_VERSION < (9, 0, 0):
        msg = "Schematic parity DRC not supported"
        raise RuntimeError(msg)

    board_path = Path(board_path)
    report_path = tmpdir / f"{board_path.stem}-parity-drc.json"

    subprocess.run(
        f"{kicad_cli()} pcb drc --schematic-parity --format json "
        f"--output {report_path} {board_path}",
        shell=True,
        check=False,
    )

    with open(report_path, "r") as f:
        report = json.load(f)
    logger.debug(report)
    return report


def generate_netlist(tmpdir, schematic_path: Union[str, os.PathLike]) -> Path:
    if KICAD_VERSION < (9, 0, 0):
        msg = "Schematic to netlist conversion not supported"
        raise RuntimeError(msg)

    board_path = Path(schematic_path)
    board_name = board_path.stem
    netlist_path = tmpdir / f"{board_name}.net"

    subprocess.run(
        f"{kicad_cli()} sch export netlist --output {netlist_path} {schematic_path}",
        shell=True,
        check=False,
    )
    return netlist_path


def generate_schematic_image(tmpdir, schematic_path: Union[str, os.PathLike]) -> None:
    if KICAD_VERSION < (9, 0, 0):
        msg = "Schematic to SVG conversion not supported"
        raise RuntimeError(msg)

    svg_output_dir = tmpdir / "report"

    subprocess.run(
        f"{kicad_cli()} sch export svg -e --output {svg_output_dir} {schematic_path}",
        shell=True,
        check=False,
    )


def prepare_project_file(request, board_path: Union[str, os.PathLike]) -> None:
    test_dir = Path(request.module.__file__).parent
    major = get_kicad_major()
    # reuse previous project files for KiCad 9 and newer
    major = min(major, 8)
    templates_dir = test_dir / f"data/kicad-defaults/kicad{major}"

    destination = Path(board_path).parent
    name = Path(board_path).stem
    project_file = shutil.copy(
        f"{templates_dir}/keyboard.kicad_pro", f"{destination}/{name}.kicad_pro"
    )

    with open(project_file, "r") as f:
        project_data = json.load(f)
    with open(project_file, "w") as f:
        project_data["meta"]["filename"] = f"{name}.kicad_pro"
        json.dump(project_data, f, indent=2)


def add_url_to_report(tmpdir, url: str) -> None:
    url_path = tmpdir / "report"
    urls = len(glob.glob(f"{url_path}/*url"))
    with open(url_path / f"{urls + 1}.url", "w") as f:
        f.write(url)


def _add_footprint(board: Board, request, footprint, annotation) -> Footprint:
    return board.add_footprint(get_footprints_dir(request), footprint, annotation)


def add_switch_footprint(
    board: Board, request, ref_count, footprint: str = "SW_Cherry_MX_PCB_1.00u"
) -> Footprint:
    return _add_footprint(board, request, footprint, f"SW{ref_count}")


def add_diode_footprint(board: Board, request, ref_count) -> Footprint:
    return _add_footprint(board, request, "D_SOD-323", f"D{ref_count}")


def add_led_footprint(board: Board, request, ref_count) -> Footprint:
    # NOTE: should use different footprint but that is
    # not that important for testing
    return _add_footprint(board, request, "D_SOD-323", f"LED{ref_count}")


def add_stabilizer_footprint(
    board: Board, request, ref_count, footprint: str = "Stabilizer_Cherry_MX_2.00u"
) -> Footprint:
    return _add_footprint(board, request, footprint, f"ST{ref_count}")


def to_base64(path):
    with open(path, "rb") as f:
        return base64.b64encode(f.read()).decode("utf-8")


def image_to_base64(path):
    b64 = to_base64(path)
    mime = mimetypes.guess_type(path)
    return f"data:{mime[0]};base64,{b64}"


def benchmark_table_html(name: str, metadata) -> str:
    """The table pytest-benchmark prints at the end of a run, for report.html,
    headed with the KiCad version and geometry so CI runs can be compared."""
    # imported here, not at the top: conftest also serves plugin installation
    # tests, which must import kbplacer from the installed plugin
    from kbplacer.geometry_backend import GEOMETRY  # noqa: PLC0415

    stats = metadata.stats
    unit, scale = "s", 1.0
    if stats.min < 1e-3:  # noqa: PLR2004
        unit, scale = "us", 1e6
    elif stats.min < 1:
        unit, scale = "ms", 1e3
    columns = ["Min", "Max", "Mean", "StdDev", "Median", "IQR"]
    values = [
        stats.min,
        stats.max,
        stats.mean,
        stats.stddev,
        stats.median,
        stats.iqr,
    ]
    header_name = f"Name (time in {unit})"
    width = max(len(header_name), len(name)) + 4
    header = f"{header_name:<{width}}" + "".join(f"{c:>8}" for c in columns)
    header += f"{'Outliers':>10}{'OPS':>8}{'Rounds':>8}{'Iterations':>12}"
    row = f"{name:<{width}}" + "".join(f"{v * scale:>8.4f}" for v in values)
    row += f"{stats.outliers:>10}{stats.ops:>8.4f}{stats.rounds:>8}"
    row += f"{metadata.iterations:>12}"
    rule = "-" * len(header)
    text = "\n".join(
        [
            f"KiCad {pcbnew.Version()}, geometry: {GEOMETRY.name}",
            rule,
            header,
            rule,
            row,
            rule,
            "",
            "Legend:",
            "  Outliers: 1 Standard Deviation from Mean; 1.5 IQR (InterQuartile "
            "Range) from 1st Quartile and 3rd Quartile.",
            "  OPS: Operations Per Second, computed as 1 / Mean",
        ]
    )
    return f"<pre>{escape(text)}</pre>"


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    pytest_html = item.config.pluginmanager.getplugin("html")
    outcome = yield
    report = outcome.get_result()
    extras = getattr(report, "extras", [])

    if report.when == "call" and not report.skipped:
        if tmpdir := item.funcargs.get("tmpdir"):
            images = glob.glob(f"{tmpdir}/report/*png") + glob.glob(
                f"{tmpdir}/report/*svg"
            )
            for f in images:
                render = image_to_base64(f)
                extras.append(pytest_html.extras.image(render))
            urls = glob.glob(f"{tmpdir}/report/*url")
            for url in urls:
                with open(url, "r") as f:
                    extras.append(pytest_html.extras.url(f.read()))
        benchmark = item.funcargs.get("benchmark")
        # `stats` stays None when benchmarks are disabled (the default)
        if benchmark is not None and getattr(benchmark, "stats", None) is not None:
            extras.append(
                pytest_html.extras.html(
                    benchmark_table_html(item.name, benchmark.stats)
                )
            )
        report.extras = extras


class LinuxVirtualScreenManager:
    def __enter__(self):
        self.display = SmartDisplay(backend="xvfb", size=(960, 960))
        self.display.start()
        return self

    def __exit__(self, *exc):
        self.display.stop()
        return False

    def screenshot(self, window_name, path):
        try:
            img = self.display.waitgrab(timeout=5)
            img.save(path)
            return True
        except DisplayTimeoutError as err:
            logger.error(err)
            return False


def find_window(name):
    if sys.platform != "win32":
        return None
    user32 = ctypes.windll.user32
    return user32.FindWindowW(None, name)


def get_window_position(window_handle) -> Union[None, Tuple[int, int, int, int]]:
    if sys.platform != "win32":
        return None
    dwmapi = ctypes.windll.dwmapi
    # based on https://stackoverflow.com/a/67137723
    rect = RECT()
    DMWA_EXTENDED_FRAME_BOUNDS = 9
    dwmapi.DwmGetWindowAttribute(
        HWND(window_handle),
        DWORD(DMWA_EXTENDED_FRAME_BOUNDS),
        ctypes.byref(rect),
        ctypes.sizeof(rect),
    )
    return (rect.left, rect.top, rect.right, rect.bottom)


class HostScreenManager:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def screenshot(self, window_name, path):
        try:
            time.sleep(1)
            window_handle = find_window(window_name)
            window_rect = get_window_position(window_handle)
            img = ImageGrab.grab()
            if window_rect:
                img_width, img_height = img.size
                x1, y1, x2, y2 = window_rect

                # Clamp coordinates within image bounds
                x1, y1 = max(0, x1), max(0, y1)
                x2, y2 = min(img_width, x2), min(img_height, y2)

                if x1 < x2 and y1 < y2:
                    img = img.crop((x1, y1, x2, y2))
                else:
                    logger.warning(
                        f"Can't crop image of size {img_width}x{img_height} "
                        f"to rectangle ({x1},{y1},{x2},{y2})"
                    )
            img.save(path)
            return True
        except Exception as err:
            logger.error(err)
            return False


def is_xvfb_avaiable() -> bool:
    try:
        p = subprocess.Popen(
            ["Xvfb", "-help"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            shell=False,
        )
        _, _ = p.communicate()
        exit_code = p.returncode
        return exit_code == 0
    except FileNotFoundError:
        logger.warning("Xvfb was not found")
    return False


def get_screen_manager():
    if sys.platform == "linux":
        if is_xvfb_avaiable():
            return LinuxVirtualScreenManager()
        else:
            return HostScreenManager()
    elif sys.platform == "win32":
        return HostScreenManager()
    else:
        pytest.skip(f"Platform '{sys.platform}' is not supported")


@pytest.fixture
def screen_manager():
    return get_screen_manager()


def filter_kiacd10_errs(errs):
    if KICAD_VERSION < (10, 0, 0):
        return errs
    # on KiCad 10.0.0 release there are:
    # 'assert "m_choices.GetCount() > 0" failed in PROPERTY_ENUM(): No enum choices'
    # error prints, ignore them
    if isinstance(errs, bytes):
        errs = errs.decode("utf-8", errors="ignore")
    pattern = re.compile(r"No enum choices defined")
    filtered_errs = "\n".join(
        line for line in errs.splitlines() if not pattern.search(line)
    )
    return filtered_errs


def filter_known_errs(errs):
    """Filter known-harmless assertion prints that vary by platform/version."""
    if isinstance(errs, bytes):
        errs = errs.decode("utf-8", errors="ignore")
    patterns = []
    if KICAD_VERSION >= (10, 0, 0):
        # 'assert "m_choices.GetCount() > 0" failed in PROPERTY_ENUM(): No enum choices'
        patterns.append(re.compile(r"No enum choices defined"))
    if sys.platform == "darwin":
        # 'assert ""traits"" failed in Get(): create wxApp before calling this'
        patterns.append(re.compile(r"create wxApp before calling this"))
    if not patterns:
        return errs
    return "\n".join(
        line for line in errs.splitlines() if not any(p.search(line) for p in patterns)
    )


def assert_no_kicad_assertion_errors(output: str) -> None:
    """Assert that the subprocess output contains no KiCad C++ assertion failures.

    KiCad assertion failures have the form:
      path/to/file.cpp(lineno): assert "condition" failed in Function(): message

    On Linux these are non-fatal (execution continues) but on Windows they
    raise an error popup, so they must be treated as hard failures.
    Known-harmless assertions are filtered before checking.
    """
    filtered = filter_known_errs(output)
    pattern = re.compile(r': assert ".*" failed in ')
    failed = [line for line in filtered.splitlines() if pattern.search(line)]
    assert not failed, "KiCad assertion failures detected:\n" + "\n".join(failed)
