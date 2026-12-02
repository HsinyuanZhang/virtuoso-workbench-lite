import json
import os
from concurrent.futures import ThreadPoolExecutor

import pytest
from test_http_cli import request
from test_request_interfaces import command

from virtuoso_workbench import notes as note_module
from virtuoso_workbench.notes import SCHEMA, NoteStore
from virtuoso_workbench.requests import RequestError


def test_empty_normal_and_separate_libraries(tmp_path):
    store = NoteStore(tmp_path / "notes")
    assert store.list("examples") == []
    assert store.show("examples", "amp")["revision"] == 0
    assert not store.directory.exists()
    first = store.set("examples", "amp", "Check bias.", 0, "reviewer", "human")
    second = store.set("examples", "amp", "Bias checked.", 1, "worker", "agent")
    assert second["schema"] == SCHEMA and second["revision"] == 2
    assert second["history"] == [{key: value for key, value in first.items() if key != "history"}]
    assert store.list("examples") == [{key: value for key, value in second.items() if key != "history"}]
    assert store.list("other") == []
    assert store.path("examples", "amp").stat().st_mode & 0o777 == 0o600
    assert store.path("examples", "amp").parent.stat().st_mode & 0o777 == 0o700
    assert store.directory.stat().st_mode & 0o777 == 0o700


def test_history_cap_and_unicode(tmp_path):
    store = NoteStore(tmp_path)
    for revision in range(53):
        note = store.set("examples", "amp", "📝" * 500, revision, "agent", "agent")
    note = store.show("examples", "amp")
    assert note["revision"] == 53 and len(note["history"]) == 50
    assert [n["revision"] for n in note["history"]] == list(range(3, 53))
    assert all("history" not in n for n in note["history"])


def test_conflict_and_concurrent_writers(tmp_path):
    store = NoteStore(tmp_path)

    def save(index):
        try:
            return store.set("examples", "amp", str(index), 0, "worker", "agent")["revision"]
        except RequestError as error:
            assert error.exit_code == 4
            return "conflict"

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(save, range(2)), key=str) == [1, "conflict"]
    assert store.show("examples", "amp")["revision"] == 1


@pytest.mark.parametrize(
    "library,cell,message,base,role",
    [
        ("../outside", "amp", "", 0, "agent"),
        ("examples", "bad/name", "", 0, "agent"),
        ("examples", "amp", "x" * 501, 0, "agent"),
        ("examples", "amp", "📝" * 501, 0, "agent"),
        ("examples", "amp", "\x00", 0, "agent"),
        ("examples", "amp", "", True, "agent"),
        ("examples", "amp", "", -1, "agent"),
        ("examples", "amp", "", 0, "unknown"),
    ],
)
def test_invalid_notes(tmp_path, library, cell, message, base, role):
    with pytest.raises(RequestError):
        NoteStore(tmp_path).set(library, cell, message, base, "worker", role)


def test_safe_names_symlinks_and_atomic_failure(tmp_path, monkeypatch):
    store = NoteStore(tmp_path / "notes")
    note = store.set("..", ".", "Safe hashed paths", 0, "worker", "agent")
    assert store.path("..", ".").is_relative_to(store.directory)
    assert store.show("..", ".") == note
    path = store.path("..", ".")

    def fail(*args):
        raise OSError("synthetic failure")

    monkeypatch.setattr(os, "replace", fail)
    with pytest.raises(OSError):
        store.set("..", ".", "Not saved", 1, "worker", "agent")
    assert store.show("..", ".") == note
    assert len(list(path.parent.iterdir())) == 2
    target = tmp_path / "elsewhere"
    target.write_text("not a note")
    path.unlink()
    path.symlink_to(target)
    with pytest.raises(OSError):
        store.show("..", ".")


def test_note_http_revision_author_and_origin(http_server):
    url = "/api/notes?library=examples"
    assert json.loads(request(http_server, "GET", url)[2]) == {"notes": [], "next_cursor": None}
    payload = {"library": "examples", "cell": "amp", "text": "Review", "base_revision": 0}
    headers = {"Host": "localhost", "Origin": "http://localhost", "Content-Type": "application/json"}
    assert request(http_server, "POST", "/api/notes", json.dumps(payload))[0] == 403
    assert request(http_server, "POST", "/api/notes", json.dumps(payload), headers)[0] == 200
    assert request(http_server, "POST", "/api/notes", json.dumps(payload), headers)[0] == 409
    note = json.loads(request(http_server, "GET", url)[2])["notes"][0]
    assert note["role"] == "human" and note["author"] and note["revision"] == 1
    assert request(http_server, "GET", "/api/notes?library=..%2Fbad")[0] == 400
    assert request(http_server, "POST", "/api/notes", json.dumps({**payload, "author": "fake"}), headers)[0] == 400


def test_cli_notes(tmp_path):
    common = ["--library", "examples", "--cell", "amp"]
    assert command(tmp_path, "note", "list", "--library", "examples")[1]["notes"] == []
    assert command(tmp_path, "note", "show", *common)[1]["note"]["revision"] == 0
    code, data = command(tmp_path, "note", "set", *common, "--message", "First", "--agent", "worker")
    assert code == 0 and data["note"]["author"] == "worker" and data["note"]["role"] == "agent"
    assert command(tmp_path, "note", "set", *common, "--message", "stale", "--base-revision", "0")[0] == 4
    filename = tmp_path / "note.txt"
    filename.write_text("From file")
    assert (
        command(tmp_path, "note", "set", *common, "--file", str(filename), "--base-revision", "1")[1]["note"][
            "revision"
        ]
        == 2
    )
    assert len(command(tmp_path, "note", "list", "--library", "examples")[1]["notes"]) == 1
    assert command(tmp_path, "note", "set", *common, "--message", "", "--file", str(filename))[0] == 2
    assert command(tmp_path, "note", "set", *common, "--file", str(filename) + ".missing")[0] == 3
    assert command(tmp_path, "note", "set", *common, "--message", "📝" * 500)[0] == 0
    assert command(tmp_path, "note", "show", *common)[1]["note"]["text"] == "📝" * 500
    assert command(tmp_path, "note", "set", *common, "--message", "📝" * 501)[0] == 5
    filename.write_text("x" * 501)
    assert command(tmp_path, "note", "set", *common, "--file", str(filename))[0] == 5
    filename.write_text("e\u0301" * 250, encoding="utf-8")
    assert command(tmp_path, "note", "set", *common, "--file", str(filename))[0] == 0


def test_unicode_note_http_size_and_custom_directory(http_server, tmp_path):
    http_server.notes_dir = tmp_path / "separate-notes"
    headers = {"Host": "localhost", "Origin": "http://localhost", "Content-Type": "application/json"}
    body = json.dumps({"library": "examples", "cell": "amp", "text": "📝" * 500, "base_revision": 0})
    assert request(http_server, "POST", "/api/notes", body, headers)[0] == 200
    body = json.dumps({"library": "examples", "cell": "amp", "text": "📝" * 501, "base_revision": 1})
    assert request(http_server, "POST", "/api/notes", body, headers)[0] == 400
    assert http_server.note_store().show("examples", "amp")["revision"] == 1
    assert not http_server.state_dir.exists()
    assert http_server.notes_dir.exists()
    headers["Content-Length"] = "131073"
    assert request(http_server, "POST", "/api/notes", "", headers)[0] == 400


def test_library_notes_omit_large_legacy_histories_and_show_loads_one(http_server):
    store = http_server.note_store()
    total = 0
    for index in range(6):
        cell = f"cell_{index}"
        note = store.set("examples", cell, "📝" * 500, 0, "worker", "agent")
        version = {key: value for key, value in note.items() if key != "history"}
        version["text"] = "📝" * 8000
        note["revision"] = 51
        note["history"] = [{**version, "revision": revision} for revision in range(1, 51)]
        store.path("examples", cell).write_text(json.dumps(note, ensure_ascii=False), encoding="utf-8")
        total += len(json.dumps(note).encode("utf-8"))
    assert total > note_module.MAX_LIST_BYTES
    status, _, body = request(http_server, "GET", "/api/notes?library=examples")
    page = json.loads(body)
    assert status == 200 and len(page["notes"]) == 6 and page["next_cursor"] is None
    assert len(body) <= note_module.MAX_LIST_BYTES
    assert all("history" not in note for note in page["notes"])
    assert all(note["text"] == "📝" * 500 for note in page["notes"])
    status, _, body = request(http_server, "GET", "/api/notes/examples/cell_0")
    assert status == 200 and len(json.loads(body)["note"]["history"]) == 50
    assert json.loads(request(http_server, "GET", "/api/notes/examples/missing")[2])["note"]["revision"] == 0
    assert request(http_server, "GET", "/api/notes/examples/bad%2Fname")[0] == 400


def test_note_list_pages_bound_serialized_response(http_server, monkeypatch):
    store = http_server.note_store()
    for index in range(3):
        store.set("examples", f"cell_{index}", "x" * 400, 0, "worker", "agent")
    monkeypatch.setattr(note_module, "MAX_LIST_BYTES", 1000)
    cells = []
    cursor = None
    while True:
        url = "/api/notes?library=examples" + (f"&cursor={cursor}" if cursor else "")
        status, _, body = request(http_server, "GET", url)
        assert status == 200 and len(body) <= 1000
        page = json.loads(body)
        cells.extend(note["cell"] for note in page["notes"])
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert sorted(cells) == ["cell_0", "cell_1", "cell_2"]
    with pytest.raises(RuntimeError, match="paginated"):
        store.list("examples")
    assert request(http_server, "GET", "/api/notes?library=examples&cursor=invalid")[0] == 400
    monkeypatch.setattr(note_module, "MAX_LIST_BYTES", 100)
    with pytest.raises(RuntimeError, match="list size limit"):
        store.page("examples")
