"""Bounded read-only symbol exports, cached by library identity and view mtime."""

from __future__ import annotations

import fcntl
import json
import math
import os
import tempfile
from pathlib import Path
from typing import Any, Callable, Sequence

from .requests import RequestError, name, obj
from .symbols import (
    MAX_FILE_BYTES,
    MAX_SYMBOLS,
    SymbolPackageError,
    build_package,
    decode_bridge_skill_output,
    export_package,
    library_identity,
    load_package,
    parse_skill_value,
    write_package,
)

MAX_MASTERS = 32
MAX_RESPONSE_BYTES = 8 * 1024 * 1024


def masters(payload: Any) -> list[dict[str, str]]:
    obj(payload, ("masters",))
    values = payload["masters"]
    if not isinstance(values, list) or len(values) > MAX_MASTERS:
        raise RequestError(f"Request at most {MAX_MASTERS} symbol masters.")
    result = []
    for value in values:
        obj(value, ("library", "cell", "view"))
        master = {key: name(value[key]) for key in ("library", "cell", "view")}
        if master not in result:
            result.append(master)
    return result


def metadata_query(library: str, cells: list[str]) -> str:
    literal = " ".join(json.dumps(cell) for cell in cells)
    return f'''let((lib master view path)
      lib=ddGetObj("{library}")
      if(lib then sprintf(nil "%L" list(lib~>readPath
        foreach(mapcar cell list({literal})
          master=ddGetObj("{library}" cell "symbol" "*")
          view=ddGetObj("{library}" cell "symbol")
          path=if(master then master~>readPath else when(view view~>readPath))
          list(cell when(path fileTimeModified(path))))))
        else sprintf(nil "%L" list("MISSING"))))'''


def atomic_json(path: Path, value: dict[str, Any]) -> None:
    descriptor, temporary = tempfile.mkstemp(prefix=".metadata-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(value, stream, allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        Path(temporary).unlink(missing_ok=True)


class SymbolCache:
    def __init__(
        self,
        directory: Path,
        host: str | None,
        port: int,
        configured: Sequence[dict[str, Any]] = (),
        client_factory: Callable[..., Any] | None = None,
        decoder: Callable[[str], str] | None = None,
    ) -> None:
        self.directory, self.host, self.port = directory, host, port
        self.configured, self.client_factory, self.decoder = configured, client_factory, decoder

    def fetch(self, payload: Any) -> dict[str, Any]:
        requested = masters(payload)
        response: dict[str, Any] = {"packages": [], "errors": []}
        if not self.host or not requested:
            return response
        groups: dict[str, list[str]] = {}
        for master in requested:
            if master["view"] != "symbol":
                response["errors"].append({"library": master["library"], "message": "Only symbol views are supported."})
            else:
                groups.setdefault(master["library"], []).append(master["cell"])
        for library, cells in groups.items():
            try:
                packages, errors = self.library(library, cells)
                response["errors"].extend(errors)
                for package in packages:
                    candidate = {"packages": [*response["packages"], package], "errors": response["errors"]}
                    if len(json.dumps(candidate, allow_nan=False).encode("utf-8")) > MAX_RESPONSE_BYTES - 32768:
                        response["errors"].append(
                            {
                                "library": library,
                                "cell": package["symbols"][0]["cell"],
                                "view": "symbol",
                                "message": "Symbol exceeds the remaining response size limit.",
                            }
                        )
                    else:
                        response["packages"].append(package)
            except (ImportError, OSError, RuntimeError, ValueError) as error:
                response["errors"].append({"library": library, "message": str(error)[:300]})
        if len(json.dumps(response, allow_nan=False).encode("utf-8")) > MAX_RESPONSE_BYTES:
            raise RequestError("Symbol cache response exceeds the size limit.")
        return response

    def metadata(self, library: str, cells: list[str]) -> tuple[str, dict[str, Any]]:
        if self.client_factory is None or self.decoder is None:
            from virtuoso_bridge import VirtuosoClient, decode_skill_output

            self.client_factory, self.decoder = VirtuosoClient.local, decode_skill_output
        with self.client_factory(host=self.host, port=self.port, timeout=15) as client:
            result = client.execute_skill(metadata_query(library, cells), timeout=15)
        if not result.ok:
            raise SymbolPackageError("Bridge could not read symbol freshness metadata.")
        rows = parse_skill_value(decode_bridge_skill_output(result.output, self.decoder))
        if not isinstance(rows, list) or len(rows) != 2 or not isinstance(rows[0], str):
            raise SymbolPackageError("Library is missing or returned invalid symbol metadata.")
        identity = library_identity(rows[0])
        if not isinstance(rows[1], list) or len(rows[1]) != len(cells):
            raise SymbolPackageError("Bridge returned invalid symbol modification times.")
        times: dict[str, Any] = {}
        for row in rows[1]:
            if not isinstance(row, list) or len(row) != 2 or row[0] not in cells or row[0] in times:
                raise SymbolPackageError("Bridge returned invalid symbol modification times.")
            stamp = row[1]
            if stamp is not None and (
                isinstance(stamp, bool) or not isinstance(stamp, (int, float)) or not math.isfinite(stamp)
            ):
                raise SymbolPackageError("Bridge returned an invalid symbol modification time.")
            times[row[0]] = stamp
        return identity, times

    def library(self, library: str, cells: list[str]) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        with (self.directory / (library + ".lock")).open("a", encoding="utf-8") as lock:
            os.chmod(lock.name, 0o600)
            fcntl.flock(lock, fcntl.LOCK_EX)
            identity, times = self.metadata(library, cells)
            configured = {
                symbol["cell"]
                for package in self.configured
                if package["library"] == {"name": library, "identity": identity}
                for symbol in package["symbols"]
                if symbol["view"] == "symbol"
            }
            cells = [cell for cell in cells if cell not in configured]
            if not cells:
                return [], []
            path = self.directory / (library + ".json")
            meta = self.directory / (library + ".json.meta")
            cached: dict[str, Any] = {}
            stamps: dict[str, Any] = {}
            try:
                package = load_package(path)
                if meta.stat().st_size > MAX_FILE_BYTES:
                    raise SymbolPackageError("Symbol cache metadata exceeds the size limit.")
                metadata = json.loads(meta.read_text(encoding="utf-8"))
                if (
                    isinstance(metadata, dict)
                    and metadata.get("digest") == package["digest"]
                    and package["library"] == {"name": library, "identity": identity}
                    and isinstance(metadata.get("mtimes"), dict)
                ):
                    cached = {symbol["cell"]: symbol for symbol in package["symbols"]}
                    stamps = metadata["mtimes"]
            except (OSError, ValueError):
                pass
            pending = [
                cell for cell in cells if cell not in cached or times[cell] is None or stamps.get(cell) != times[cell]
            ]
            available = {cell: cached[cell] for cell in cells if cell not in pending}
            errors = []
            exported = False
            for cell in pending:
                try:
                    fresh = export_package(
                        library,
                        [cell],
                        self.host or "",
                        self.port,
                        client_factory=self.client_factory,
                        decoder=self.decoder,
                    )
                    if fresh["library"]["identity"] != identity:
                        raise SymbolPackageError("Library identity changed during symbol export. Reload the schematic.")
                    symbol = fresh["symbols"][0]
                    cached.pop(symbol["cell"], None)
                    cached[symbol["cell"]] = symbol
                    available[cell] = symbol
                    stamps[cell] = times[cell]
                    exported = True
                except (ImportError, OSError, RuntimeError, ValueError) as error:
                    errors.append({"library": library, "cell": cell, "view": "symbol", "message": str(error)[:300]})
            if exported:
                while cached:
                    try:
                        if len(cached) > MAX_SYMBOLS:
                            raise SymbolPackageError("Symbol cache is full.")
                        package = build_package(library, identity, list(cached.values()))
                        write_package(path, package, force=True)
                        atomic_json(
                            meta, {"digest": package["digest"], "mtimes": {cell: stamps.get(cell) for cell in cached}}
                        )
                        break
                    except SymbolPackageError:
                        cached.pop(next(iter(cached)))
                if not cached:
                    path.unlink(missing_ok=True)
                    meta.unlink(missing_ok=True)
            return [build_package(library, identity, [available[cell]]) for cell in cells if cell in available], errors
