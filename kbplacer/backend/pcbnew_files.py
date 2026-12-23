# SPDX-FileCopyrightText: 2026 adamws <adamws@users.noreply.github.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Reads and writes files of templates with `pcbnew` module of KiCad 10, for the IPC
backend. API of that version works only with the board which is open in the window.

It is a separate script because `pcbnew` can't be used in the same process as the dialog.
Must not import anything from kbplacer.

    pcbnew_files.py read BOARD RESULT.json
    pcbnew_files.py write TEMPLATE.json SOURCE_BOARD RESULT_BOARD
"""

import json
import os
import sys

# directory of this file, its modules must not be mistaken for others
del sys.path[0]

import pcbnew  # noqa: E402

# layers in the API: F_Cu is 3, In1_Cu is 4 ... B_Cu is 34
API_F_CU, API_B_CU = 3, 34


def to_api_layer(layer: int) -> int:
    if layer == pcbnew.B_Cu:
        return API_B_CU
    return API_F_CU if layer == pcbnew.F_Cu else (layer - pcbnew.In1_Cu) // 2 + 4


def from_api_layer(layer: int) -> int:
    if layer == API_B_CU:
        return pcbnew.B_Cu
    return pcbnew.F_Cu if layer == API_F_CU else (layer - 4) * 2 + pcbnew.In1_Cu


def read_footprint(footprint) -> dict:
    identifier = footprint.GetFPID()
    return {
        "id": footprint.m_Uuid.AsString(),
        "reference": footprint.GetReference(),
        "value": footprint.GetValue(),
        "library": str(identifier.GetLibNickname()),
        "name": str(identifier.GetLibItemName()),
        "position": list(footprint.GetPosition()),
        "angle": footprint.GetOrientationDegrees(),
        "flipped": footprint.IsFlipped(),
        "pads": [
            {
                "id": pad.m_Uuid.AsString(),
                "number": pad.GetNumber(),
                "position": list(pad.GetPosition()),
                "net": pad.GetNetname(),
            }
            for pad in footprint.Pads()
        ],
    }


def read_track(track) -> dict:
    result = {
        "id": track.m_Uuid.AsString(),
        "kind": "segment",
        "start": list(track.GetStart()),
        "end": list(track.GetEnd()),
        "layer": to_api_layer(track.GetLayer()),
        "net": track.GetNetname(),
    }
    if track.Type() == pcbnew.PCB_VIA_T:
        result["kind"] = "via"
        result["layer"] = to_api_layer(track.TopLayer())
        result["bottom_layer"] = to_api_layer(track.BottomLayer())
        result["width"] = track.GetWidth(track.TopLayer())
        result["drill"] = track.GetDrillValue()
        result["is_through"] = track.GetViaType() == pcbnew.VIATYPE_THROUGH
        return result
    result["width"] = track.GetWidth()
    if track.Type() == pcbnew.PCB_ARC_T:
        result["kind"] = "arc"
        result["mid"] = list(track.GetMid())
    return result


def read(path: str) -> dict:
    board = pcbnew.LoadBoard(path)
    return {
        "nets": [str(name) for name in board.GetNetsByName()],
        "footprints": [read_footprint(f) for f in board.GetFootprints()],
        "tracks": [read_track(t) for t in board.GetTracks()],
    }


def make_footprint(source, data: dict):
    footprint = source.Duplicate(False).Cast()
    footprint.SetReference(data["reference"])
    if footprint.IsFlipped() != data["flipped"]:
        footprint.Flip(footprint.GetPosition(), pcbnew.FLIP_DIRECTION_TOP_BOTTOM)
    footprint.SetOrientationDegrees(data["angle"])
    footprint.SetPosition(pcbnew.VECTOR2I(*data["position"]))
    return footprint


def make_track(board, data: dict):
    if data["kind"] == "via":
        track = pcbnew.PCB_VIA(board)
        track.SetWidth(data["width"])
        track.SetDrill(data["drill"])
        if not data["is_through"]:
            track.SetViaType(pcbnew.VIATYPE_BLIND)
            track.SetLayerPair(
                from_api_layer(data["layer"]), from_api_layer(data["bottom_layer"])
            )
        track.SetPosition(pcbnew.VECTOR2I(*data["start"]))
        return track
    if data["kind"] == "arc":
        track = pcbnew.PCB_ARC(board)
        track.SetMid(pcbnew.VECTOR2I(*data["mid"]))
    else:
        track = pcbnew.PCB_TRACK(board)
    track.SetStart(pcbnew.VECTOR2I(*data["start"]))
    track.SetEnd(pcbnew.VECTOR2I(*data["end"]))
    track.SetWidth(data["width"])
    track.SetLayer(from_api_layer(data["layer"]))
    return track


def write(template: dict, source_path: str, path: str) -> None:
    source = pcbnew.LoadBoard(source_path)
    footprints = {f.m_Uuid.AsString(): f for f in source.GetFootprints()}
    board = pcbnew.NewBoard(path)
    # there is no other way to have a new board without project
    os.remove(os.path.splitext(path)[0] + ".kicad_pro")

    nets = {}
    for name in template["nets"]:
        nets[name] = pcbnew.NETINFO_ITEM(board, name)
        board.Add(nets[name])
    for data in template["footprints"]:
        footprint = make_footprint(footprints[data["source"]], data)
        board.Add(footprint)
        for pad, net in zip(footprint.Pads(), data["pad_nets"]):
            if net:
                pad.SetNet(nets[net])
            else:
                pad.SetNetCode(0)
    for data in template["tracks"]:
        track = make_track(board, data)
        board.Add(track)
        if data["net"]:
            track.SetNet(nets[data["net"]])
    pcbnew.SaveBoard(path, board, aSkipSettings=True)


if __name__ == "__main__":
    if sys.argv[1] == "read":
        content = read(sys.argv[2])
        with open(sys.argv[3], "w", encoding="utf-8") as f:
            json.dump(content, f)
    else:
        with open(sys.argv[2], encoding="utf-8") as f:
            content = json.load(f)
        write(content, *sys.argv[3:])
