import json
import sys
from types import SimpleNamespace

import pytest
from test_http_cli import request

from virtuoso_workbench import libraries as lib
from virtuoso_workbench.requests import RequestError
from virtuoso_workbench.server import WorkbenchError


@pytest.fixture
def bridge(monkeypatch):
    state = SimpleNamespace(output='("OK" nil)', ok=True, calls=[])

    class Client:
        @classmethod
        def local(cls, **kwargs):
            return cls()

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def execute_skill(self, query, **kwargs):
            state.calls.append(query)
            return state

    monkeypatch.setitem(
        sys.modules, "virtuoso_bridge", SimpleNamespace(VirtuosoClient=Client, decode_skill_output=lambda x: x)
    )
    return state


@pytest.mark.parametrize(
    "path,roots,expected",
    [
        ("/vendor/tech", ["/vendor/tech/"], "reference"),
        ("/vendor/tech/lib", ["/vendor/tech"], "reference"),
        ("/vendor/technical/lib", ["/vendor/tech"], "project"),
        ("/other/lib", ["/vendor/tech", "/other"], "reference"),
        ("/vendor/tech/../custom", ["/vendor/tech"], "project"),
        ("/install/tools.lnx86/dfII/etc/basic", [], "reference"),
        ("/install/tools/dfII/samples/rf", [], "reference"),
        ("/install/tools/dfII/etc/basic", ["/vendor/tech"], "reference"),
        ("/install/tools.lnx86/dfII/etc/basic", ["/vendor/tech"], "reference"),
        ("/install/Libs/custom", [], "project"),
        ("/any/lib", ["/"], "reference"),
    ],
)
def test_classification_boundaries(path, roots, expected):
    assert lib.kind(path, roots) == expected


def test_one_lazy_query_and_string_wrapper(bridge):
    bridge.output = json.dumps('("OK" (("examples" "/projects/examples") ("basic" "/install/tools/dfII/etc/basic")))')
    result = lib.read_libraries("fake", 65432)
    assert result["source"] == "virtuoso"
    assert [row["kind"] for row in result["libraries"]] == ["project", "reference"]
    assert len(bridge.calls) == 1 and "ddGetLibList" in bridge.calls[0]
    assert "dbOpen" not in bridge.calls[0]


def test_cells_epoch_and_null_metadata(bridge):
    bridge.output = '("OK" (("amp" (("schematic" "schematic" "sch.oa" 1760000000 "root") ("maestro" nil nil nil nil))) ("empty" nil)))'
    result = lib.read_cells("examples", "fake", 65432)
    assert result["cells"][0]["views"][0]["mtime"] == "2025-10-09T08:53:20Z"
    assert result["cells"][0]["views"][1] == {
        "name": "maestro",
        "type": None,
        "master": None,
        "mtime": None,
        "owner": None,
    }
    assert result["cells"][1]["views"] == []
    assert len(bridge.calls) == 1
    assert "ddGetObjOwner" in bridge.calls[0] and "dbOpen" not in bridge.calls[0]


def test_empty_and_missing(bridge):
    assert lib.read_cells("examples", "fake", 1)["cells"] == []
    assert lib.read_libraries("fake", 1)["libraries"] == []
    bridge.output = '("MISSING")'
    with pytest.raises(RequestError, match="not found"):
        lib.read_cells("missing", "fake", 1)


@pytest.mark.parametrize(
    "output", ["bad (", '("OK" 4)', '("OK" (("amp" (("layout")))) )', '("OK" (("amp" nil) ("amp" nil)))']
)
def test_malformed_metadata(bridge, output):
    bridge.output = output
    with pytest.raises(RuntimeError):
        lib.read_cells("examples", "fake", 1)


def test_bridge_errors_limits_and_invalid_names(bridge, monkeypatch):
    with pytest.raises(RequestError):
        lib.read_cells('bad")', "fake", 1)
    assert not bridge.calls
    bridge.ok = False
    with pytest.raises(RuntimeError, match="could not read"):
        lib.read_libraries("fake", 1)
    bridge.ok = True
    bridge.output = '("LIMIT")'
    with pytest.raises(WorkbenchError) as exc:
        lib.read_cells("examples", "fake", 1)
    assert exc.value.status == 413
    bridge.output = '("OK" (("amp" nil)))'
    monkeypatch.setattr(lib, "MAX_CELLS", 0)
    with pytest.raises(WorkbenchError):
        lib.read_cells("examples", "fake", 1)
    monkeypatch.setattr(lib, "MAX_RESPONSE_BYTES", 10)
    with pytest.raises(WorkbenchError):
        lib.read_libraries("fake", 1)


@pytest.mark.parametrize("value", [True, "1760000000", "Jul 2 2026", float("inf"), 1e100])
def test_invalid_epoch(value):
    with pytest.raises(RuntimeError):
        lib.mtime(value)


def test_epoch_fraction_and_null():
    assert lib.mtime(None) is None
    assert lib.mtime(0.5) == "1970-01-01T00:00:00.500000Z"


def test_demo_http_and_host_validation(http_server):
    status, _, body = request(http_server, "GET", "/api/libraries")
    data = json.loads(body)
    assert status == 200 and data["source"] == "demo"
    assert {row["kind"] for row in data["libraries"]} == {"project", "reference"}
    status, _, body = request(http_server, "GET", "/api/libraries/examples")
    assert status == 200 and len(json.loads(body)["cells"]) == 3
    assert request(http_server, "GET", "/api/libraries/missing")[0] == 404
    assert request(http_server, "GET", "/api/libraries/bad%22")[0] == 400
    assert request(http_server, "GET", "/api/libraries", headers={"Host": "evil.example"})[0] == 403


def test_reference_root_validation():
    assert lib.reference_root("/vendor/tech/") == "/vendor/tech"
    with pytest.raises(RequestError):
        lib.reference_root("relative")


def test_demo_schematic_target_and_revision(http_server, request_payload):
    status, _, body = request(http_server, "GET", "/api/demo?library=examples&cell=amplifier")
    snapshot = json.loads(body)
    assert status == 200 and snapshot["cell"] == "amplifier" and snapshot["source"] == "demo"
    assert http_server.demo["cell"] != "amplifier"
    assert request(http_server, "GET", "/api/demo?library=examples&cell=layout_only")[0] == 404
    assert request(http_server, "GET", "/api/demo?library=examples")[0] == 400
    assert request(http_server, "GET", "/api/demo?library=missing&cell=amplifier")[0] == 404
    request_payload["target"] = {key: snapshot[key] for key in ("source", "library", "cell", "view")}
    request_payload["revision"] = snapshot["revision"]
    status, _, body = request(
        http_server,
        "POST",
        "/api/requests",
        json.dumps(request_payload),
        {"Host": "localhost", "Origin": "http://localhost", "Content-Type": "application/json"},
    )
    assert status == 201 and json.loads(body)["request"]["target"]["cell"] == "amplifier"


def test_demo_schematic_cli(tmp_path):
    from test_request_interfaces import command

    code, data = command(tmp_path, "snapshot", "--source", "demo", "--library", "examples", "--cell", "amplifier")
    assert code == 0 and data["snapshot"]["cell"] == "amplifier"
