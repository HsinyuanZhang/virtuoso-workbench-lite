import concurrent.futures
import json
import stat
import sys

import pytest
from test_http_cli import request

from virtuoso_workbench import cli, edits, server
from virtuoso_workbench.edits import EditStore
from virtuoso_workbench.requests import RequestError


def body(snapshot, expected=0):
    return {
        "expected_revision": expected,
        "base_revision": server.revision(snapshot),
        "view": "schematic",
        "changes": [{"op": "move-instance", "instance": "MN1", "from_xy": [-4, -1], "to_xy": [3, 4]}],
        "author": "synthetic-reviewer",
    }


def test_demo_edit_and_request_on_bridge_server_use_demo_validation(http_server, demo):
    from urllib.parse import quote

    http_server.bridge_configured = True
    http_server.read_live = lambda *args: pytest.fail("Demo must not read live cells")
    http_server.read_master = lambda *args: pytest.fail("Demo must not query live masters")
    headers = {"Content-Type": "application/json", "Origin": f"http://127.0.0.1:{http_server.server_port}"}
    changes = [
        {
            "op": "add-instance",
            "name": "INEW",
            "library": "examples",
            "cell": "amplifier",
            "view": "symbol",
            "parameters": {},
        }
    ]
    target = "/api/edits/examples/" + quote(demo["cell"])
    payload = {**body(demo), "source": "demo", "changes": changes}
    assert request(http_server, "PUT", target, json.dumps(payload), headers)[0] == 200
    payload = {
        "target": {key: demo[key] for key in ("source", "library", "cell", "view")},
        "revision": server.revision(demo),
        "title": "Demo only",
        "changes": changes,
    }
    assert request(http_server, "POST", "/api/requests", json.dumps(payload), headers)[0] == 201


@pytest.fixture
def snapshot(demo):
    return {**demo, "cell": "amp"}


def store(tmp_path, snapshot):
    return EditStore(tmp_path / "edits", lambda library, cell: snapshot)


def test_edit_create_roundtrip_conflict_delete_and_recreate(tmp_path, snapshot):
    saved = store(tmp_path, snapshot)
    assert saved.show("examples", "amp") == {"edit": None, "revision": 0}
    assert saved.list() == [] and not saved.directory.exists()
    result = saved.save("examples", "amp", body(snapshot))
    assert result["revision"] == 1 and result["edit"]["schema"] == edits.SCHEMA
    assert EditStore(saved.directory).show("examples", "amp") == result
    assert saved.list()[0]["cell"] == "amp" and "changes" not in saved.list()[0]
    with pytest.raises(RequestError, match="changed"):
        saved.save("examples", "amp", body(snapshot))
    with pytest.raises(RequestError, match="changed"):
        saved.delete("examples", "amp", 0)
    assert saved.delete("examples", "amp", 1) == {"edit": None, "revision": 2}
    assert saved.show("examples", "amp") == {"edit": None, "revision": 2} and saved.list() == []
    assert saved.read("examples", "amp")["history"][-1]["revision"] == 1
    with pytest.raises(RequestError):
        saved.save("examples", "amp", body(snapshot))
    assert saved.save("examples", "amp", body(snapshot, 2))["revision"] == 3
    with pytest.raises(RequestError):
        saved.delete("examples", "missing", 0)
    for path in saved.directory.glob("*/*"):
        assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_edit_history_cap_and_roundtrip_connect_metadata(tmp_path, snapshot):
    saved = store(tmp_path, snapshot)
    payload = body(snapshot)
    payload["changes"] = [
        {"op": "connect", "endpoints": [{"instance": "MN1", "terminal": "G"}, {"instance": "MN2", "terminal": "G"}]}
    ]
    for revision in range(25):
        result = saved.save("examples", "amp", {**payload, "expected_revision": revision})
        payload["changes"] = result["edit"]["changes"]
    assert len(result["edit"]["history"]) == 20
    assert result["edit"]["history"][0]["revision"] == 5
    assert all("history" not in entry for entry in result["edit"]["history"])


def test_file_and_list_bounds_preserve_previous_edit(tmp_path, snapshot, monkeypatch):
    saved = store(tmp_path, snapshot)
    result = saved.save("examples", "amp", body(snapshot))
    size = saved.path("examples", "amp").stat().st_size
    monkeypatch.setattr(edits, "MAX_FILE_BYTES", size + 10)
    with pytest.raises(RequestError, match="size limit"):
        saved.save("examples", "amp", body(snapshot, 1))
    assert saved.show("examples", "amp") == result
    monkeypatch.setattr(edits, "MAX_FILE_BYTES", size - 1)
    with pytest.raises(RuntimeError, match="size limit"):
        saved.show("examples", "amp")
    monkeypatch.setattr(edits, "MAX_FILE_BYTES", size + 10)
    monkeypatch.setattr(edits, "MAX_LIST_BYTES", 128)
    with pytest.raises(RuntimeError, match="size limit"):
        saved.list()


@pytest.mark.parametrize(
    "field,value",
    [
        ("expected_revision", True),
        ("expected_revision", -1),
        ("base_revision", "stale"),
        ("view", "layout"),
        ("author", ""),
        ("changes", []),
        ("changes", [{"op": "remove-instance", "name": "missing"}]),
        ("changes", [{"op": "set-parameters", "instance": "MN1", "parameters": {}}] * 201),
    ],
)
def test_edit_invalid_payload(tmp_path, snapshot, field, value):
    saved = store(tmp_path, snapshot)
    with pytest.raises(RequestError):
        saved.save("examples", "amp", {**body(snapshot), field: value})
    assert saved.show("examples", "amp")["edit"] is None


@pytest.mark.parametrize(
    "library,cell", [("..", "amp"), (".", "amp"), ("bad/path", "amp"), ("examples", "a/b"), ("examples", "..")]
)
def test_edit_path_validation(tmp_path, library, cell):
    with pytest.raises(RequestError):
        EditStore(tmp_path).show(library, cell)


def test_edit_symlink_and_concurrent_revision_check(tmp_path, snapshot):
    saved = store(tmp_path, snapshot)
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:

        def save():
            try:
                return saved.save("examples", "amp", body(snapshot))["revision"]
            except RequestError as error:
                return error.code

        assert sorted(pool.map(lambda _: save(), range(2)), key=str) == [1, "conflict"]
    (saved.directory / "link").symlink_to(saved.directory / "examples", target_is_directory=True)
    with pytest.raises(RuntimeError):
        saved.show("link", "amp")


def test_edit_http_routes_security_conflicts_and_body_bounds(http_server):
    target = "/api/edits/examples/amp"
    snapshot = http_server.read_live("examples", "amp")
    headers = {"Host": "localhost", "Origin": "http://localhost", "Content-Type": "application/json"}
    assert json.loads(request(http_server, "GET", target)[2]) == {"edit": None, "revision": 0}
    for method, suffix, data in [("PUT", "", json.dumps(body(snapshot))), ("DELETE", "?revision=1", None)]:
        assert request(http_server, method, target + suffix, data)[0] == 403
        assert (
            request(http_server, method, target + suffix, data, {**headers, "Origin": "http://evil.example"})[0] == 403
        )
        assert request(http_server, method, target + suffix, data, {**headers, "Host": "remote.example"})[0] == 403
    status, _, raw = request(http_server, "PUT", target, json.dumps(body(snapshot)), headers)
    assert status == 200 and json.loads(raw)["revision"] == 1
    assert request(http_server, "PUT", target, json.dumps(body(snapshot)), headers)[0] == 409
    assert (
        request(http_server, "PUT", target, json.dumps({**body(snapshot, 1), "base_revision": "stale"}), headers)[0]
        == 409
    )
    assert request(http_server, "PUT", target, "x" * 65537, headers)[0] == 400
    assert request(http_server, "PUT", target, "{}", {**headers, "Content-Type": "text/plain"})[0] == 400
    assert request(http_server, "DELETE", target + "?revision=0", headers=headers)[0] == 409
    assert request(http_server, "DELETE", target + "?revision=no", headers=headers)[0] == 400
    status, _, raw = request(http_server, "DELETE", target + "?revision=1", headers=headers)
    assert status == 200 and json.loads(raw) == {"edit": None, "revision": 2}
    assert json.loads(request(http_server, "GET", target)[2]) == {"edit": None, "revision": 2}
    assert request(http_server, "GET", "/api/edits/%2E%2E/amp")[0] == 400
    assert request(http_server, "POST", target, "{}", headers)[0] == 404
    assert request(http_server, "PUT", "/api/requests", "{}", headers)[0] == 404


def test_edit_cli_is_read_only(tmp_path, snapshot, monkeypatch, capsys):
    saved = EditStore(tmp_path / "edits", lambda library, cell: snapshot)
    saved.save("examples", "amp", body(snapshot))
    before = saved.path("examples", "amp").read_bytes()
    for command in [["show", "--library", "examples", "--cell", "amp"], ["list"]]:
        monkeypatch.setattr(sys, "argv", ["vwb", "edit", *command, "--state-dir", str(tmp_path)])
        cli.main()
        output = json.loads(capsys.readouterr().out)
        assert output["ok"]
        assert output["edit"]["cell"] == "amp" if command[0] == "show" else output["edits"][0]["cell"] == "amp"
    assert saved.path("examples", "amp").read_bytes() == before
    monkeypatch.setattr(sys, "argv", ["vwb", "edit", "set"])
    with pytest.raises(SystemExit):
        cli.main()


def test_inventory_process_cache_refresh_and_symbol_flag(http_server):
    calls = []

    def reader(library=None):
        calls.append(library)
        if library is None:
            return {
                "source": "virtuoso",
                "libraries": [{"name": "devices", "path": "/synthetic/devices", "kind": "project"}],
            }
        return {
            "source": "virtuoso",
            "library": library,
            "cells": [
                {"name": "nmos", "views": [{"name": "symbol"}]},
                {"name": "layout_only", "views": [{"name": "layout"}]},
            ],
        }

    http_server.library_reader = reader
    for endpoint in ["/api/libraries", "/api/libraries/devices"]:
        first = json.loads(request(http_server, "GET", endpoint)[2])
        assert json.loads(request(http_server, "GET", endpoint)[2]) == first
        assert json.loads(request(http_server, "GET", endpoint + "?refresh=1")[2]) == first
        if endpoint.endswith("devices"):
            assert [cell["has_symbol"] for cell in first["cells"]] == [True, False]
    assert calls == [None, None, "devices", "devices"]
    assert request(http_server, "GET", "/api/libraries/bad%2Fname")[0] == 400


def test_failed_inventory_reads_are_not_cached(http_server):
    calls = []

    def reader(library=None):
        calls.append(library)
        raise RuntimeError("Synthetic Bridge unavailable")

    http_server.library_reader = reader
    assert request(http_server, "GET", "/api/libraries")[0] == 502
    assert request(http_server, "GET", "/api/libraries")[0] == 502
    assert calls == [None, None]


def test_default_demo_cell_name_is_safe_for_edit_storage(tmp_path, demo):
    saved = EditStore(tmp_path / "edits", lambda library, cell: demo)
    result = saved.save(demo["library"], demo["cell"], body(demo))
    assert result["revision"] == 1
    assert saved.path(demo["library"], demo["cell"]).name == "Differential pair.json"
    assert saved.show(demo["library"], demo["cell"])["edit"] == result["edit"]


def test_demo_picker_master_terminals():
    assert cli.read_master_terminals({"library": "examples", "cell": "amplifier", "view": "symbol"}, None, 65432) == [
        "IN",
        "OUT",
    ]
    with pytest.raises(RequestError):
        cli.read_master_terminals({"library": "examples", "cell": "layout_only", "view": "symbol"}, None, 65432)
