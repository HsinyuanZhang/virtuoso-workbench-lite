import json
from pathlib import Path

from virtuoso_workbench.checks import connectivity_checks
from virtuoso_workbench.requests import apply_changes


def test_shared_edit_geometry():
    fixture = json.loads((Path(__file__).parents[1] / "fixtures/cell-edit-parity.json").read_text())
    _, result = apply_changes(fixture["changes"], fixture["snapshot"])
    fields = ("name", "xy", "orientation", "bbox", "terminals")
    assert [{key: entry[key] for key in fields} for entry in result["instances"]] == fixture["expected"]
    assert result["wires"] == fixture["snapshot"]["wires"]
    assert isinstance(connectivity_checks(result), list)
    _, added = apply_changes(fixture["added_changes"], fixture["snapshot"])
    assert {key: added["instances"][-1][key] for key in fixture["added_expected"]} == fixture["added_expected"]
