import json

import pytest

from virtuoso_workbench import server
from virtuoso_workbench.symbols import SymbolPackageError, export_package


@pytest.fixture
def bridge_transport(monkeypatch, tmp_path):
    bridge = pytest.importorskip("virtuoso_bridge", minversion="1.0")
    monkeypatch.setenv("VB_BRIDGE_TOKEN", str(tmp_path / "auth" / "token"))
    responses = []

    def exchange(self, skill_code, timeout, deadline):
        assert '"r"' in skill_code or "ddGetObj" in skill_code
        return responses.pop(0)

    monkeypatch.setattr(bridge.VirtuosoClient, "_execute_skill_once", exchange)
    return responses


@pytest.mark.parametrize(
    "raw,count",
    [
        ("SNAPSHOT\nI|M1|generic|nmos|R0|0:0|((-1 -1) (1 1))\nEND", 1),
        ("SNAPSHOT\nEND", 0),
    ],
)
def test_bridge_1_snapshot(bridge_transport, raw, count):
    bridge_transport.append("\x02" + json.dumps(raw))
    snapshot = server.read_snapshot("examples", "amp", "127.0.0.1", 65432)
    assert snapshot["source"] == "virtuoso"
    assert len(snapshot["instances"]) == count
    assert not bridge_transport


@pytest.mark.parametrize("response", ["\x15offline", ""])
def test_bridge_1_snapshot_failure(bridge_transport, response):
    bridge_transport.append(response)
    with pytest.raises(RuntimeError, match="Bridge could not read"):
        server.read_snapshot("examples", "amp", "127.0.0.1", 65432)


def test_bridge_1_symbol_export(bridge_transport):
    bridge_transport.extend(
        [
            "\x02" + json.dumps('("OK" "/synthetic/library")'),
            "\x02"
            + json.dumps(
                '("OK" ((-1 -1) (1 1)) (0 0) (("label" "quote: \\"x\\"" (0 0) "drawing" "drawing" "normalLabel")) () 0)'
            ),
        ]
    )
    package = export_package("generic", ["nmos"], "127.0.0.1", 65432)
    assert package["symbols"][0]["primitives"][0]["text"] == 'quote: "x"'
    assert package["symbols"][0]["terminals"] == []
    assert not bridge_transport


@pytest.mark.parametrize("response", ['\x02("MISSING")', "\x15offline", ""])
def test_bridge_1_symbol_export_failure(bridge_transport, response):
    bridge_transport.extend(['\x02("OK" "/synthetic/library")', response])
    with pytest.raises(SymbolPackageError):
        export_package("generic", ["nmos"], "127.0.0.1", 65432)
