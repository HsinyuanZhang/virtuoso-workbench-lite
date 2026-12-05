import copy
import json
import sys
from pathlib import Path

import pytest

from virtuoso_workbench import cli
from virtuoso_workbench import server as app
from virtuoso_workbench.bridge_export import (
    SOURCE_TRANSFORMS,
    export_bridge_manifest,
    result_snapshot,
    snapshot_to_manifest,
    stable_json,
)
from virtuoso_workbench.edits import EditStore
from virtuoso_workbench.orientation import ORIENTATIONS


def package():
    return json.loads(Path("fixtures/demo-symbols.json").read_text())


def anchors(pkg):
    return {
        symbol["cell"]: {terminal["name"]: terminal["pin_figures"][0]["anchors"][0] for terminal in symbol["terminals"]}
        for symbol in pkg["symbols"]
    }


def terminal_point(anchor, xy, orientation):
    matrix = ORIENTATIONS[orientation]
    return [
        xy[0] + matrix[0][0] * anchor[0] + matrix[0][1] * anchor[1],
        xy[1] + matrix[1][0] * anchor[0] + matrix[1][1] * anchor[1],
    ]


def wire_path(start, end):
    if start[0] == end[0] or start[1] == end[1]:
        return [list(start), list(end)]
    return [list(start), [end[0], start[1]], list(end)]


def connect(instance, first, second, cell, xy, orientation, terminations, net=None, points=None):
    change = {
        "op": "connect",
        "endpoints": [{"instance": instance, "terminal": first}, {"instance": instance, "terminal": second}],
        "points": points
        or wire_path(
            terminal_point(terminations[cell][first], xy, orientation),
            terminal_point(terminations[cell][second], xy, orientation),
        ),
    }
    if net:
        change["net"] = net
    return change


def empty_snapshot():
    return {
        "source": "demo",
        "library": "examples",
        "cell": "sketch",
        "view": "schematic",
        "instances": [],
        "pins": [],
        "wires": [],
    }


def happy_inputs():
    pkg = package()
    terminations = anchors(pkg)
    instances = [
        ("M1", "nmos", [0, 0], "R0"),
        ("M2", "nmos", [11, 0], "MY"),
        ("M3", "pmos", [20, 0], "MX"),
        ("R1", "resistor", [30, 0], "R90"),
    ]
    changes = [
        {
            "op": "add-instance",
            "name": "M1",
            "library": "generic",
            "cell": "nmos",
            "parameters": {"w": "2u", "l": "0.1u"},
            "xy": [0, 0],
            "orientation": "R0",
        },
        {
            "op": "add-instance",
            "name": "M2",
            "library": "generic",
            "cell": "nmos",
            "parameters": {"w": "2u", "l": "0.1u"},
            "xy": [10, 0],
            "orientation": "R0",
        },
        {"op": "move-instance", "instance": "M2", "from_xy": [10, 0], "to_xy": [11, 0]},
        {"op": "flip-horizontal", "instance": "M2", "from_orientation": "R0", "to_orientation": "MY"},
        {
            "op": "add-instance",
            "name": "M3",
            "library": "generic",
            "cell": "pmos",
            "parameters": {"w": "4u", "l": "0.1u"},
            "xy": [20, 0],
            "orientation": "MX",
        },
        {
            "op": "add-instance",
            "name": "R1",
            "library": "generic",
            "cell": "resistor",
            "parameters": {"r": "1k"},
            "xy": [30, 0],
            "orientation": "R90",
        },
        {"op": "set-parameters", "instance": "M1", "parameters": {"w": "4u"}},
        {"op": "add-pin", "name": "IN", "direction": "input", "net": "IN", "xy": [-5, 0], "orientation": "R0"},
        {"op": "add-pin", "name": "OUT", "direction": "output", "net": "OUT", "xy": [5, 5], "orientation": "R90"},
        {"op": "add-pin", "name": "VDD", "direction": "inputOutput", "net": "VDD", "xy": [0, 8], "orientation": "MX"},
        connect("M1", "G", "B", "nmos", [0, 0], "R0", terminations, "IN", [[-5, 0], [-1.7, 0], [1.7, 0]]),
        connect("M1", "S", "D", "nmos", [0, 0], "R0", terminations),
        connect("M1", "S", "D", "nmos", [0, 0], "R0", terminations, points=[[0, -1.7], [0, 0]]),
    ]
    for name, cell, xy, orientation in instances[1:]:
        terminals = list(terminations[cell])
        changes.append(connect(name, terminals[0], terminals[1], cell, xy, orientation, terminations))
        if len(terminals) == 4:
            changes.append(connect(name, terminals[2], terminals[3], cell, xy, orientation, terminations))
    return pkg, terminations, instances, changes


def direct_result():
    return {
        "source": "demo",
        "library": "examples",
        "cell": "direct",
        "view": "schematic",
        "instances": [
            {
                "name": "R1",
                "library": "generic",
                "master": "resistor",
                "master_view": "symbol",
                "orientation": "R0",
                "xy": [0, 0],
                "bbox": [],
                "terminals": [
                    {"name": "A", "net": "IN", "xy": [-3, 0]},
                    {"name": "B", "net": "OUT", "xy": [3, 0]},
                ],
            }
        ],
        "pins": [
            {"name": "IN", "direction": "input", "net": "IN", "xy": [-5, 0], "orientation": "R0"},
            {"name": "OUT", "direction": "output", "net": "OUT", "xy": [5, 0], "orientation": "R0"},
        ],
        "wires": [
            {"net": "IN", "points": [[-5, 0], [-3, 0]]},
            {"net": "OUT", "points": [[3, 0], [5, 0]]},
        ],
    }


def test_happy_path_from_empty_snapshot_export():
    pkg, _, _, changes = happy_inputs()
    result = export_bridge_manifest(empty_snapshot(), changes, [pkg], output_library="outlib", output_cell="outcell")
    assert result["ok"] is True
    assert result["report"]["errors"] == []
    assert result["report"]["counts"]["instances"] == 4
    assert result["report"]["counts"]["pins"] == 3
    assert len(result["manifest"]["circuits"][0]["sourceGeometry"]["junctions"]) == 1
    devices = result["process_map"]["processes"]["workbench"]["devices"]
    assert devices["generic/nmos/symbol"]["view"] == "symbol"
    assert devices["generic/nmos/symbol"]["parameterMap"] == {"l": "l", "w": "w"}
    assert devices["generic/resistor/symbol"]["parameterMap"] == {"r": "r"}
    assert result["report"]["source"]["base_revision"] == app.revision(empty_snapshot())
    assert result["manifest"]["circuits"][0]["cellName"] == "outcell"
    assert result["process_map"]["processes"]["workbench"]["outputLibrary"] == "outlib"
    limitation = result["report"]["limitations"][0]
    assert limitation["code"] == "pin-direction-not-preserved"
    assert {pin["name"]: pin["direction"] for pin in limitation["pins"]} == {
        "IN": "input",
        "OUT": "output",
        "VDD": "inputOutput",
    }


def test_layer_two_accepts_directly_resolved_snapshot():
    result = snapshot_to_manifest(
        direct_result(), {"R1": {"r": "1k"}}, [package()], output_library="outlib", output_cell="directout"
    )
    assert result["ok"] is True
    assert result["report"]["errors"] == []
    assert result["report"]["counts"] == {
        "instances": 1,
        "pins": 2,
        "wires": 2,
        "junctions": 0,
        "nets": 2,
        "devices": 1,
        "errors": 0,
        "warnings": 0,
    }


def test_determinism_byte_identical_output_files(tmp_path):
    pkg, _, _, changes = happy_inputs()
    first = export_bridge_manifest(
        empty_snapshot(), copy.deepcopy(changes), [pkg], output_library="outlib", output_cell="outcell"
    )
    second = export_bridge_manifest(
        empty_snapshot(), copy.deepcopy(changes), [pkg], output_library="outlib", output_cell="outcell"
    )
    for key, filename in (
        ("manifest", "manifest.json"),
        ("process_map", "process-map.json"),
        ("report", "report.json"),
    ):
        left = stable_json(first[key]).encode()
        right = stable_json(second[key]).encode()
        assert left == right
        (tmp_path / filename).write_bytes(left)
        assert (tmp_path / filename).read_bytes() == right


def test_snapshot_based_remove_wire():
    pkg = package()
    snapshot = {
        "source": "demo",
        "library": "examples",
        "cell": "wired",
        "view": "schematic",
        "instances": [
            {
                "name": "R1",
                "library": "generic",
                "master": "resistor",
                "master_view": "symbol",
                "library_identity": pkg["library"]["identity"],
                "orientation": "R0",
                "xy": [0, 0],
                "bbox": [],
                "terminals": [
                    {"name": "A", "net": "N1", "xy": [-3, 0]},
                    {"name": "B", "net": "N1", "xy": [3, 0]},
                ],
            }
        ],
        "pins": [],
        "wires": [{"net": "N1", "points": [[-3, 0], [3, 0]]}],
    }
    result = export_bridge_manifest(
        snapshot,
        [{"op": "remove-wire", "net": "N1", "points": [[-3, 0], [3, 0]]}],
        [pkg],
        output_library="outlib",
        output_cell="outcell",
    )
    assert result["ok"] is True
    assert result["report"]["counts"]["wires"] == 0


def test_error_cases_are_reported_and_files_still_export():
    pkg = package()
    base = direct_result()
    cases = []

    missing = copy.deepcopy(base)
    cases.append(("missing-symbol", missing, {"R1": {}}, []))

    no_instance_xy = copy.deepcopy(base)
    no_instance_xy["instances"][0]["xy"] = None
    cases.append(("instance-without-xy", no_instance_xy, {"R1": {}}, [pkg]))

    no_pin_xy = copy.deepcopy(base)
    no_pin_xy["pins"][0].pop("xy")
    cases.append(("pin-without-xy", no_pin_xy, {"R1": {}}, [pkg]))

    wrong_pin_net = copy.deepcopy(base)
    wrong_pin_net["pins"][0]["net"] = "OTHER"
    wrong_pin_net["wires"][0]["net"] = "OTHER"
    cases.append(("pin-net-name-mismatch", wrong_pin_net, {"R1": {}}, [pkg]))

    cases.append(("ambiguous-parameter-unit", copy.deepcopy(base), {"R1": {"w": "2"}}, [pkg]))

    dangling = copy.deepcopy(base)
    dangling["wires"][0]["points"] = [[-8, 4], [-7, 4]]
    cases.append(("dangling-wire-end", dangling, {"R1": {}}, [pkg]))

    wrong_net = copy.deepcopy(base)
    wrong_net["wires"][0] = {"net": "OUT", "points": [[-3, 0], [3, 0]]}
    cases.append(("wire-endpoint-net-mismatch", wrong_net, {"R1": {}}, [pkg]))

    for code, snapshot, parameters, packages in cases:
        result = snapshot_to_manifest(snapshot, parameters, packages, output_library="outlib", output_cell="outcell")
        assert result["ok"] is False
        assert code in {error["code"] for error in result["report"]["errors"]}
        assert result["manifest"]["schema"] == "virtuoso-bridge-exact-schematic-v1"
        assert result["process_map"]["schema"] == "virtuoso-bridge-process-map-v1"


def test_demo_mn2_symbol_mismatch_is_error(demo):
    result = export_bridge_manifest(
        demo,
        [{"op": "set-parameters", "instance": "MP1", "parameters": {}}],
        [package()],
        output_library="outlib",
        output_cell="outcell",
    )
    matches = [error for error in result["report"]["errors"] if error["code"] == "symbol-mismatch"]
    assert any(error.get("instance") == "MN2" and error.get("terminal") == "G" for error in matches)


def test_missing_symbol_in_proposal_is_error():
    pkg, terminations, _, changes = happy_inputs()
    del pkg["symbols"][1:]
    for symbol in list(pkg["symbols"]):
        if symbol["cell"] != "nmos":
            pkg["symbols"].remove(symbol)
    result = export_bridge_manifest(empty_snapshot(), changes, [pkg], output_library="outlib", output_cell="outcell")
    assert result["ok"] is False
    assert "missing-symbol" in {error["code"] for error in result["report"]["errors"]}
    assert result["manifest"]["circuits"]


def test_orientation_table_round_trip_and_anchor_matrices_match_bridge():
    bridge = pytest.importorskip("virtuoso_bridge", minversion="1.0")
    from virtuoso_bridge.virtuoso.schematic.exact_geometry import orient_offset, source_orientation

    assert bridge.__version__.startswith("1.0")
    for orientation in ORIENTATIONS:
        assert source_orientation(SOURCE_TRANSFORMS[orientation]) == orientation
        for anchor in ([0, -1.7], [-1.7, 0], [3, 0], [0.25, -0.5]):
            expected = orient_offset(anchor, orientation)
            actual = terminal_point(anchor, [0, 0], orientation)
            assert actual == pytest.approx(expected)


@pytest.mark.parametrize("orientation", sorted(ORIENTATIONS))
def test_every_orientation_exports_and_plans_round_trip(orientation):
    pytest.importorskip("virtuoso_bridge", minversion="1.0")
    from virtuoso_bridge.virtuoso.schematic.manifest import (
        load_process_map,
        load_schematic_manifest,
        plan_manifest_circuit,
    )

    pkg = package()
    anchor_a = anchors(pkg)["resistor"]["A"]
    anchor_b = anchors(pkg)["resistor"]["B"]
    xy = [10, 10]
    snapshot = {
        "source": "demo",
        "library": "examples",
        "cell": "oriented",
        "view": "schematic",
        "instances": [
            {
                "name": "R1",
                "library": "generic",
                "master": "resistor",
                "master_view": "symbol",
                "orientation": orientation,
                "xy": xy,
                "bbox": [],
                "terminals": [
                    {"name": "A", "net": "N", "xy": terminal_point(anchor_a, xy, orientation)},
                    {"name": "B", "net": "N", "xy": terminal_point(anchor_b, xy, orientation)},
                ],
            }
        ],
        "pins": [],
        "wires": [],
    }
    exported = snapshot_to_manifest(snapshot, {"R1": {}}, [pkg], output_library="outlib", output_cell="outcell")
    assert exported["ok"] is True
    item = exported["manifest"]["circuits"][0]["instances"][0]
    assert item["sourceTransform"] == SOURCE_TRANSFORMS[orientation]
    manifest = load_schematic_manifest(exported["manifest"])
    process_map = load_process_map(exported["process_map"])
    _, layout = plan_manifest_circuit(manifest["circuits"][0], process_map, "workbench")
    grid = exported["process_map"]["gridUnit"]
    assert [value * grid for value in layout["placements"]["R1"]] == pytest.approx(xy, abs=1e-9)
    assert layout["orientations"]["R1"] == orientation
    for terminal, anchor in (("A", anchor_a), ("B", anchor_b)):
        expected = terminal_point(anchor, xy, orientation)
        assert [value * grid for value in layout["anchors"]["R1"][terminal]] == pytest.approx(expected, abs=1e-9)


def test_bridge_contract_plans_exact_geometry():
    pytest.importorskip("virtuoso_bridge", minversion="1.0")
    from virtuoso_bridge.virtuoso.schematic.manifest import (
        load_process_map,
        load_schematic_manifest,
        plan_manifest_circuit,
    )

    pkg, terminations, instances, changes = happy_inputs()
    snapshot = empty_snapshot()
    exported = export_bridge_manifest(snapshot, changes, [pkg], output_library="outlib", output_cell="outcell")
    assert exported["ok"] is True
    manifest = load_schematic_manifest(exported["manifest"])
    process_map = load_process_map(exported["process_map"])
    prepared, layout = plan_manifest_circuit(manifest["circuits"][0], process_map, "workbench")
    assert {item["targetLibrary"] for item in prepared["instances"]} == {"generic"}
    assert {item["targetView"] for item in prepared["instances"]} == {"symbol"}
    grid = exported["process_map"]["gridUnit"]
    expected = {name: (xy, orientation) for name, _, xy, orientation in instances}
    for name, (xy, orientation) in expected.items():
        assert [value * grid for value in layout["placements"][name]] == pytest.approx(xy, abs=1e-9)
        assert layout["orientations"][name] == orientation
        cell = next(item[1] for item in instances if item[0] == name)
        for terminal, anchor in terminations[cell].items():
            point = terminal_point(anchor, xy, orientation)
            assert [value * grid for value in layout["anchors"][name][terminal]] == pytest.approx(point, abs=1e-9)

    resolved = result_snapshot(snapshot, copy.deepcopy(changes), [pkg])["snapshot"]
    expected_wires = sorted(
        (wire["net"], tuple(tuple(point) for point in wire["points"])) for wire in resolved["wires"]
    )
    actual_wires = sorted(
        (route["netName"], tuple(tuple(value * grid for value in point) for point in route["points"]))
        for route in layout["routes"]
    )
    assert len(actual_wires) == len(expected_wires)
    for (actual_net, actual_points), (expected_net, expected_points) in zip(actual_wires, expected_wires):
        assert actual_net == expected_net
        assert len(actual_points) == len(expected_points)
        for actual, expected_point in zip(actual_points, expected_points):
            assert list(actual) == pytest.approx(list(expected_point), abs=1e-9)

    pin_positions = {pin["name"]: pin["xy"] for pin in resolved["pins"]}
    for port in layout["ports"]:
        assert [value * grid for value in port["xy"]] == pytest.approx(pin_positions[port["name"]], abs=1e-9)


def test_cli_export_saved_proposal_and_stale_revision(monkeypatch, demo, tmp_path, capsys):
    state = tmp_path / "state"
    store = EditStore(state / "edits", lambda library, cell: copy.deepcopy(demo))
    saved = store.save(
        demo["library"],
        demo["cell"],
        {
            "expected_revision": 0,
            "base_revision": app.revision(demo),
            "view": demo["view"],
            "changes": [{"op": "set-parameters", "instance": "MP1", "parameters": {}}],
            "author": "pytest",
        },
    )
    assert saved["revision"] == 1
    output = tmp_path / "out"
    argv = [
        "vwb",
        "edit",
        "export",
        "--state-dir",
        str(state),
        "--library",
        demo["library"],
        "--cell",
        demo["cell"],
        "--output-library",
        "outlib",
        "--output-cell",
        "outcell",
        "--output",
        str(output),
        "--symbol-package",
        "fixtures/demo-symbols.json",
    ]
    monkeypatch.setattr(sys, "argv", argv)
    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == 1
    printed = json.loads(capsys.readouterr().out)
    assert printed["ok"] is False
    assert (output / "manifest.json").exists()
    assert (output / "process-map.json").exists()
    assert (output / "report.json").exists()
    report = json.loads((output / "report.json").read_text())
    assert report["errors"]

    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == 5
    capsys.readouterr()

    edit_path = state / "edits" / demo["library"] / (demo["cell"] + ".json")
    edit = json.loads(edit_path.read_text())
    edit["base_revision"] = "stale"
    edit_path.write_text(json.dumps(edit))
    monkeypatch.setattr(sys, "argv", [*argv[:-1], str(tmp_path / "stale-out")])
    # Replace only the output path while keeping the symbol package argument intact.
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "vwb",
            "edit",
            "export",
            "--state-dir",
            str(state),
            "--library",
            demo["library"],
            "--cell",
            demo["cell"],
            "--output-library",
            "outlib",
            "--output-cell",
            "outcell",
            "--output",
            str(tmp_path / "stale-out"),
            "--symbol-package",
            "fixtures/demo-symbols.json",
        ],
    )
    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == 6
    printed = json.loads(capsys.readouterr().out)
    assert printed["error"]["code"] == "stale-revision"
    assert not (tmp_path / "stale-out" / "manifest.json").exists()
