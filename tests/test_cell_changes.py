import copy
import json

import jsonschema
import pytest

from virtuoso_workbench import server
from virtuoso_workbench.checks import check_preview
from virtuoso_workbench.orientation import ORIENTATIONS
from virtuoso_workbench.requests import RequestError, apply_changes, validate_changes


def move(name="MN1", start=None, end=None):
    return {"op": "move-instance", "instance": name, "from_xy": start or [-4, -1], "to_xy": end or [3, 4]}


def rotate(name="MN1", start="R0", end="R90"):
    return {"op": "set-orientation", "instance": name, "from_orientation": start, "to_orientation": end}


def connect():
    return {
        "op": "connect",
        "endpoints": [{"instance": "MN1", "terminal": "G"}, {"instance": "MN2", "terminal": "G"}],
        "points": [[-5.7, -1], [5.7, -1]],
    }


@pytest.mark.parametrize(
    "change",
    [
        move(),
        rotate(),
        connect(),
        {
            "op": "add-instance",
            "name": "NEW",
            "library": "generic",
            "cell": "nmos",
            "view": "symbol",
            "parameters": {},
            "xy": [1, 2],
            "orientation": "MYR90",
        },
    ],
)
def test_new_changes_schema_and_preview(demo, change):
    schema = json.loads((server.ROOT / "schemas/design-request-v1.json").read_text())
    validated = validate_changes([change], demo)
    jsonschema.Draft202012Validator({"$ref": "#/$defs/change", "$defs": schema["$defs"]}).validate(validated[0])
    payload = {
        "target": {k: demo[k] for k in ("source", "library", "cell", "view")},
        "revision": server.revision(demo),
        "changes": validated,
    }
    assert check_preview(payload, demo)["ok"]


def test_move_rotate_preserves_wires_and_transforms_pins(demo):
    original = copy.deepcopy(demo)
    _, result = apply_changes([move(), rotate()], demo)
    selected = next(instance for instance in result["instances"] if instance["name"] == "MN1")
    assert selected["xy"] == [3, 4] and selected["orientation"] == "R90"
    assert selected["terminals"][0]["xy"] == pytest.approx([1.3, 4])
    assert result["wires"] == demo["wires"] and demo == original
    with pytest.raises(RequestError, match="current instance position"):
        validate_changes([move(), move()], demo)
    with pytest.raises(RequestError, match="orientation"):
        validate_changes([rotate(), rotate()], demo)


@pytest.mark.parametrize("orientation", list(ORIENTATIONS))
def test_each_orientation_transforms_source_anchors(demo, orientation):
    selected = next(instance for instance in demo["instances"] if instance["name"] == "MN1")
    selected["terminals"][0]["source_pin_anchors"] = [selected["terminals"][0]["xy"][:]]
    _, result = apply_changes([rotate(end=orientation)], demo)
    rotated = next(instance for instance in result["instances"] if instance["name"] == "MN1")
    matrix = ORIENTATIONS[orientation]
    expected = [-4 + matrix[0][1] * 1.7, -1 + matrix[1][1] * 1.7]
    assert rotated["terminals"][0]["xy"] == pytest.approx(expected)
    assert rotated["terminals"][0]["source_pin_anchors"][0] == pytest.approx(expected)


def test_add_then_move_rotate_connect_and_remove(demo):
    added = {
        "op": "add-instance",
        "name": "NEW",
        "library": "synthetic",
        "cell": "device",
        "parameters": {},
        "xy": [0, 0],
        "orientation": "R90",
    }
    connected = {**connect(), "endpoints": [{"instance": "NEW", "terminal": "G"}, {"instance": "MN1", "terminal": "G"}]}
    changes = [added, move("NEW", [0, 0], [1, 2]), rotate("NEW", "R90", "R180"), connected]
    normalized, working = apply_changes(changes, demo, lambda change: ["G"])
    assert normalized[-1]["outcome"] == "attach-to-existing-net"
    assert working["wires"][-1]["points"] == connected["points"]
    validate_changes(changes + [{"op": "remove-instance", "name": "NEW"}], demo, lambda change: ["G"])
    with pytest.raises(ValueError):
        validate_changes(changes, demo, lambda change: ["D"])
    _, preview = apply_changes(changes, demo, preview=True)
    assert preview["instances"][-1]["orientation"] == "R180"


@pytest.mark.parametrize(
    "later",
    [
        move(),
        rotate(),
        {"op": "flip-horizontal", "instance": "MN1", "from_orientation": "R0", "to_orientation": "MY"},
        {"op": "remove-instance", "name": "MN1"},
        {"op": "set-parameters", "instance": "MN1", "parameters": {}},
        {"op": "disconnect", "instance": "MN1", "terminal": "G"},
        connect(),
        {"op": "add-instance", "name": "MN1", "library": "generic", "cell": "nmos", "parameters": {}},
    ],
)
def test_operations_after_removal_are_rejected(demo, later):
    for preview in (False, True):
        with pytest.raises(ValueError):
            apply_changes([{"op": "remove-instance", "name": "MN1"}, later], demo, preview=preview)


def test_remove_wire_exact_match_and_one_duplicate_at_a_time(demo):
    wire = copy.deepcopy(demo["wires"][0])
    demo["wires"].append(copy.deepcopy(wire))
    change = {"op": "remove-wire", **wire}
    schema = json.loads((server.ROOT / "schemas/design-request-v1.json").read_text())
    jsonschema.Draft202012Validator({"$ref": "#/$defs/change", "$defs": schema["$defs"]}).validate(change)
    _, working = apply_changes([change], demo)
    assert working["wires"].count(wire) == 1
    _, working = apply_changes([change, change], demo)
    assert wire not in working["wires"]
    with pytest.raises(RequestError, match="wire figure"):
        validate_changes([change, change, change], demo)
    for incorrect in [{**change, "net": "OTHER"}, {**change, "points": [[1, 2], [3, 4]]}]:
        with pytest.raises(RequestError, match="wire figure"):
            validate_changes([incorrect], demo)
    payload = {
        "target": {k: demo[k] for k in ("source", "library", "cell", "view")},
        "revision": server.revision(demo),
        "changes": [change],
    }
    assert check_preview(payload, demo)["ok"]


def test_remove_wire_uses_snapshot_identity_after_a_net_merge(demo):
    wire = copy.deepcopy(demo["wires"][4])
    merge = {
        "op": "connect",
        "endpoints": [{"instance": "MN1", "terminal": "D"}, {"instance": "MP2", "terminal": "D"}],
        "net": "JOINED",
    }
    _, working = apply_changes([merge, {"op": "remove-wire", **wire}], demo)
    assert len(working["wires"]) == len(demo["wires"]) - 1
    assert not any(entry["points"] == wire["points"] for entry in working["wires"])


@pytest.mark.parametrize("value", [None, True, float("nan"), float("inf"), -1000001, 1000001, "1", 10**1000])
@pytest.mark.parametrize("kind", ["move", "route", "placement", "remove-wire"])
def test_coordinate_limits(demo, value, kind):
    change = move(end=[value, 0])
    if kind == "route":
        change = {**connect(), "points": [[0, 0], [value, 0]]}
    elif kind == "placement":
        change = {
            "op": "add-instance",
            "name": "NEW",
            "library": "generic",
            "cell": "nmos",
            "parameters": {},
            "xy": [value, 0],
        }
    elif kind == "remove-wire":
        change = {"op": "remove-wire", "net": "VDD", "points": [[0, 0], [value, 0]]}
    with pytest.raises(RequestError):
        validate_changes([change], demo)


@pytest.mark.parametrize("points", [[], [[1, 2]], [[1, 2, 3], [3, 4]], [[0, 0]] * 17])
def test_drawn_route_shape_and_length(demo, points):
    with pytest.raises(RequestError):
        validate_changes([{**connect(), "points": points}], demo)


def test_coordinate_boundaries_and_empty_preview(demo):
    assert validate_changes([move(end=[-1000000, 1000000])], demo)
    assert apply_changes([], demo, preview=True)[1] == demo
    with pytest.raises(RequestError):
        validate_changes([], demo)
