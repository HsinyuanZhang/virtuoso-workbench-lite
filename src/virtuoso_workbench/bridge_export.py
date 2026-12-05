"""Deterministic offline export of resolved Workbench schematics to Bridge manifests."""

from __future__ import annotations

import copy
import json
import math
import re
from typing import Any, Iterable

from .checks import connectivity_checks, geometry_tolerance
from .orientation import ORIENTATIONS
from .requests import RequestError, apply_changes
from .server import revision
from .symbols import validate_package

MANIFEST_SCHEMA = "virtuoso-bridge-exact-schematic-v1"
PROCESS_MAP_SCHEMA = "virtuoso-bridge-process-map-v1"
PROCESS_NAME = "workbench"

SOURCE_TRANSFORMS: dict[str, dict[str, Any]] = {
    "R0": {"rotation": 0, "mirror": "none"},
    "MY": {"rotation": 0, "mirror": "horizontal"},
    "MX": {"rotation": 0, "mirror": "vertical"},
    "R180": {"rotation": 180, "mirror": "none"},
    "R270": {"rotation": 90, "mirror": "none"},
    "MYR90": {"rotation": 90, "mirror": "horizontal"},
    "MXR90": {"rotation": 90, "mirror": "vertical"},
    "R90": {"rotation": 90, "mirror": "both"},
}

_BARE_SIZE = re.compile(r"[0-9]*\.?[0-9]+")


def _issue(code: str, message: str, **fields: Any) -> dict[str, Any]:
    return {"code": code, "message": message, **fields}


def _finite(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _clean(value: float) -> float:
    result = round(float(value), 12)
    return 0.0 if result == 0 else result


def _point(value: Any) -> list[float] | None:
    if not isinstance(value, (list, tuple)) or len(value) != 2 or not all(_finite(item) for item in value):
        return None
    return [_clean(float(value[0])), _clean(float(value[1]))]


def _source_point(point: list[float]) -> dict[str, float]:
    return {"x": _clean(point[0]), "y": _clean(-point[1])}


def _transform_anchor(anchor: list[float], orientation: str) -> list[float]:
    matrix = ORIENTATIONS[orientation]
    x, y = float(anchor[0]), float(anchor[1])
    return [matrix[0][0] * x + matrix[0][1] * y, matrix[1][0] * x + matrix[1][1] * y]


def _first_anchor(symbol: dict[str, Any], terminal_name: str) -> list[float] | None:
    for terminal in symbol["terminals"]:
        if terminal["name"] != terminal_name:
            continue
        for figure in terminal.get("pin_figures", []):
            anchors = figure.get("anchors", [])
            if anchors:
                return [float(anchors[0][0]), float(anchors[0][1])]
    return None


def _symbol_index(
    symbols: Iterable[dict[str, Any]], errors: list[dict[str, Any]]
) -> dict[tuple[str, str, str], dict[str, Any]]:
    index: dict[tuple[str, str, str], dict[str, Any]] = {}
    for package in symbols:
        try:
            package = validate_package(package)
        except ValueError as error:
            errors.append(_issue("invalid-symbol-package", str(error)))
            continue
        library = package["library"]["name"]
        for symbol in package["symbols"]:
            key = (library, symbol["cell"], symbol["view"])
            item = {"package": package, "symbol": symbol}
            if key in index:
                existing = index[key]
                if existing["package"]["library"] != package["library"] or existing["symbol"] != symbol:
                    errors.append(
                        _issue(
                            "duplicate-symbol",
                            f"More than one symbol package binds {library}/{symbol['cell']}/{symbol['view']}.",
                            library=library,
                            cell=symbol["cell"],
                            view=symbol["view"],
                        )
                    )
            else:
                index[key] = item
    return index


def _master_key(instance: dict[str, Any]) -> tuple[str, str, str]:
    return (str(instance["library"]), str(instance["master"]), str(instance.get("master_view") or "symbol"))


def _terminal_hints(changes: list[dict[str, Any]]) -> dict[str, list[str]]:
    added: set[str] = set()
    hints: dict[str, set[str]] = {}
    for change in changes:
        if change.get("op") == "add-instance":
            added.add(str(change["name"]))
            hints.setdefault(str(change["name"]), set())
        elif change.get("op") == "connect":
            for endpoint in change.get("endpoints", []):
                instance = str(endpoint.get("instance", ""))
                if instance in added:
                    hints.setdefault(instance, set()).add(str(endpoint.get("terminal", "")))
    return {instance: sorted(names) for instance, names in hints.items()}


def result_snapshot(
    snapshot: dict[str, Any], changes: list[dict[str, Any]], symbols: Iterable[dict[str, Any]]
) -> dict[str, Any]:
    """Apply an edit proposal and resolve terminal positions and instance parameters.

    The returned object contains ``snapshot``, ``parameters``, ``errors``, and
    ``warnings``. The snapshot is fully resolved for the geometry-first second
    layer; diagnostics that depend on the pre-edit terminal positions are kept
    beside it rather than encoded in the schematic data.
    """

    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    packages = list(symbols)
    index = _symbol_index(packages, errors)
    hints = _terminal_hints(changes)

    def master_reader(change: dict[str, Any]) -> list[str]:
        key = (str(change["library"]), str(change["cell"]), str(change.get("view") or "symbol"))
        item = index.get(key)
        if item is not None:
            return [terminal["name"] for terminal in item["symbol"]["terminals"]]
        return hints.get(str(change.get("name", "")), [])

    try:
        validated, result = apply_changes(changes, snapshot, master_reader=master_reader, preview=False)
    except RequestError as error:
        errors.append(_issue("invalid-changes", str(error)))
        validated, result = [], copy.deepcopy(snapshot)

    parameters: dict[str, dict[str, str]] = {}
    for change in validated:
        operation = change.get("op")
        if operation == "add-instance":
            parameters[str(change["name"])] = copy.deepcopy(change.get("parameters", {}))
        elif operation == "remove-instance":
            parameters.pop(str(change["name"]), None)
        elif operation == "set-parameters":
            parameters.setdefault(str(change["instance"]), {}).update(copy.deepcopy(change["parameters"]))

    original_names = {instance["name"] for instance in snapshot.get("instances", [])}
    for instance in result.get("instances", []):
        if instance["name"] in original_names:
            warnings.append(
                _issue(
                    "parameters-not-captured",
                    f"Parameters of pre-existing instance {instance['name']} are not captured in the snapshot.",
                    instance=instance["name"],
                )
            )
        elif not instance.get("library_identity"):
            warnings.append(
                _issue(
                    "master-validation-deferred",
                    f"Added instance {instance['name']} has no captured library identity; Bridge master validation is the authoritative check.",
                    instance=instance["name"],
                )
            )

    tolerance = geometry_tolerance(result)
    for instance in sorted(result.get("instances", []), key=lambda item: item["name"]):
        xy = _point(instance.get("xy"))
        if xy is None:
            errors.append(
                _issue(
                    "instance-without-xy", f"Instance {instance['name']} has no xy position.", instance=instance["name"]
                )
            )
            continue
        instance["xy"] = xy
        orientation = instance.get("orientation")
        if orientation not in ORIENTATIONS:
            errors.append(
                _issue(
                    "unsupported-orientation",
                    f"Instance {instance['name']} has unsupported orientation {orientation!r}.",
                    instance=instance["name"],
                )
            )
            continue
        key = _master_key(instance)
        item = index.get(key)
        if item is None:
            errors.append(
                _issue(
                    "missing-symbol",
                    f"No complete symbol package binds {key[0]}/{key[1]}/{key[2]}.",
                    instance=instance["name"],
                    library=key[0],
                    cell=key[1],
                    view=key[2],
                )
            )
            continue
        symbol = item["symbol"]
        package = item["package"]
        if instance.get("library_identity") and instance["library_identity"] != package["library"]["identity"]:
            errors.append(
                _issue(
                    "library-identity-mismatch",
                    f"Snapshot instance {instance['name']} belongs to a different library identity than its symbol package.",
                    instance=instance["name"],
                )
            )
        if not symbol.get("complete"):
            errors.append(
                _issue(
                    "incomplete-symbol",
                    f"Symbol {key[0]}/{key[1]}/{key[2]} is incomplete.",
                    instance=instance["name"],
                    library=key[0],
                    cell=key[1],
                    view=key[2],
                )
            )
        symbol_names = {terminal["name"] for terminal in symbol["terminals"]}
        for terminal in sorted(instance.get("terminals", []), key=lambda row: row["name"]):
            if terminal["name"] not in symbol_names:
                errors.append(
                    _issue(
                        "symbol-mismatch",
                        f"Terminal {instance['name']}.{terminal['name']} is absent from the symbol master.",
                        instance=instance["name"],
                        terminal=terminal["name"],
                    )
                )
                continue
            anchor = _first_anchor(symbol, terminal["name"])
            if anchor is None:
                errors.append(
                    _issue(
                        "incomplete-symbol",
                        f"Symbol terminal {key[1]}.{terminal['name']} has no pin anchor.",
                        instance=instance["name"],
                        terminal=terminal["name"],
                    )
                )
                continue
            offset = _transform_anchor(anchor, orientation)
            computed = [_clean(xy[0] + offset[0]), _clean(xy[1] + offset[1])]
            old = _point(terminal.get("xy"))
            if instance["name"] in original_names and old is not None and math.dist(old, computed) > tolerance:
                errors.append(
                    _issue(
                        "symbol-mismatch",
                        f"Computed terminal xy for {instance['name']}.{terminal['name']} differs from the snapshot terminal xy.",
                        instance=instance["name"],
                        terminal=terminal["name"],
                        snapshot_xy=old,
                        computed_xy=computed,
                    )
                )
            terminal["xy"] = computed
            terminal["source_pin_anchors"] = [computed]

    return {"snapshot": result, "parameters": parameters, "errors": errors, "warnings": warnings}


def _endpoint_key(net: str, point: list[float], tolerance: float) -> tuple[str, int, int]:
    return (net, round(point[0] / tolerance), round(point[1] / tolerance))


def _sort_point(value: list[float]) -> tuple[float, float]:
    return (float(value[0]), float(value[1]))


def snapshot_to_manifest(
    result: dict[str, Any],
    parameters: dict[str, dict[str, str]],
    symbols: Iterable[dict[str, Any]],
    *,
    output_library: str,
    output_cell: str,
    grid: float = 0.0625,
) -> dict[str, Any]:
    """Translate a fully resolved result snapshot into Bridge 1.0 input files."""

    return _snapshot_to_manifest(
        result,
        parameters,
        symbols,
        output_library=output_library,
        output_cell=output_cell,
        grid=grid,
        initial_errors=[],
        initial_warnings=[],
        base_revision=None,
    )


def _snapshot_to_manifest(
    result: dict[str, Any],
    parameters: dict[str, dict[str, str]],
    symbols: Iterable[dict[str, Any]],
    *,
    output_library: str,
    output_cell: str,
    grid: float,
    initial_errors: list[dict[str, Any]],
    initial_warnings: list[dict[str, Any]],
    base_revision: str | None,
) -> dict[str, Any]:
    errors = copy.deepcopy(initial_errors)
    warnings = copy.deepcopy(initial_warnings)
    if not _finite(grid) or float(grid) <= 0:
        raise ValueError("grid must be a positive finite number")
    grid = float(grid)
    packages = list(symbols)
    index = _symbol_index(packages, errors)

    tolerance = geometry_tolerance(result)
    for finding in connectivity_checks(result):
        finding_item = {key: copy.deepcopy(value) for key, value in finding.items() if key != "severity"}
        if finding["severity"] == "error":
            errors.append(finding_item)
        else:
            warnings.append(finding_item)

    instance_rows: list[dict[str, Any]] = []
    terminal_locations: list[dict[str, Any]] = []
    pin_rows: list[dict[str, Any]] = []
    occurrences: list[dict[str, Any]] = []
    nets: set[str] = set()
    bounds_points: list[list[float]] = []
    devices: dict[str, dict[str, Any]] = {}

    for instance in sorted(result.get("instances", []), key=lambda row: row["name"]):
        xy = _point(instance.get("xy"))
        orientation = instance.get("orientation")
        if xy is None or orientation not in ORIENTATIONS:
            if xy is None:
                errors.append(
                    _issue(
                        "instance-without-xy",
                        f"Instance {instance['name']} has no xy position.",
                        instance=instance["name"],
                    )
                )
            if orientation not in ORIENTATIONS:
                errors.append(
                    _issue(
                        "unsupported-orientation",
                        f"Instance {instance['name']} has unsupported orientation {orientation!r}.",
                        instance=instance["name"],
                    )
                )
            continue
        bounds_points.append(xy)
        key = _master_key(instance)
        item = index.get(key)
        if item is None:
            errors.append(
                _issue(
                    "missing-symbol",
                    f"No complete symbol package binds {key[0]}/{key[1]}/{key[2]}.",
                    instance=instance["name"],
                    library=key[0],
                    cell=key[1],
                    view=key[2],
                )
            )
            continue
        symbol = item["symbol"]
        anchors: dict[str, list[float]] = {}
        offsets: dict[str, list[float]] = {}
        for terminal in sorted(symbol["terminals"], key=lambda row: row["name"]):
            anchor = _first_anchor(symbol, terminal["name"])
            if anchor is None:
                errors.append(
                    _issue(
                        "incomplete-symbol",
                        f"Symbol terminal {key[1]}.{terminal['name']} has no pin anchor.",
                        instance=instance["name"],
                        terminal=terminal["name"],
                    )
                )
                continue
            anchors[terminal["name"]] = anchor
            offsets[terminal["name"]] = [_clean(anchor[0] / grid), _clean(anchor[1] / grid)]
        if not offsets:
            errors.append(
                _issue(
                    "incomplete-symbol",
                    f"Symbol {key[0]}/{key[1]}/{key[2]} has no pin offsets.",
                    instance=instance["name"],
                )
            )
            continue

        device_class = f"{key[0]}/{key[1]}/{key[2]}"
        instance_parameters = copy.deepcopy(parameters.get(instance["name"], {}))
        for parameter, value in sorted(instance_parameters.items()):
            if parameter in ("w", "l") and _BARE_SIZE.fullmatch(str(value)):
                errors.append(
                    _issue(
                        "ambiguous-parameter-unit",
                        f"Parameter {instance['name']}.{parameter} is a bare number; include a unit.",
                        instance=instance["name"],
                        parameter=parameter,
                        value=value,
                    )
                )
        if device_class in devices:
            merged = set(devices[device_class]["parameterMap"]) | set(instance_parameters)
            devices[device_class]["parameterMap"] = {parameter: parameter for parameter in sorted(merged)}
        else:
            devices[device_class] = {
                "library": key[0],
                "cell": key[1],
                "view": key[2],
                "pinOffsets": offsets,
                "parameterMap": {parameter: parameter for parameter in sorted(instance_parameters)},
            }

        nodes = []
        for terminal in sorted(instance.get("terminals", []), key=lambda row: row["name"]):
            net = terminal.get("net")
            if net:
                terminal_xy = _point(terminal.get("xy"))
                if terminal_xy is not None:
                    terminal_locations.append(
                        {
                            "kind": "instance",
                            "instance": instance["name"],
                            "terminal": terminal["name"],
                            "net": net,
                            "xy": terminal_xy,
                        }
                    )
                nets.add(net)
                nodes.append({"sourcePinName": terminal["name"], "pinName": terminal["name"], "netName": net})
        if not nodes:
            errors.append(
                _issue(
                    "instance-without-connected-terminal",
                    f"Instance {instance['name']} has no connected terminal.",
                    instance=instance["name"],
                )
            )
        instance_rows.append(
            {
                "id": instance["name"],
                "reference": instance["name"],
                "deviceClass": device_class,
                "sourcePosition": _source_point(xy),
                "sourceTransform": copy.deepcopy(SOURCE_TRANSFORMS[orientation]),
                "nodes": nodes,
                "sourceParameters": {key2: instance_parameters[key2] for key2 in sorted(instance_parameters)},
            }
        )

    pin_directions = []
    for pin in sorted(result.get("pins", []), key=lambda row: row["name"]):
        xy = _point(pin.get("xy"))
        if xy is None:
            errors.append(_issue("pin-without-xy", f"Pin {pin['name']} has no xy position.", pin=pin["name"]))
            continue
        bounds_points.append(xy)
        net = pin.get("net")
        if net:
            nets.add(net)
        if pin["name"] != net:
            errors.append(
                _issue(
                    "pin-net-name-mismatch",
                    f"Pin {pin['name']} must use a net with the same name for Virtuoso import.",
                    pin=pin["name"],
                    net=net,
                )
            )
        orientation = pin.get("orientation") or "R0"
        if orientation not in ORIENTATIONS:
            errors.append(
                _issue(
                    "unsupported-orientation",
                    f"Pin {pin['name']} has unsupported orientation {orientation!r}.",
                    pin=pin["name"],
                )
            )
            orientation = "R0"
        pin_rows.append({"name": pin["name"], "netName": net})
        occurrences.append(
            {
                "occurrenceId": f"pin:{pin['name']}",
                "name": pin["name"],
                "netName": net,
                "sourcePosition": _source_point(xy),
                "sourceTransform": {},
                "targetOrient": orientation,
            }
        )
        terminal_locations.append({"kind": "pin", "pin": pin["name"], "net": net, "xy": xy})
        pin_directions.append({"name": pin["name"], "direction": pin.get("direction", "inputOutput")})

    terminal_locations.sort(
        key=lambda row: (
            0 if row["kind"] == "instance" else 1,
            row.get("instance", row.get("pin", "")),
            row.get("terminal", ""),
        )
    )

    junction_keys: dict[tuple[str, int, int], dict[str, Any]] = {}
    route_rows: list[dict[str, Any]] = []
    wires = sorted(
        result.get("wires", []),
        key=lambda row: (row["net"], json.dumps(row["points"], sort_keys=True, separators=(",", ":"))),
    )

    def endpoint_at(net: str, point: list[float], wire_index: int, end: str) -> dict[str, Any]:
        matches_same: list[dict[str, Any]] = []
        matches_other: list[dict[str, Any]] = []
        for location in terminal_locations:
            if math.dist(point, location["xy"]) <= tolerance:
                (matches_same if location["net"] == net else matches_other).append(location)
        for location in matches_other:
            label = (
                f"{location['instance']}.{location['terminal']}"
                if location["kind"] == "instance"
                else f"pin {location['pin']}"
            )
            errors.append(
                _issue(
                    "wire-endpoint-net-mismatch",
                    f"Wire end on net {net} touches {label} on net {location['net']}.",
                    net=net,
                    points=[list(point)],
                )
            )
        if matches_same:
            location = matches_same[0]
            if location["kind"] == "instance":
                return {
                    "kind": "instance",
                    "instanceId": location["instance"],
                    "pinName": location["terminal"],
                    "sourcePoint": _source_point(point),
                }
            return {
                "kind": "port",
                "instanceId": f"pin:{location['pin']}",
                "pinName": location["pin"],
                "sourcePoint": _source_point(point),
            }
        endpoint_key = _endpoint_key(net, point, tolerance)
        if endpoint_key not in junction_keys:
            junction_keys[endpoint_key] = {"netName": net, "sourcePosition": _source_point(point), "point": list(point)}
        return {
            "kind": "junction",
            "junctionId": "",
            "sourcePoint": _source_point(point),
            "_junctionKey": endpoint_key,
        }

    raw_routes: list[tuple[dict[str, Any], list[list[float]], list[dict[str, Any]]]] = []
    for wire_index, wire in enumerate(wires):
        parsed_points = [_point(point) for point in wire.get("points", [])]
        if any(point is None for point in parsed_points):
            errors.append(
                _issue(
                    "invalid-wire-point",
                    f"Wire {wire_index} on net {wire['net']} has an invalid point.",
                    net=wire["net"],
                )
            )
            continue
        typed_points = [point for point in parsed_points if point is not None]
        if len(typed_points) < 2:
            continue
        bounds_points.extend(typed_points)
        nets.add(wire["net"])
        endpoints = [
            endpoint_at(wire["net"], typed_points[0], wire_index, "start"),
            endpoint_at(wire["net"], typed_points[-1], wire_index, "end"),
        ]
        raw_routes.append((wire, typed_points, endpoints))

    junction_order = sorted(
        junction_keys,
        key=lambda key: (key[0], junction_keys[key]["point"][0], junction_keys[key]["point"][1]),
    )
    junction_ids = {key: f"junction-{position + 1:04d}" for position, key in enumerate(junction_order)}
    junctions: list[dict[str, Any]] = []
    for junction_key in junction_order:
        row = junction_keys[junction_key]
        junctions.append(
            {"id": junction_ids[junction_key], "netName": row["netName"], "sourcePosition": row["sourcePosition"]}
        )

    for position, (wire, route_points, endpoints) in enumerate(raw_routes):
        for endpoint in endpoints:
            if "_junctionKey" in endpoint:
                endpoint["junctionId"] = junction_ids[endpoint.pop("_junctionKey")]
        steps = [{"kind": "bend", "position": _source_point(point)} for point in route_points[1:-1]]
        steps.append(endpoints[1])
        route_rows.append(
            {
                "id": f"route-{position + 1:04d}",
                "netName": wire["net"],
                "start": endpoints[0],
                "steps": steps,
            }
        )

    if not nets:
        errors.append(_issue("no-nets", "The resolved schematic contains no nets."))
    if bounds_points:
        xs = [point[0] for point in bounds_points]
        ys = [point[1] for point in bounds_points]
        min_x, max_x, min_y, max_y = min(xs), max(xs), min(ys), max(ys)
        source_bounds = {
            "minX": _clean(min_x),
            "minY": _clean(-max_y),
            "maxX": _clean(max_x),
            "maxY": _clean(-min_y),
        }
        origin = [_clean(min_x / grid), _clean(min_y / grid)]
    else:
        errors.append(_issue("no-geometry", "The resolved schematic contains no positioned geometry."))
        source_bounds = {"minX": 0.0, "minY": 0.0, "maxX": 0.0, "maxY": 0.0}
        origin = [0.0, 0.0]

    manifest = {
        "schema": MANIFEST_SCHEMA,
        "circuits": [
            {
                "cellName": output_cell,
                "nets": sorted(nets),
                "instances": instance_rows,
                "ports": pin_rows,
                "sourceGeometry": {
                    "bounds": source_bounds,
                    "portOccurrences": occurrences,
                    "junctions": junctions,
                    "routes": route_rows,
                },
            }
        ],
    }
    process_map = {
        "schema": PROCESS_MAP_SCHEMA,
        "gridUnit": grid,
        "sourceScaleInGridUnits": _clean(1.0 / grid),
        "originInGridUnits": origin,
        "localLabelStubInGridUnits": 4.0,
        "processes": {
            PROCESS_NAME: {
                "outputLibrary": output_library,
                "devices": {key: devices[key] for key in sorted(devices)},
            }
        },
    }
    limitations = []
    if pin_directions:
        limitations.append(
            {
                "code": "pin-direction-not-preserved",
                "message": "Bridge creates every imported pin as inputOutput; the Workbench directions are recorded here only.",
                "pins": pin_directions,
            }
        )

    def unique(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        result = []
        seen = set()
        for row in rows:
            key = json.dumps(row, sort_keys=True, separators=(",", ":"), allow_nan=False)
            if key not in seen:
                seen.add(key)
                result.append(row)
        return result

    errors, warnings = unique(errors), unique(warnings)
    report = {
        "errors": errors,
        "warnings": warnings,
        "counts": {
            "instances": len(instance_rows),
            "pins": len(pin_rows),
            "wires": len(route_rows),
            "junctions": len(junctions),
            "nets": len(nets),
            "devices": len(devices),
            "errors": len(errors),
            "warnings": len(warnings),
        },
        "source": {
            "library": result.get("library"),
            "cell": result.get("cell"),
            "base_revision": revision(result) if base_revision is None else base_revision,
        },
        "limitations": limitations,
    }
    return {"ok": not errors, "manifest": manifest, "process_map": process_map, "report": report}


def export_bridge_manifest(
    snapshot: dict[str, Any],
    changes: list[dict[str, Any]],
    symbols: Iterable[dict[str, Any]],
    *,
    output_library: str,
    output_cell: str,
    grid: float = 0.0625,
) -> dict[str, Any]:
    """Apply a proposal and export the resolved result as Bridge input data."""

    packages = list(symbols)
    resolved = result_snapshot(snapshot, changes, packages)
    return _snapshot_to_manifest(
        resolved["snapshot"],
        resolved["parameters"],
        packages,
        output_library=output_library,
        output_cell=output_cell,
        grid=grid,
        initial_errors=resolved["errors"],
        initial_warnings=resolved["warnings"],
        base_revision=revision(snapshot),
    )


def stable_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False) + "\n"
