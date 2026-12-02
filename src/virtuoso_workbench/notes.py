"""Revisioned cell notes stored separately from OA."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import tempfile
import time
from pathlib import Path
from typing import Any

from .requests import RequestError, conflict, name, text, timestamp

SCHEMA = "virtuoso-workbench/cell-note-v1"
MAX_NOTE_BYTES = 2 * 1024 * 1024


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
        directory = self.library_dir(library)
        if directory.is_symlink():
            raise RuntimeError("Cell note directory must not be a symlink.")
        result: list[dict[str, Any]] = []
        size = 0
        for path in sorted(directory.glob("*.json")):
            note = self.read_path(path)
            cell = note.get("cell")
            if not isinstance(cell, str) or note.get("library") != library or self.path(library, cell) != path:
                raise RuntimeError("Stored cell note identity does not match.")
            size += len(json.dumps(note).encode("utf-8"))
            if len(result) >= 10000 or size > 8 * 1024 * 1024:
                raise RuntimeError("Cell note list exceeds the size limit.")
            result.append(note)
        return result

    def set(self, library: str, cell: str, message: str, base_revision: int, author: str, role: str) -> dict[str, Any]:
        path = self.path(library, cell)
        text(message, "Cell note", 8000)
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
