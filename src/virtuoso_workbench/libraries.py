"""Bounded library metadata reads. No OA objects are opened for editing."""

from __future__ import annotations

import json
import math
import posixpath
from datetime import datetime, timezone
from http import HTTPStatus
from typing import Any, Sequence

from .requests import RequestError, name
from .server import WorkbenchError
from .symbols import SymbolPackageError, decode_bridge_skill_output, parse_skill_value

MAX_CELLS = 10000
MAX_LIBRARIES = 2000
MAX_VIEWS = 128
MAX_RESPONSE_BYTES = 8 * 1024 * 1024

LIBRARIES_QUERY = """let((libs)
  libs=ddGetLibList()
  if(length(libs)>2000 then sprintf(nil "%L" list("LIMIT"))
    else sprintf(nil "%L" list("OK" foreach(mapcar lib libs list(lib~>name lib~>readPath))))))"""

CELLS_QUERY = """let((lib rows master path result)
  lib=car(setof(item ddGetLibList() item~>name=="@LIB@"))
  cond(
    (!lib sprintf(nil "%L" list("MISSING")))
    (length(lib~>cells)>10000 sprintf(nil "%L" list("LIMIT")))
    (t
      rows=foreach(mapcar cell lib~>cells
        when(length(cell~>views)>128 error("Library view count limit exceeded"))
        list(cell~>name foreach(mapcar view cell~>views
          master=ddGetObj(lib~>name cell~>name view~>name "*")
          path=if(master then master~>readPath else view~>readPath)
          list(view~>name when(master ddMapGetFileViewType(master))
            when(master master~>name) fileTimeModified(path)
            ddGetObjOwner(if(master then master else view))))))
      result=sprintf(nil "%L" list("OK" rows))
      if(strlen(result)>8388608 then sprintf(nil "%L" list("LIMIT")) else result))))"""


def kind(path: str, reference_roots: Sequence[str] = ()) -> str:
    path = posixpath.normpath(path)
    if reference_roots:
        for root in reference_roots:
            root = posixpath.normpath(root)
            if path == root or path.startswith(root.rstrip("/") + "/"):
                return "reference"
    elif "/tools.lnx86/dfII/" in path or "/tools/dfII/" in path:
        return "reference"
    return "project"


def reference_root(value: str) -> str:
    if not isinstance(value, str) or not value.startswith("/") or "\x00" in value or len(value) > 4096:
        raise RequestError("Reference roots must be absolute container paths.")
    return posixpath.normpath(value)


def mtime(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (float, int)) or not math.isfinite(value):
        raise RuntimeError("Bridge returned an invalid epoch modification time.")
    try:
        return datetime.fromtimestamp(value, timezone.utc).isoformat().replace("+00:00", "Z")
    except (OverflowError, OSError, ValueError) as error:
        raise RuntimeError("Bridge modification time is outside the supported range.") from error


def bounded(value: dict[str, Any]) -> dict[str, Any]:
    if len(json.dumps(value, allow_nan=False).encode("utf-8")) > MAX_RESPONSE_BYTES:
        raise WorkbenchError("Library response exceeds the size limit.", HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
    return value


def _read(query: str, host: str, port: int) -> list[Any]:
    from virtuoso_bridge import VirtuosoClient, decode_skill_output

    with VirtuosoClient.local(host=host, port=port, timeout=30) as client:
        result = client.execute_skill(query, timeout=30)
    if not result.ok:
        raise RuntimeError("Bridge could not read library metadata.")
    if not isinstance(result.output, str) or len(result.output.encode("utf-8")) > MAX_RESPONSE_BYTES:
        raise WorkbenchError("Library response exceeds the size limit.", HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
    try:
        rows = parse_skill_value(decode_bridge_skill_output(result.output, decode_skill_output))
    except SymbolPackageError as error:
        raise RuntimeError("Bridge returned malformed library metadata.") from error
    if rows == ["MISSING"]:
        raise RequestError("Library not found in the live library list.", "not-found", 3)
    if rows == ["LIMIT"]:
        raise WorkbenchError("Library inventory exceeds the supported limits.", HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
    if not isinstance(rows, list) or len(rows) != 2 or rows[0] != "OK":
        raise RuntimeError("Bridge returned invalid library metadata.")
    if rows[1] is None:
        return []
    if not isinstance(rows[1], list):
        raise RuntimeError("Bridge returned an invalid library list.")
    return rows[1]


def _string(value: Any, nullable: bool = False) -> str | None:
    if value is None and nullable:
        return None
    if not isinstance(value, str) or not value or len(value) > 4096 or "\x00" in value:
        raise RuntimeError("Bridge returned invalid library text.")
    return value


def read_libraries(host: str | None, port: int, reference_roots: Sequence[str] = ()) -> dict[str, Any]:
    if host is None:
        libraries = [("examples", "/demo/projects/examples"), ("demo_reference", "/demo/tools/dfII/reference")]
    else:
        libraries = _read(LIBRARIES_QUERY, host, port)
    if len(libraries) > MAX_LIBRARIES:
        raise RuntimeError("Library count limit exceeded.")
    result = []
    for row in libraries:
        if not isinstance(row, (list, tuple)) or len(row) != 2:
            raise RuntimeError("Bridge returned an invalid library record.")
        library, path = row
        _string(path)
        if not path.startswith("/"):
            raise RuntimeError("Bridge returned a relative library path.")
        result.append({"name": name(library), "path": path, "kind": kind(path, reference_roots)})
    return bounded({"source": "virtuoso" if host else "demo", "libraries": result})


def read_cells(library: str, host: str | None, port: int) -> dict[str, Any]:
    library = name(library)
    if host is None:
        if library not in ("examples", "demo_reference"):
            raise RequestError("Demo library not found.", "not-found", 3)
        rows = [
            [
                "amplifier",
                [
                    ["schematic", "schematic", "sch.oa", 1760000000, "demo-owner"],
                    ["symbol", "schematicSymbol", "symbol.oa", 1760000001, "demo-owner"],
                ],
            ],
            ["layout_only", [["layout", "maskLayout", "layout.oa", 1750000000, "demo-owner"]]],
            [
                "controller",
                [["maestro", None, None, None, None], ["veriloga", "text", "model.va", 1740000000, "demo-owner"]],
            ],
        ]
    else:
        rows = _read(CELLS_QUERY.replace("@LIB@", library), host, port)
    if len(rows) > MAX_CELLS:
        raise WorkbenchError("Library cell count exceeds the limit.", HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
    cells = []
    seen: set[str] = set()
    for row in rows:
        if not isinstance(row, list) or len(row) != 2:
            raise RuntimeError("Bridge returned an invalid cell record.")
        cell = name(row[0])
        if cell in seen:
            raise RuntimeError("Bridge returned a duplicate cell.")
        seen.add(cell)
        raw_views = [] if row[1] is None else row[1]
        if not isinstance(raw_views, list) or len(raw_views) > MAX_VIEWS:
            raise RuntimeError("Bridge returned an invalid view list.")
        views = []
        for view in raw_views:
            if not isinstance(view, list) or len(view) != 5:
                raise RuntimeError("Bridge returned an invalid view record.")
            views.append(
                {
                    "name": _string(view[0]),
                    "type": _string(view[1], True),
                    "master": _string(view[2], True),
                    "mtime": mtime(view[3]),
                    "owner": _string(view[4], True),
                }
            )
        cells.append({"name": cell, "views": views})
    return bounded({"source": "virtuoso" if host else "demo", "library": library, "cells": cells})


def read_demo_snapshot(demo: dict[str, Any], library: str | None = None, cell: str | None = None) -> dict[str, Any]:
    if (library is None and cell is None) or (library == demo["library"] and cell == demo["cell"]):
        return demo
    if library is None or cell is None:
        raise RequestError("A demo schematic needs a library and cell.")
    inventory = read_cells(library, None, 65432)
    if not any(
        row["name"] == cell and any(view["name"] == "schematic" for view in row["views"]) for row in inventory["cells"]
    ):
        raise RequestError("Demo schematic not found.", "not-found", 3)
    return {**demo, "library": library, "cell": cell}
