# SPDX-FileCopyrightText: 2026 adamws <adamws@users.noreply.github.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""KiCad < 11, through the SWIG ``pcbnew`` module. Differences between these versions
stay here."""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any, List, Optional, Sequence

import pcbnew

from ..kicad_version import KICAD_VERSION

logger = logging.getLogger(__name__)

Vector = pcbnew.VECTOR2I
F_CU = pcbnew.F_Cu
B_CU = pcbnew.B_Cu


def ensure_swig_iterator_next() -> None:
    """Some pcbnew builds (generated with newer SWIG) do not define legacy
    `SwigPyIterator.next`, which KiCad's own container `__iter__` implementations
    still call (for example `BOARD.GetTracks()` fails with "'SwigPyIterator'
    object has no attribute 'next'"). Every kbplacer module iterating KiCad
    containers imports this module, so patching the class at import is enough.
    """
    swig_iterator = getattr(pcbnew, "SwigPyIterator", None)
    if swig_iterator is not None and not hasattr(swig_iterator, "next"):
        swig_iterator.next = swig_iterator.__next__


ensure_swig_iterator_next()


def _native_vector(x: int, y: int) -> Any:
    """What setters of items accept"""
    if KICAD_VERSION < (7, 0, 0):
        return pcbnew.wxPoint(x, y)
    return pcbnew.VECTOR2I(x, y)


# boards


def load_board(path: str) -> pcbnew.BOARD:
    return pcbnew.LoadBoard(path)


def load_template(path: str) -> pcbnew.BOARD:
    """Board to be only read, it does not replace the one open in KiCad"""
    if KICAD_VERSION >= (8, 0, 0):
        return pcbnew.PCB_IO_MGR.Load(pcbnew.PCB_IO_MGR.KICAD_SEXP, path)
    return pcbnew.IO_MGR.Load(pcbnew.IO_MGR.KICAD_SEXP, path)


def create_board(path: Optional[str] = None) -> pcbnew.BOARD:
    """New board, without `path` it is not meant to be saved"""
    if path is None:
        return pcbnew.CreateEmptyBoard()
    # use `NewBoard` over `CreateNewBoard` because it respects netclass
    # settings from .kicad_pro file if it already exist
    return pcbnew.NewBoard(path)


def save_board(board: pcbnew.BOARD, path: str) -> None:
    pcbnew.Refresh()
    pcbnew.SaveBoard(path, board)


def save_template(
    path: str, footprints: Sequence[pcbnew.FOOTPRINT], tracks: Sequence[Any]
) -> None:
    """Save items, which are not on any board, as a new board without project"""
    # can't use `CreateEmptyBoard` when running inside KiCad.
    # We want new board file but without new project file,
    # looks like this is not possible with pcbnew API.
    # So create board with project
    board = pcbnew.NewBoard(path)
    # and delete project file
    os.remove(Path(path).with_suffix(".kicad_pro"))

    pads = [p for f in footprints for p in f.Pads()]
    for p in pads:
        if p.GetNetCode() != 0:
            logger.info(f"Adding net {p.GetNetname()} with netcode {p.GetNetCode()}")
            # adding nets to new board will get them new autoassigned netcodes
            # (the one set at `NETINFO_ITEM` constructor will be discarded)
            net = pcbnew.NETINFO_ITEM(board, p.GetNetname(), -1)
            board.Add(net)

    nets = board.GetNetsByName()
    # synchronize net codes
    for p in pads:
        if p.GetNetCode() != 0:
            before = p.GetNetCode()
            p.SetNet(nets[p.GetNetname()])
            logger.info(
                f"Updating pad '{p.GetParentAsString()}:{p.GetPadName()}' "
                f"net {p.GetNetname()} netcode: {before} -> {p.GetNetCode()}"
            )

    for item in [*footprints, *tracks]:
        board.Add(item)
    pcbnew.SaveBoard(path, board, aSkipSettings=True)


def get_board_path(board: pcbnew.BOARD) -> str:
    return board.GetFileName()


def get_footprints(board: pcbnew.BOARD) -> List[pcbnew.FOOTPRINT]:
    return list(board.GetFootprints())


def find_footprint(board: pcbnew.BOARD, reference: str) -> Optional[pcbnew.FOOTPRINT]:
    return board.FindFootprintByReference(reference)


def get_tracks(board: pcbnew.BOARD) -> List[pcbnew.PCB_TRACK]:
    """Tracks, arcs and vias"""
    return list(board.GetTracks())


def get_sorted_pads(board: pcbnew.BOARD) -> List[pcbnew.PAD]:
    """Pads sorted by X, then by Y coordinate"""
    pads = pcbnew.PADS_VEC()
    board.GetSortedPadListByXthenYCoord(pads)
    return list(pads)


def get_selected_footprints(board: pcbnew.BOARD) -> List[pcbnew.FOOTPRINT]:
    """Selected in KiCad's window"""
    if KICAD_VERSION < (7, 0, 0):
        return []
    selection = [i.Cast() for i in pcbnew.GetCurrentSelection()]
    footprints = [i for i in selection if isinstance(i, pcbnew.FOOTPRINT)]
    if selection and not footprints:
        logger.info("No footprints selected")
    return footprints


def add_item(board: pcbnew.BOARD, item: pcbnew.BOARD_ITEM) -> None:
    board.Add(item)


def remove_item(board: pcbnew.BOARD, item: pcbnew.BOARD_ITEM) -> None:
    board.RemoveNative(item)


def get_layer_name(board: pcbnew.BOARD, layer: int) -> str:
    return board.GetLayerName(layer)


def create_net(board: pcbnew.BOARD, name: str) -> pcbnew.NETINFO_ITEM:
    # Use -1 for netcode - it will be auto-assigned when added to board
    net = pcbnew.NETINFO_ITEM(board, name, -1)
    if KICAD_VERSION < (8, 0, 0):
        board.GetNetInfo().AppendNet(net)
    board.Add(net)
    return net


def get_track_width(board: pcbnew.BOARD, item: pcbnew.BOARD_CONNECTED_ITEM) -> int:
    """Width of tracks according to the netclass of `item`"""
    netclass_name = item.GetNetClassName()
    if KICAD_VERSION < (7, 0, 0):
        netclasses = board.GetNetClasses()
        netclass = netclasses.Find(netclass_name) or netclasses.Find("Default")
        # on KiCad 6.0.11 `netclass.GetName()` for Default netclass
        # ends with segmentation fault
        netclass_str = f"{netclass}"
    else:
        # workaround, see https://gitlab.com/kicad/code/kicad/-/issues/18609
        try:
            netclass = board.GetNetClasses()[netclass_name]
        except IndexError:
            # may happen when item has no net assigned yet or netclass is
            # equal "Default" (which is not a part of GetNetClasses collection)
            netclass = board.GetAllNetClasses()["Default"]
        netclass_str = netclass.GetName()
    track_width = netclass.GetTrackWidth()
    logger.debug(f"Netclass: {netclass_str}, track width: {track_width}")
    return track_width


def add_edge_segment(
    board: pcbnew.BOARD, start: Sequence[int], end: Sequence[int], width: int
) -> None:
    """Add a straight part of the board outline"""
    segment = pcbnew.PCB_SHAPE(board)
    segment.SetShape(pcbnew.SHAPE_T_SEGMENT)
    segment.SetLayer(pcbnew.Edge_Cuts)
    segment.SetStart(_native_vector(*start))
    segment.SetEnd(_native_vector(*end))
    segment.SetWidth(width)
    board.Add(segment)


# any item


def get_id(item: pcbnew.BOARD_ITEM) -> str:
    return item.m_Uuid.AsString()


def get_position(item: pcbnew.BOARD_ITEM) -> pcbnew.VECTOR2I:
    position = item.GetPosition()
    if KICAD_VERSION < (7, 0, 0):
        return pcbnew.VECTOR2I(position)
    return position


def move(item: pcbnew.BOARD_ITEM, offset: pcbnew.VECTOR2I) -> None:
    item.Move(_native_vector(offset.x, offset.y))


def rotate(
    item: pcbnew.BOARD_ITEM,
    rotation_reference: pcbnew.VECTOR2I,
    angle: float,
) -> None:
    """Positive angle is clockwise"""
    center = _native_vector(rotation_reference.x, rotation_reference.y)
    if KICAD_VERSION < (7, 0, 0):
        item.Rotate(center, angle * -10)
    else:
        item.Rotate(center, pcbnew.EDA_ANGLE(angle * -1, pcbnew.DEGREES_T))


def get_layer(item: pcbnew.BOARD_ITEM) -> int:
    return item.GetLayer()


def is_on_layer(item: pcbnew.BOARD_ITEM, layer: int) -> bool:
    return item.IsOnLayer(layer)


# pads and tracks


def get_net_code(item: pcbnew.BOARD_CONNECTED_ITEM) -> int:
    """0 when not connected"""
    return item.GetNetCode()


def set_net_code(item: pcbnew.BOARD_CONNECTED_ITEM, net_code: int) -> None:
    item.SetNetCode(net_code)


def get_net_name(item: pcbnew.BOARD_CONNECTED_ITEM) -> str:
    return item.GetNetname()


def get_net(item: pcbnew.BOARD_CONNECTED_ITEM) -> pcbnew.NETINFO_ITEM:
    return item.GetNet()


def set_net(item: pcbnew.BOARD_CONNECTED_ITEM, net: pcbnew.NETINFO_ITEM) -> None:
    item.SetNet(net)


def get_clearance(
    i1: pcbnew.BOARD_CONNECTED_ITEM, i2: pcbnew.BOARD_CONNECTED_ITEM
) -> int:
    if KICAD_VERSION < (7, 0, 0):
        # workaround for bug in KiCad 6.x python wrapper:
        import _pcbnew  # noqa: PLC0415

        def _own_clearance(item: pcbnew.BOARD_CONNECTED_ITEM) -> int:
            if item.Type() == pcbnew.PCB_PAD_T:
                return _pcbnew.PAD_GetOwnClearance(item, item.GetLayer())
            else:
                return _pcbnew.BOARD_CONNECTED_ITEM_GetOwnClearance(
                    item, item.GetLayer()
                )

        return max(_own_clearance(i1), _own_clearance(i2))
    else:
        return max(i1.GetOwnClearance(i1.GetLayer()), i2.GetOwnClearance(i2.GetLayer()))


def get_connectivity_key(item: pcbnew.BOARD_CONNECTED_ITEM) -> int:
    """`Item.key` of :func:`connectivity_items`"""
    return int(item.this)


# footprints


def load_footprint(
    library_path: str, name: str, nickname: str
) -> Optional[pcbnew.FOOTPRINT]:
    """Footprint from `.pretty` directory, `nickname` is how the library is called in
    KiCad"""
    # The pcbnew.FootprintLoad leaks memory [1].
    # Treating all versions before 10.0.0 but after introduction
    # of PCB_IO_KICAD_SEXPR as potentially broken
    # [1] https://gitlab.com/kicad/code/kicad/-/issues/22526
    if KICAD_VERSION >= (8, 0, 0) and KICAD_VERSION < (10, 0, 0):
        sexpr = pcbnew.PCB_IO_KICAD_SEXPR()
        footprint = sexpr.FootprintLoad(library_path, name)
    else:
        footprint = pcbnew.FootprintLoad(library_path, name)
    if footprint is not None:
        # KiCad leaves nickname empty
        footprint.SetFPID(pcbnew.LIB_ID(nickname, name))
    return footprint


def duplicate_footprint(footprint: pcbnew.FOOTPRINT) -> pcbnew.FOOTPRINT:
    duplicate = None
    if KICAD_VERSION < (10, 0, 0):
        duplicate = footprint.Duplicate()
    else:
        duplicate = footprint.Duplicate(False)
    if duplicate is None:
        msg = f"Failed to duplicate footprint {footprint.GetReference()}"
        raise RuntimeError(msg)
    return pcbnew.Cast_to_FOOTPRINT(duplicate)


def get_reference(footprint: pcbnew.FOOTPRINT) -> str:
    return footprint.GetReference()


def set_reference(footprint: pcbnew.FOOTPRINT, value: str) -> None:
    footprint.SetReference(value)


def set_value(footprint: pcbnew.FOOTPRINT, value: str) -> None:
    footprint.SetValue(value)


def get_library_id(footprint: pcbnew.FOOTPRINT) -> str:
    """NICKNAME:NAME"""
    fpid = footprint.GetFPID()
    return f"{fpid.GetLibNickname()}:{fpid.GetLibItemName()}"


def set_position(footprint: pcbnew.FOOTPRINT, position: pcbnew.VECTOR2I) -> None:
    footprint.SetPosition(_native_vector(position.x, position.y))


def get_orientation(footprint: pcbnew.FOOTPRINT) -> float:
    return footprint.GetOrientationDegrees()


def is_flipped(footprint: pcbnew.FOOTPRINT) -> bool:
    return footprint.IsFlipped()


def flip(footprint: pcbnew.FOOTPRINT) -> None:
    """Move to the other side, turning over the horizontal axis"""
    position = footprint.GetPosition()
    footprint.Flip(position, False)
    if KICAD_VERSION >= (9, 0, 0):
        rotate(footprint, position, 180)


def get_pads(footprint: pcbnew.FOOTPRINT) -> List[pcbnew.PAD]:
    return list(footprint.Pads())


def find_pad(footprint: pcbnew.FOOTPRINT, number: str) -> Optional[pcbnew.PAD]:
    return footprint.FindPadByNumber(number)


# pads


def get_pad_number(pad: pcbnew.PAD) -> str:
    return pad.GetNumber()


def get_pad_footprint(pad: pcbnew.PAD) -> pcbnew.FOOTPRINT:
    parent = pad.GetParent()
    if KICAD_VERSION >= (8, 0, 0):
        return pcbnew.Cast_to_FOOTPRINT(parent)
    return parent


def get_parent_id(pad: pcbnew.PAD) -> str:
    return pad.GetParentAsString()


def get_pad_orientation(pad: pcbnew.PAD) -> float:
    orientation = pad.GetOrientation()
    if hasattr(orientation, "AsDegrees"):
        return orientation.AsDegrees()
    return orientation / 10  # KiCad 6 uses tenths of degree


def get_pad_attribute(pad: pcbnew.PAD) -> str:
    return {
        pcbnew.PAD_ATTRIB_PTH: "PTH",
        pcbnew.PAD_ATTRIB_SMD: "SMD",
        pcbnew.PAD_ATTRIB_CONN: "CONN",
        pcbnew.PAD_ATTRIB_NPTH: "NPTH",
    }.get(pad.GetAttribute(), str(pad.GetAttribute()))


def set_pin_function(pad: pcbnew.PAD, value: str) -> None:
    pad.SetPinFunction(value)


def get_copper_layers(pad: pcbnew.PAD) -> List[int]:
    return list(pad.GetLayerSet().CuStack())


def is_layer_enabled(board: pcbnew.BOARD, layer: int) -> bool:
    return board.IsLayerEnabled(layer)


def is_inside_pad(pad: pcbnew.PAD, point: Any) -> bool:
    return pad.HitTest(point)


# tracks, arcs and vias


def new_track(  # noqa: PLR0913
    board: pcbnew.BOARD,
    start: pcbnew.VECTOR2I,
    end: pcbnew.VECTOR2I,
    *,
    layer: int,
    width: int,
    net_code: int = 0,
) -> pcbnew.PCB_TRACK:
    """Track which is not on the board yet"""
    track = pcbnew.PCB_TRACK(board)
    track.SetWidth(width)
    track.SetLayer(layer)
    if net_code:
        track.SetNetCode(net_code)
    track.SetStart(_native_vector(start.x, start.y))
    track.SetEnd(_native_vector(end.x, end.y))
    return track


def new_via(
    board: pcbnew.BOARD, position: pcbnew.VECTOR2I, *, diameter: int, drill: int
) -> pcbnew.PCB_VIA:
    """Through via which is not on the board yet"""
    via = pcbnew.PCB_VIA(board)
    via.SetViaType(pcbnew.VIATYPE_THROUGH)
    via.SetLayerPair(pcbnew.F_Cu, pcbnew.B_Cu)
    via.SetPosition(_native_vector(position.x, position.y))
    via.SetWidth(diameter)
    via.SetDrill(drill)
    return via


def duplicate_track(item: pcbnew.PCB_TRACK) -> pcbnew.PCB_TRACK:
    if KICAD_VERSION >= (10, 0, 0):
        parent_group = item.GetParentGroup()
        if parent_group:
            item.SetParentGroup(None)
        dup = item.Duplicate()
        if parent_group:
            item.SetParentGroup(parent_group)
    else:
        dup = item.Duplicate()
    return dup


def is_via(track: pcbnew.PCB_TRACK) -> bool:
    return track.Type() == pcbnew.PCB_VIA_T


def is_arc(track: pcbnew.PCB_TRACK) -> bool:
    return track.Type() == pcbnew.PCB_ARC_T


def is_through_via(via: pcbnew.PCB_TRACK) -> bool:
    return pcbnew.Cast_to_PCB_VIA(via).GetViaType() == pcbnew.VIATYPE_THROUGH


def get_start(track: pcbnew.PCB_TRACK) -> pcbnew.VECTOR2I:
    return track.GetStart()


def get_end(track: pcbnew.PCB_TRACK) -> pcbnew.VECTOR2I:
    return track.GetEnd()


def get_width(track: pcbnew.PCB_TRACK) -> int:
    """Diameter in case of via"""
    # since KiCad 9 vias have padstacks, size without layer argument is deprecated
    if is_via(track) and KICAD_VERSION >= (9, 0, 0):
        return pcbnew.Cast_to_PCB_VIA(track).GetWidth(pcbnew.F_Cu)
    return track.GetWidth()


def get_drill(via: pcbnew.PCB_TRACK) -> int:
    return pcbnew.Cast_to_PCB_VIA(via).GetDrillValue()


def move_to_net_of_board(board: pcbnew.BOARD, track: pcbnew.PCB_TRACK) -> None:
    """Prepare track from other board. Net codes might be different there, names must
    match"""
    net_name, net_code = track.GetNetname(), track.GetNetCode()
    net = board.GetNetsByName()[net_name]
    logger.info(
        f"Cloning track from template: {net_name}:{net_code}"
        f"-> {net.GetNetname()}:{net.GetNetCode()}",
    )
    track.SetNet(net)
