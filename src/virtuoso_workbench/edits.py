"""Revisioned cell edit proposals. This store never writes OA."""

from __future__ import annotations

import fcntl
import json
import os
import re
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Iterator

from .requests import RequestError, conflict, name, obj, os_user, text, timestamp, validate_changes
from .server import revision

SCHEMA = "virtuoso-workbench/cell-edit-v1"
MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_LIST_BYTES = 8 * 1024 * 1024
EditHistory = list[dict[str, Any]]


class EditStore:
    def __init__(
        self,
        directory: Path,
        snapshot_reader: Callable[[str, str], dict[str, Any]] | None = None,
        master_reader: Callable[[dict[str, Any]], list[str]] | None = None,
    ) -> None:
        self.directory, self.snapshot_reader, self.master_reader = directory, snapshot_reader, master_reader

    def path(self, library: str, cell: str) -> Path:
        if name(library) in (".", ".."):
            raise RequestError("Invalid cell edit path.")
        if not isinstance(cell, str) or not re.fullmatch(r"[A-Za-z0-9_. -]{1,128}", cell) or cell in (".", ".."):
            raise RequestError("Invalid cell edit path.")
        if self.directory.is_symlink() or (self.directory / library).is_symlink():
            raise RuntimeError("Cell edit directories must not be symlinks.")
        return self.directory / library / (cell + ".json")

    def read(self, library: str, cell: str) -> dict[str, Any] | None:
        path = self.path(library, cell)
        try:
            with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "rb") as handle:
                raw = handle.read(MAX_FILE_BYTES + 1)
        except FileNotFoundError:
            return None
        if len(raw) > MAX_FILE_BYTES:
            raise RuntimeError("Stored cell edit exceeds the file size limit.")
        value: dict[str, Any] = json.loads(raw)
        if (
            not isinstance(value, dict)
            or value.get("schema") != SCHEMA
            or value.get("library") != library
            or value.get("cell") != cell
            or type(value.get("revision")) is not int
        ):
            raise RuntimeError("Invalid stored cell edit.")
        return value

    def show(self, library: str, cell: str) -> dict[str, Any]:
        value = self.read(library, cell)
        return {
            "edit": value if value and not value.get("deleted") else None,
            "revision": value["revision"] if value else 0,
        }

    def list(self) -> list[dict[str, Any]]:
        if self.directory.is_symlink():
            raise RuntimeError("Cell edit directories must not be symlinks.")
        result: list[dict[str, Any]] = []
        size = 2
        for path in sorted(self.directory.glob("*/*.json")):
            edit = self.show(path.parent.name, path.stem)["edit"]
            if edit is None:
                continue
            summary = {
                key: edit[key]
                for key in ("library", "cell", "view", "revision", "base_revision", "updated_at", "updated_by")
            }
            size += len(json.dumps(summary).encode("utf-8")) + 2
            if len(result) >= 10000 or size > MAX_LIST_BYTES - 128:
                raise RuntimeError("Cell edit list exceeds the size limit.")
            result.append(summary)
        return result

    @contextmanager
    def locked(self, library: str, cell: str) -> Iterator[Path]:
        path = self.path(library, cell)
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        path.parent.mkdir(mode=0o700, exist_ok=True)
        descriptor = os.open(path.with_suffix(".lock"), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            os.fchmod(descriptor, 0o600)
            fcntl.flock(descriptor, fcntl.LOCK_EX)
            yield path
        finally:
            os.close(descriptor)

    def write(self, path: Path, edit: dict[str, Any]) -> None:
        payload = json.dumps(edit, ensure_ascii=False, allow_nan=False).encode("utf-8")
        if len(payload) > MAX_FILE_BYTES:
            raise RequestError("Cell edit exceeds the file size limit.")
        descriptor, filename = tempfile.mkstemp(prefix=".edit-", dir=path.parent)
        try:
            with os.fdopen(descriptor, "wb") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(filename, path)
            directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            Path(filename).unlink(missing_ok=True)

    def save(self, library: str, cell: str, payload: Any) -> dict[str, Any]:
        obj(payload, ("expected_revision", "base_revision", "view", "changes", "author"), ("source",))
        expected = payload["expected_revision"]
        if type(expected) is not int or expected < 0:
            raise RequestError("Expected revision must be a nonnegative integer.")
        base = text(payload["base_revision"], "Base revision", 128, 1)
        view = name(payload["view"])
        author = text(payload["author"], "Author", 128, 1)
        with self.locked(library, cell) as path:
            previous = self.read(library, cell)
            if expected != (previous["revision"] if previous else 0):
                raise conflict("Cell edit changed. Reload before saving.")
            if self.snapshot_reader is None:
                raise RuntimeError("The cell edit store is read-only.")
            snapshot = self.snapshot_reader(library, cell)
            if snapshot["library"] != library or snapshot["cell"] != cell or snapshot["view"] != view:
                raise RequestError("Cell edit target does not match the snapshot.")
            if revision(snapshot) != base:
                raise conflict("The schematic changed. Read a new snapshot.")
            changes = validate_changes(payload["changes"], snapshot, self.master_reader)
            edit = {
                "schema": SCHEMA,
                "library": library,
                "cell": cell,
                "view": view,
                "base_revision": base,
                "revision": expected + 1,
                "updated_at": timestamp(time.time()),
                "updated_by": author,
                "changes": changes,
                "history": self.history(previous),
                "deleted": False,
            }
            self.write(path, edit)
            return {"edit": edit, "revision": edit["revision"]}

    def history(self, previous: dict[str, Any] | None) -> EditHistory:
        if previous is None:
            return []
        return [*previous["history"], {key: value for key, value in previous.items() if key != "history"}][-20:]

    def delete(self, library: str, cell: str, expected: int) -> dict[str, Any]:
        if type(expected) is not int or expected < 0:
            raise RequestError("Expected revision must be a nonnegative integer.")
        with self.locked(library, cell) as path:
            previous = self.read(library, cell)
            if expected != (previous["revision"] if previous else 0):
                raise conflict("Cell edit changed. Reload before discarding.")
            if previous is None or previous.get("deleted"):
                raise RequestError("Cell edit not found.", "not-found", 3)
            deleted = {
                **previous,
                "revision": expected + 1,
                "changes": [],
                "deleted": True,
                "updated_at": timestamp(time.time()),
                "updated_by": os_user(),
                "history": self.history(previous),
            }
            self.write(path, deleted)
            return {"edit": None, "revision": deleted["revision"]}
