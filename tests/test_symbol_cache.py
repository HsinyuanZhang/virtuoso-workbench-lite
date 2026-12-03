import concurrent.futures
import json
import re
import stat
from types import SimpleNamespace

import pytest
from test_http_cli import request
from test_symbols import _bridge_transport_output, _legacy_bridge_decoder, symbol

from virtuoso_workbench import symbol_cache
from virtuoso_workbench import symbols as symbol_module
from virtuoso_workbench.requests import RequestError
from virtuoso_workbench.symbol_cache import SymbolCache
from virtuoso_workbench.symbols import build_package, library_identity, load_package


class Bridge:
    def __init__(self):
        self.path = "/synthetic/devices"
        self.mtime = 100
        self.exports = 0
        self.reads = 0
        self.fail = False

    def __call__(self, **kwargs):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def execute_skill(self, query, **kwargs):
        if "foreach(mapcar cell list(" in query:
            self.reads += 1
            names = json.loads(
                "["
                + ",".join(re.findall(r'"[^"]*"', query.split("foreach(mapcar cell list(", 1)[1].split(")", 1)[0]))
                + "]"
            )
            rows = [self.path, [[cell, self.mtime] for cell in names]]
        elif "dbOpenCellViewByType" in query:
            self.exports += 1
            if self.fail:
                raise RuntimeError("Synthetic export failure")
            rows = [
                "OK",
                [[-1, -1], [1, 1]],
                [0, 0],
                [["line", [[-1, 0], [1, 0]], "drawing", "drawing"]],
                [["A", "inputOutput", [[[-1, -1], [-1, 1]]]]],
                0,
            ]
        else:
            rows = ["OK", self.path]
        return SimpleNamespace(ok=True, output=_bridge_transport_output(rows))


def payload(*cells, library="devices", view="symbol"):
    return {"masters": [{"library": library, "cell": cell, "view": view} for cell in cells]}


def cache(directory, bridge, configured=()):
    return SymbolCache(directory, "synthetic", 65432, configured, bridge, _legacy_bridge_decoder)


def test_miss_hit_merge_and_private_files(tmp_path):
    bridge = Bridge()
    store = cache(tmp_path, bridge)
    first = store.fetch(payload("nmos", "nmos"))
    assert first["errors"] == []
    assert [s["cell"] for s in first["packages"][0]["symbols"]] == ["nmos"]
    assert bridge.exports == 1
    assert store.fetch(payload("nmos"))["packages"][0]["digest"] == first["packages"][0]["digest"]
    assert bridge.exports == 1 and bridge.reads == 2
    assert cache(tmp_path, bridge).fetch(payload("nmos"))["errors"] == []
    assert bridge.exports == 1
    store.fetch(payload("pmos"))
    assert {s["cell"] for s in load_package(tmp_path / "devices.json")["symbols"]} == {"nmos", "pmos"}
    for p in tmp_path.iterdir():
        assert stat.S_IMODE(p.stat().st_mode) == 0o600


def test_configured_priority_and_missing_cell_in_same_library(tmp_path):
    bridge = Bridge()
    store = cache(tmp_path, bridge)
    configured = store.fetch(payload("nmos"))["packages"][0]
    bridge.exports = 0
    store = cache(tmp_path, bridge, [configured])
    result = store.fetch(payload("nmos", "pmos"))
    assert bridge.exports == 1
    assert [s["cell"] for s in result["packages"][0]["symbols"]] == ["pmos"]
    assert store.fetch(payload("nmos"))["packages"] == []
    assert bridge.exports == 1


def test_identity_change_invalidates_old_entries_and_old_configured_binding(tmp_path):
    bridge = Bridge()
    store = cache(tmp_path, bridge)
    configured = store.fetch(payload("nmos", "pmos"))["packages"][0]
    bridge.path = "/synthetic/other-installation"
    result = cache(tmp_path, bridge, [configured]).fetch(payload("nmos"))
    assert result["packages"][0]["library"]["identity"] == library_identity(bridge.path)
    assert [s["cell"] for s in load_package(tmp_path / "devices.json")["symbols"]] == ["nmos"]
    assert bridge.exports == 3


@pytest.mark.parametrize("stamp", [101, None])
def test_source_change_or_unknown_mtime_reexports(tmp_path, stamp):
    bridge = Bridge()
    store = cache(tmp_path, bridge)
    store.fetch(payload("nmos"))
    bridge.mtime = stamp
    assert store.fetch(payload("nmos"))["errors"] == []
    assert bridge.exports == 2
    if stamp is None:
        store.fetch(payload("nmos"))
        assert bridge.exports == 3


def test_export_failure_keeps_previous_file_but_does_not_serve_stale_geometry(tmp_path):
    bridge = Bridge()
    store = cache(tmp_path, bridge)
    store.fetch(payload("nmos"))
    previous = (tmp_path / "devices.json").read_bytes()
    bridge.fail, bridge.mtime = True, 102
    result = store.fetch(payload("nmos"))
    assert result["packages"] == [] and "Synthetic export failure" in result["errors"][0]["message"]
    assert (tmp_path / "devices.json").read_bytes() == previous


def test_corrupt_metadata_digest_reexports_and_concurrent_merges_are_not_lost(tmp_path):
    bridge = Bridge()
    store = cache(tmp_path, bridge)
    store.fetch(payload("nmos"))
    (tmp_path / "devices.json.meta").write_text('{"digest":"wrong","mtimes":{}}')
    assert store.fetch(payload("nmos"))["errors"] == [] and bridge.exports == 2
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda cell: cache(tmp_path, bridge).fetch(payload(cell)), ["pmos", "diode"]))
    assert all(not result["errors"] for result in results)
    assert {s["cell"] for s in load_package(tmp_path / "devices.json")["symbols"]} == {"nmos", "pmos", "diode"}


@pytest.mark.parametrize(
    "data",
    [
        None,
        {},
        {"masters": None},
        payload(*["nmos"] * 33),
        payload("../bad"),
        payload("nmos", library="a/b"),
        payload("nmos", view='"'),
    ],
)
def test_request_bounds_and_names(tmp_path, data):
    bridge = Bridge()
    with pytest.raises(RequestError):
        cache(tmp_path, bridge).fetch(data)
    assert bridge.reads == 0 and list(tmp_path.iterdir()) == []


def test_empty_demo_and_unsupported_view(tmp_path):
    directory = tmp_path / "unused"
    assert SymbolCache(directory, None, 65432).fetch(payload("nmos")) == {"packages": [], "errors": []}
    assert cache(directory, Bridge()).fetch(payload()) == {"packages": [], "errors": []}
    assert not directory.exists()
    assert cache(directory, Bridge()).fetch(payload("nmos", view="layout"))["errors"]
    assert not directory.exists()


def test_response_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(symbol_cache, "MAX_RESPONSE_BYTES", 32)
    with pytest.raises(RequestError, match="size limit"):
        cache(tmp_path, Bridge()).fetch(payload("nmos"))


def test_unicode_response_limit_matches_http_encoding(tmp_path, monkeypatch):
    entry = symbol()
    entry["primitives"].append(
        {"type": "label", "text": "中" * 1000, "xy": [0, 0], "layer": "drawing", "purpose": "drawing"}
    )
    package = build_package("devices", library_identity("/synthetic/devices"), [entry])
    store = cache(tmp_path, Bridge())
    monkeypatch.setattr(store, "library", lambda library, cells: ([package], []))
    response = {"packages": [package], "errors": []}
    monkeypatch.setattr(
        symbol_cache, "MAX_RESPONSE_BYTES", len(json.dumps(response, ensure_ascii=False).encode("utf-8"))
    )
    result = store.fetch(payload("nmos"))
    assert result["packages"] == [] and "size limit" in result["errors"][0]["message"]
    assert len(json.dumps(result).encode("utf-8")) <= symbol_cache.MAX_RESPONSE_BYTES


def test_library_names_cannot_collide_with_metadata_paths(tmp_path):
    store = cache(tmp_path, Bridge())
    store.fetch(payload("nmos"))
    metadata = (tmp_path / "devices.json.meta").read_bytes()
    assert store.fetch(payload("pmos", library="devices.meta"))["errors"] == []
    assert (tmp_path / "devices.json.meta").read_bytes() == metadata
    assert load_package(tmp_path / "devices.meta.json")["library"]["name"] == "devices.meta"


def test_package_capacity_evicts_unrequested_cells(tmp_path, monkeypatch):
    monkeypatch.setattr(symbol_cache, "MAX_SYMBOLS", 2)
    store = cache(tmp_path, Bridge())
    store.fetch(payload("nmos", "pmos"))
    assert store.fetch(payload("diode"))["errors"] == []
    assert [s["cell"] for s in load_package(tmp_path / "devices.json")["symbols"]] == ["pmos", "diode"]


def test_cache_post_origin_validation_and_demo(http_server):
    body = json.dumps(payload("nmos"))
    assert request(http_server, "POST", "/api/symbols/cache", body, {"Content-Type": "application/json"})[0] == 403
    headers = {"Host": "localhost", "Origin": "http://localhost", "Content-Type": "application/json"}
    status, _, raw = request(http_server, "POST", "/api/symbols/cache", body, headers)
    assert status == 200 and json.loads(raw) == {"packages": [], "errors": []}
    assert request(http_server, "POST", "/api/symbols/cache", json.dumps(payload(*["nmos"] * 33)), headers)[0] == 400
    headers["Host"] = "remote.example"
    assert request(http_server, "POST", "/api/symbols/cache", body, headers)[0] == 403


def test_cache_http_live_fake_bridge(http_server, tmp_path):
    http_server.symbol_reader = cache(tmp_path, Bridge()).fetch
    headers = {"Host": "localhost", "Origin": "http://localhost", "Content-Type": "application/json"}
    status, _, raw = request(http_server, "POST", "/api/symbols/cache", json.dumps(payload("nmos")), headers)
    assert status == 200 and json.loads(raw)["packages"][0]["symbols"][0]["cell"] == "nmos"


def test_freshness_query_is_read_only():
    query = symbol_cache.metadata_query("devices", ["nmos"])
    assert "fileTimeModified(path)" in query and "ddGetObj" in query
    assert "dbSave" not in query and "dbOpenCellViewByType" not in query


def test_one_failed_master_preserves_hits_and_exports_other_misses(tmp_path):
    class PartialBridge(Bridge):
        def execute_skill(self, query, **kwargs):
            if 'dbOpenCellViewByType("devices" "broken"' in query:
                raise RuntimeError("Synthetic missing master")
            return super().execute_skill(query, **kwargs)

    bridge = PartialBridge()
    store = cache(tmp_path, bridge)
    store.fetch(payload("nmos"))
    result = store.fetch(payload("broken", "nmos", "pmos"))
    assert [package["symbols"][0]["cell"] for package in result["packages"]] == ["nmos", "pmos"]
    assert result["errors"] == [
        {"library": "devices", "cell": "broken", "view": "symbol", "message": "Synthetic missing master"}
    ]
    assert bridge.exports == 2
    assert {entry["cell"] for entry in load_package(tmp_path / "devices.json")["symbols"]} == {"nmos", "pmos"}


@pytest.mark.parametrize("budget", ["bytes", "geometry", "text"])
def test_budget_evicts_least_recently_exported_symbols(tmp_path, monkeypatch, budget):
    bridge = Bridge()
    store = cache(tmp_path, bridge)
    store.fetch(payload("nmos"))
    if budget == "bytes":
        monkeypatch.setattr(symbol_module, "MAX_FILE_BYTES", (tmp_path / "devices.json").stat().st_size + 40)
    elif budget == "geometry":
        monkeypatch.setattr(symbol_module, "MAX_GEOMETRY_ITEMS", 10)
    else:
        monkeypatch.setattr(symbol_module, "MAX_TEXT_BYTES", 20)
    result = store.fetch(payload("pmos"))
    assert result["errors"] == []
    assert [entry["cell"] for entry in result["packages"][0]["symbols"]] == ["pmos"]
    assert [entry["cell"] for entry in load_package(tmp_path / "devices.json")["symbols"]] == ["pmos"]
    before = bridge.exports
    assert store.fetch(payload("pmos"))["errors"] == [] and bridge.exports == before
