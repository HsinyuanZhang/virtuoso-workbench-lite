"""Revisioned cell notes stored separately from OA."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import tempfile
import time
from pathlib import Path
from typing import Any

from .requests import RequestError, conflict, name, text, timestamp

SCHEMA = "virtuoso-workbench/cell-note-v1"
MAX_NOTE_BYTES = 2 * 1024 * 1024
MAX_LIST_BYTES = 8 * 1024 * 1024
MAX_NOTE_CHARACTERS = 500


class NoteStore:
    def __init__(self, directory: Path) -> None:
        self.directory = directory

    def library_dir(self, library: str) -> Path:
        library = name(library)
        return self.directory / hashlib.sha256(library.encode()).hexdigest()

    def path(self, library: str, cell: str) -> Path:
        return self.library_dir(library) / (hashlib.sha256(name(cell).encode()).hexdigest() + ".json")

    def read_path(self, path: Path) -> dict[str, Any]:
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), encoding="utf-8") as handle:
            raw = handle.read(MAX_NOTE_BYTES + 1)
        if len(raw.encode("utf-8")) > MAX_NOTE_BYTES:
            raise RuntimeError("Stored cell note exceeds the size limit.")
        result: dict[str, Any] = json.loads(raw)
        if not isinstance(result, dict) or result.get("schema") != SCHEMA:
            raise RuntimeError("Invalid stored cell note.")
        return result

    def show(self, library: str, cell: str) -> dict[str, Any]:
        path = self.path(library, cell)
        if path.parent.is_symlink():
            raise RuntimeError("Cell note directory must not be a symlink.")
        try:
            result = self.read_path(path)
        except FileNotFoundError:
            return {
                "schema": SCHEMA,
                "library": library,
                "cell": cell,
                "revision": 0,
                "text": "",
                "author": None,
                "role": None,
                "updated_at": None,
                "history": [],
            }
        if result.get("library") != library or result.get("cell") != cell:
            raise RuntimeError("Stored cell note identity does not match.")
        return result

    def list(self, library: str) -> list[dict[str, Any]]:
        page = self.page(library)
        if page["next_cursor"] is not None:
            raise RuntimeError("Cell note list exceeds the size limit. Use the paginated HTTP API.")
        result: list[dict[str, Any]] = page["notes"]
        return result

    def page(self, library: str, cursor: str | None = None) -> dict[str, Any]:
        if cursor is not None and not re.fullmatch(r"[a-f0-9]{64}", cursor):
            raise RequestError("Invalid cell note cursor.")
        directory = self.library_dir(library)
        if directory.is_symlink():
            raise RuntimeError("Cell note directory must not be a symlink.")
        result: list[dict[str, Any]] = []
        size = len(json.dumps({"notes": [], "next_cursor": "f" * 64}).encode("utf-8"))
        previous: str | None = None
        for path in sorted(directory.glob("*.json")):
            if cursor is not None and path.stem <= cursor:
                continue
            note = self.read_path(path)
            cell = note.get("cell")
            if not isinstance(cell, str) or note.get("library") != library or self.path(library, cell) != path:
                raise RuntimeError("Stored cell note identity does not match.")
            summary = {key: value for key, value in note.items() if key != "history"}
            entry_size = len(json.dumps(summary, allow_nan=False).encode("utf-8")) + (2 if result else 0)
            if len(result) >= 10000 or size + entry_size > MAX_LIST_BYTES:
                if not result:
                    raise RuntimeError("Cell note exceeds the list size limit.")
                return {"notes": result, "next_cursor": previous}
            size += entry_size
            result.append(summary)
            previous = path.stem
        return {"notes": result, "next_cursor": None}

    def set(self, library: str, cell: str, message: str, base_revision: int, author: str, role: str) -> dict[str, Any]:
        path = self.path(library, cell)
        text(message, "Cell note", MAX_NOTE_CHARACTERS)
        text(author, "Author", 128, 1)
        if role not in ("human", "agent") or type(base_revision) is not int or base_revision < 0:
            raise RequestError("Invalid note role or base revision.")
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        if path.parent.is_symlink():
            raise RuntimeError("Cell note directory must not be a symlink.")
        path.parent.mkdir(mode=0o700, exist_ok=True)
        self.directory.chmod(0o700)
        path.parent.chmod(0o700)
        lock = os.open(path.with_suffix(".lock"), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            os.fchmod(lock, 0o600)
            fcntl.flock(lock, fcntl.LOCK_EX)
            previous = self.show(library, cell)
            if previous["revision"] != base_revision:
                raise conflict("Cell note changed. Reload it before saving; your text was not saved.")
            history = previous["history"]
            if previous["revision"]:
                history = [*history, {key: value for key, value in previous.items() if key != "history"}][-50:]
            result = {
                "schema": SCHEMA,
                "library": library,
                "cell": cell,
                "revision": base_revision + 1,
                "text": message,
                "author": author,
                "role": role,
                "updated_at": timestamp(time.time()),
                "history": history,
            }
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as handle:
                temporary = Path(handle.name)
                try:
                    os.fchmod(handle.fileno(), 0o600)
                    json.dump(result, handle, allow_nan=False, ensure_ascii=False)
                    handle.write("\n")
                    handle.flush()
                    os.fsync(handle.fileno())
                    os.replace(temporary, path)
                    descriptor = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
                    try:
                        os.fsync(descriptor)
                    finally:
                        os.close(descriptor)
                finally:
                    temporary.unlink(missing_ok=True)
            return result
        finally:
            os.close(lock)
