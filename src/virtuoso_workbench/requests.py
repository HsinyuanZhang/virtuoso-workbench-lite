"""Validated design requests and POSIX, process-safe lifecycle storage."""

from __future__ import annotations

import copy
import fcntl
import hmac
import json
import math
import os
import pwd
import re
import secrets
import tempfile
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator, Optional

from .orientation import ORIENTATIONS, compose, flip_instance, flipped_orientation
from .server import NAME, review_wire, revision

SCHEMA = "virtuoso-workbench/design-request-v1"
IDENTIFIER = re.compile(r"req-[0-9a-f]{12}")
TERMINAL_NAME = re.compile(r"[A-Za-z0-9_.$+!@-]+(?:<[0-9]+(?::[0-9]+)?>)?")
HUMAN: dict[str, dict[str, str]] = {
    "submit": {"draft": "submitted"},
    "cancel": dict.fromkeys(("draft", "submitted", "claimed", "planned", "approved"), "cancelled"),
    "approve": {"planned": "approved"},
    "revise": {"planned": "claimed", "result-pending": "claimed"},
    "reject": {"planned": "rejected"},
    "accept": {"result-pending": "completed"},
}
AGENT: dict[str, dict[str, Optional[str]]] = {
    "release": {"claimed": "submitted"},
    "plan": {"claimed": "planned"},
    "start": {"approved": "executing"},
    "result": {"executing": "result-pending"},
    "fail": dict.fromkeys(("claimed", "approved", "executing"), "failed"),
    "heartbeat": dict.fromkeys(("claimed", "planned", "approved", "executing")),
}


class RequestError(ValueError):
    def __init__(self, message: str, code: str = "invalid-input", exit_code: int = 5) -> None:
        super().__init__(message)
        self.code = code
        self.exit_code = exit_code


def conflict(message: str) -> RequestError:
    return RequestError(message, "conflict", 4)


def os_user() -> str:
    return pwd.getpwuid(os.geteuid()).pw_name


def text(value: Any, field: str, maximum: int, minimum: int = 0) -> str:
    if not isinstance(value, str) or not minimum <= len(value) <= maximum or "\x00" in value:
        raise RequestError(f"{field} must be text of {minimum} to {maximum} characters.")
    return value


def name(value: Any) -> str:
    value = text(value, "Name", 128, 1)
    if not NAME.fullmatch(value):
        raise RequestError("Invalid schematic name.")
    return value


def terminal_name(value: Any) -> str:
    value = text(value, "Terminal name", 128, 1)
    if not TERMINAL_NAME.fullmatch(value):
        raise RequestError("Invalid terminal name.")
    return value


def obj(value: Any, required: tuple[str, ...], optional: tuple[str, ...] = ()) -> dict[str, Any]:
    if not isinstance(value, dict) or set(required) - value.keys() or value.keys() - set(required + optional):
        raise RequestError("Missing or unsupported object fields.")
    return value


def items(value: Any, maximum: int, minimum: int = 0) -> list[Any]:
    if not isinstance(value, list) or not minimum <= len(value) <= maximum:
        raise RequestError(f"Expected a list of {minimum} to {maximum} items.")
    return value


def parameters(value: Any) -> dict[str, str]:
    if not isinstance(value, dict) or len(value) > 64:
        raise RequestError("Parameters must be an object with at most 64 entries.")
    return {name(key): text(item, "Parameter value", 64, 1) for key, item in value.items()}


def point(value: Any) -> list[float]:
    coordinates = items(value, 2, 2)
    if any(
        isinstance(v, bool) or not isinstance(v, (int, float)) or abs(v) > 1e6 or not math.isfinite(v)
        for v in coordinates
    ):
        raise RequestError("Coordinates must be finite numbers within +/-1000000.")
    return coordinates


def route(value: Any, maximum: int = 16) -> list[list[float]]:
    return [point(entry) for entry in items(value, maximum, 2)]


def transform_instance(selected: dict[str, Any], transform: Callable[[list[float]], list[float]]) -> None:
    raw = transform

    def rounded(point: list[float]) -> list[float]:
        return [round(value, 6) for value in raw(point)]

    transform = rounded
    bbox = selected.get("bbox", [])
    if len(bbox) == 2:
        corners = [transform([x, y]) for x in (bbox[0][0], bbox[1][0]) for y in (bbox[0][1], bbox[1][1])]
        selected["bbox"] = [[min(p[a] for p in corners) for a in (0, 1)], [max(p[a] for p in corners) for a in (0, 1)]]
    if selected.get("xy") is not None:
        selected["xy"] = transform(selected["xy"])
    for terminal in selected["terminals"]:
        if terminal.get("xy") is not None:
            terminal["xy"] = transform(terminal["xy"])
        if terminal.get("source_pin_anchors") is not None:
            terminal["source_pin_anchors"] = [transform(anchor) for anchor in terminal["source_pin_anchors"]]


def timestamp(now: float) -> str:
    return datetime.fromtimestamp(now, timezone.utc).isoformat().replace("+00:00", "Z")


def expired(request: dict[str, Any], now: float) -> bool:
    claim = request["claim"]
    return bool(claim and datetime.fromisoformat(claim["lease_expires_at"].replace("Z", "+00:00")).timestamp() <= now)


def public(request: dict[str, Any], now: float, reveal_token: bool = False) -> dict[str, Any]:
    result = copy.deepcopy(request)
    result["lease_expired"] = expired(result, now)
    if result["claim"] and not reveal_token:
        result["claim"].pop("token", None)
    return result


def validate_changes(
    changes: Any,
    snapshot: dict[str, Any],
    master_reader: Optional[Callable[[dict[str, Any]], list[str]]] = None,
) -> list[dict[str, Any]]:
    return apply_changes(changes, snapshot, master_reader)[0]


def apply_changes(
    changes: Any,
    snapshot: dict[str, Any],
    master_reader: Optional[Callable[[dict[str, Any]], list[str]]] = None,
    *,
    preview: bool = False,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    working = copy.deepcopy(snapshot)
    validated = []
    unknown: set[str] = set()
    removed: set[str] = set()
    original_wires = list(zip(snapshot["wires"], working["wires"]))
    for raw in items(changes, 200, 0 if preview else 1):
        if not isinstance(raw, dict):
            raise RequestError("Each change must be an object.")
        change = copy.deepcopy(raw)
        operation = change.get("op")
        if operation == "connect":
            for field in ("outcome", "affected_nets", "affected_top_level_pins"):
                change.pop(field, None)
        instances = {instance["name"]: instance for instance in working["instances"]}

        def instance(key: str) -> dict[str, Any]:
            selected = instances.get(name(change[key]))
            if selected is None:
                raise RequestError("The instance does not exist at this point in the request.")
            return selected

        def terminal(selected: dict[str, Any], value: Any) -> dict[str, Any]:
            key = terminal_name(value)
            for candidate in selected["terminals"]:
                if candidate["name"] == key:
                    return candidate
            if preview and selected["name"] in unknown:
                candidate = {"name": key, "net": None, "xy": None}
                selected["terminals"].append(candidate)
                return candidate
            raise RequestError("The terminal does not exist on the instance.")

        if operation == "connect":
            obj(change, ("op", "endpoints"), ("net", "points"))
            if "points" in change:
                change["points"] = route(change["points"])
            endpoints = items(change["endpoints"], 2, 2)
            for endpoint in endpoints:
                obj(endpoint, ("instance", "terminal"))
                name(endpoint["instance"])
                terminal_name(endpoint["terminal"])
                if preview:
                    selected = instances.get(endpoint["instance"])
                    if selected is None:
                        raise RequestError("The instance does not exist at this point in the request.")
                    terminal(selected, endpoint["terminal"])
            if "net" in change:
                name(change["net"])
            reviewed = review_wire(working, endpoints)
            used = {pin["net"] for selected in working["instances"] for pin in selected["terminals"]}
            used.update(pin["net"] for pin in working["pins"])
            used.update(wire["net"] for wire in working["wires"])
            requested_net = change.get("net")
            if requested_net in used and requested_net and requested_net not in reviewed["affected_nets"]:
                reviewed["affected_nets"] = sorted([*reviewed["affected_nets"], requested_net])
                reviewed["outcome"] = (
                    "merge-existing-nets" if len(reviewed["affected_nets"]) > 1 else "attach-to-existing-net"
                )
                reviewed["affected_top_level_pins"] = [
                    pin["name"] for pin in working["pins"] if pin["net"] in reviewed["affected_nets"]
                ]
            change.update({key: reviewed[key] for key in ("outcome", "affected_nets", "affected_top_level_pins")})
            net = change.get("net") or next(iter(reviewed["affected_nets"]), None)
            if net is None:
                suffix = 1
                while f"vwb_net_{suffix}" in used:
                    suffix += 1
                net = f"vwb_net_{suffix}"
                change["net"] = net
            affected = set(reviewed["affected_nets"])
            if net:
                for selected in working["instances"]:
                    for pin in selected["terminals"]:
                        if pin["net"] in affected:
                            pin["net"] = net
                for pin in working["pins"]:
                    if pin["net"] in affected:
                        pin["net"] = net
                for wire in working["wires"]:
                    if wire["net"] in affected:
                        wire["net"] = net
            for endpoint in endpoints:
                terminal(instances[endpoint["instance"]], endpoint["terminal"])["net"] = net
            if "points" in change:
                working["wires"].append({"net": net, "points": copy.deepcopy(change["points"])})
        elif operation == "disconnect":
            obj(change, ("op", "instance", "terminal"))
            terminal(instance("instance"), change["terminal"])["net"] = None
        elif operation == "add-instance":
            obj(change, ("op", "name", "library", "cell", "parameters"), ("view", "xy", "orientation"))
            for field in ("name", "library", "cell"):
                name(change[field])
            change["view"] = name(change.get("view", "symbol"))
            change["parameters"] = parameters(change["parameters"])
            if "xy" in change:
                change["xy"] = point(change["xy"])
            if "orientation" in change and (
                not isinstance(change["orientation"], str) or change["orientation"] not in ORIENTATIONS
            ):
                raise RequestError("Unsupported instance orientation.")
            if change["name"] in instances or change["name"] in removed:
                raise RequestError("The added instance name already exists.")
            matching = next(
                (
                    entry
                    for entry in snapshot["instances"]
                    if entry["library"] == change["library"]
                    and entry["master"] == change["cell"]
                    and change["view"] == "symbol"
                ),
                None,
            )
            terminals = [entry["name"] for entry in matching["terminals"]] if matching and not preview else []
            if preview:
                unknown.add(change["name"])
            if not matching and master_reader and not preview:
                terminals = master_reader(change)
            working["instances"].append(
                {
                    "name": change["name"],
                    "library": change["library"],
                    "master": change["cell"],
                    "master_view": change["view"],
                    "orientation": change.get("orientation", "R0"),
                    "bbox": [],
                    "xy": copy.deepcopy(change.get("xy")),
                    "terminals": [{"name": name(entry), "net": None, "xy": None} for entry in terminals],
                }
            )
        elif operation == "move-instance":
            obj(change, ("op", "instance", "from_xy", "to_xy"))
            selected = instance("instance")
            start_xy, end_xy = point(change["from_xy"]), point(change["to_xy"])
            current_xy = selected.get("xy")
            if current_xy is None or any(abs(start_xy[a] - current_xy[a]) > 1e-6 for a in (0, 1)):
                raise RequestError("The move must match the current instance position.")
            delta = [end_xy[a] - current_xy[a] for a in (0, 1)]
            transform_instance(selected, lambda p: [p[a] + delta[a] for a in (0, 1)])
        elif operation == "set-orientation":
            obj(change, ("op", "instance", "from_orientation", "to_orientation"))
            selected = instance("instance")
            start = text(change["from_orientation"], "From orientation", 8, 1)
            end = text(change["to_orientation"], "To orientation", 8, 1)
            if start not in ORIENTATIONS or end not in ORIENTATIONS or selected.get("orientation") != start:
                raise RequestError("The orientation change must match a supported current orientation.")
            old = ORIENTATIONS[start]
            matrix = compose(ORIENTATIONS[end], ((old[0][0], old[1][0]), (old[0][1], old[1][1])))
            pivot = selected.get("xy")
            if pivot is not None:
                transform_instance(
                    selected,
                    lambda p: [pivot[a] + sum(matrix[a][b] * (p[b] - pivot[b]) for b in (0, 1)) for a in (0, 1)],
                )
            selected["orientation"] = end
        elif operation == "remove-wire":
            obj(change, ("op", "net", "points"))
            name(change["net"])
            route(change["points"], 4096)
            found = next(
                (
                    wire
                    for original, wire in original_wires
                    if original["net"] == change["net"]
                    and original["points"] == change["points"]
                    and any(wire is current for current in working["wires"])
                ),
                None,
            )
            if found is None:
                raise RequestError("The wire figure does not match an existing snapshot wire.")
            working["wires"] = [wire for wire in working["wires"] if wire is not found]
        elif operation == "flip-horizontal":
            obj(change, ("op", "instance", "from_orientation", "to_orientation"))
            selected = instance("instance")
            start = text(change["from_orientation"], "From orientation", 8, 1)
            end = text(change["to_orientation"], "To orientation", 8, 1)
            try:
                expected = flipped_orientation(start)
            except ValueError as error:
                raise RequestError(str(error)) from None
            if start != selected.get("orientation") or end != expected:
                raise RequestError("The flip must match the current orientation and its world horizontal mirror.")
            flip_instance(selected)
        elif operation == "remove-instance":
            obj(change, ("op", "name"))
            working["instances"].remove(instance("name"))
            removed.add(change["name"])
            unknown.discard(change["name"])
        elif operation == "set-parameters":
            obj(change, ("op", "instance", "parameters"))
            instance("instance")
            change["parameters"] = parameters(change["parameters"])
        elif operation == "add-pin":
            obj(change, ("op", "name", "direction", "net"), ("xy", "orientation"))
            name(change["name"])
            name(change["net"])
            if change["direction"] not in ("input", "output", "inputOutput"):
                raise RequestError("Invalid pin direction.")
            if "xy" in change:
                change["xy"] = point(change["xy"])
            if "orientation" in change and (
                not isinstance(change["orientation"], str) or change["orientation"] not in ORIENTATIONS
            ):
                raise RequestError("Unsupported pin orientation.")
            if any(pin["name"] == change["name"] for pin in working["pins"]):
                raise RequestError("The added pin name already exists.")
            working["pins"].append(
                {
                    key: copy.deepcopy(change[key])
                    for key in ("name", "direction", "net", "xy", "orientation")
                    if key in change
                }
            )
        else:
            raise RequestError("Unknown change operation.")
        validated.append(change)
    return validated, working


def validate_plan(payload: Any, actor: str, now: float) -> dict[str, Any]:
    obj(payload, ("summary", "steps"), ("risks",))
    result = {
        "agent": actor,
        "submitted_at": timestamp(now),
        "summary": text(payload["summary"], "Summary", 4000, 1),
        "steps": [text(step, "Step", 4000, 1) for step in items(payload["steps"], 100)],
    }
    if "risks" in payload:
        result["risks"] = text(payload["risks"], "Risks", 4000)
    return result


def validate_result(payload: Any, actor: str, now: float) -> dict[str, Any]:
    obj(payload, ("outcome", "summary", "metrics"), ("artifacts", "final_revision"))
    if payload["outcome"] not in ("met", "not-met", "partial", "error"):
        raise RequestError("Invalid result outcome.")
    result = copy.deepcopy(payload)
    result.setdefault("artifacts", [])
    text(result["summary"], "Summary", 8000, 1)
    for metric in items(result["metrics"], 200):
        obj(metric, ("name", "value"), ("unit", "target", "met"))
        text(metric["name"], "Metric name", 128, 1)
        text(metric["value"], "Metric value", 4000, 1)
        for field in ("unit", "target"):
            if field in metric:
                text(metric[field], field, 4000)
        if "met" in metric and not isinstance(metric["met"], bool):
            raise RequestError("Metric met must be a boolean.")
    for artifact in items(result["artifacts"], 200):
        text(artifact, "Artifact path", 4096, 1)
    if "final_revision" in result:
        text(result["final_revision"], "Final revision", 128, 1)
    result.update(agent=actor, submitted_at=timestamp(now))
    return result


class RequestStore:
    def __init__(
        self,
        state_dir: Path,
        snapshot_reader: Callable[[dict[str, Any]], dict[str, Any]],
        master_reader: Optional[Callable[[dict[str, Any]], list[str]]] = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.state_dir = state_dir
        self.directory = state_dir / "requests"
        self.snapshot_reader = snapshot_reader
        self.master_reader = master_reader
        self.clock = clock

    def identifier(self, identifier: str) -> str:
        if not IDENTIFIER.fullmatch(identifier):
            raise RequestError("Invalid request ID.")
        return identifier

    @contextmanager
    def lock(self, identifier: str) -> Iterator[None]:
        self.state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.directory.mkdir(mode=0o700, exist_ok=True)
        self.state_dir.chmod(0o700)
        self.directory.chmod(0o700)
        descriptor = os.open(self.directory / (identifier + ".lock"), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            os.fchmod(descriptor, 0o600)
            fcntl.flock(descriptor, fcntl.LOCK_EX)
            yield
        finally:
            os.close(descriptor)

    def read(self, identifier: str) -> dict[str, Any]:
        path = self.directory / (self.identifier(identifier) + ".json")
        try:
            descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        except FileNotFoundError:
            raise RequestError("Request not found.", "not-found", 3) from None
        with os.fdopen(descriptor, encoding="utf-8") as handle:
            result: dict[str, Any] = json.load(handle)
        return result

    def write(self, request: dict[str, Any]) -> None:
        path = self.directory / (self.identifier(request["id"]) + ".json")
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.directory, delete=False) as handle:
            temporary = Path(handle.name)
            try:
                os.fchmod(handle.fileno(), 0o600)
                json.dump(request, handle, indent=2, allow_nan=False)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
                os.replace(temporary, path)
                descriptor = os.open(self.directory, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.fsync(descriptor)
                finally:
                    os.close(descriptor)
            finally:
                temporary.unlink(missing_ok=True)

    def record(
        self,
        request: dict[str, Any],
        actor: str,
        event: str,
        destination: str,
        message: str,
        now: float,
    ) -> None:
        request["history"].append(
            {
                "at": timestamp(now),
                "actor": actor,
                "event": event,
                "from": request["status"],
                "to": destination,
                "message": message,
            }
        )
        request.update(status=destination, updated_at=timestamp(now))

    def create(self, payload: Any) -> dict[str, Any]:
        obj(payload, ("target", "revision", "title", "changes"), ("simulation", "acceptance", "note", "submit"))
        target = obj(payload["target"], ("source", "library", "cell", "view"))
        if target["source"] not in ("demo", "virtuoso"):
            raise RequestError("Unknown schematic source.")
        for field in ("library", "cell", "view"):
            text(target[field], field, 128, 1)
            if target["source"] == "virtuoso":
                name(target[field])
        snapshot = self.snapshot_reader(target)
        if any(target[key] != snapshot[key] for key in ("source", "library", "cell", "view")):
            raise RequestError("The target does not match the snapshot.")
        if payload["revision"] != revision(snapshot):
            raise RequestError("The schematic changed. Read a new snapshot.", "stale-revision", 6)
        if not isinstance(payload.get("submit", False), bool):
            raise RequestError("Submit must be a boolean.")
        now = self.clock()
        actor = os_user()
        request: dict[str, Any] = {
            "schema": SCHEMA,
            "id": "",
            "title": text(payload["title"], "Title", 120, 1),
            "status": "draft",
            "created_at": timestamp(now),
            "updated_at": timestamp(now),
            "created_by": actor,
            "target": copy.deepcopy(target),
            "base_revision": revision(snapshot),
            "changes": validate_changes(payload["changes"], snapshot, self.master_reader),
            "simulation": text(payload.get("simulation", ""), "Simulation", 4000),
            "acceptance": text(payload.get("acceptance", ""), "Acceptance", 4000),
            "note": text(payload.get("note", ""), "Note", 2000),
            "claim": None,
            "plan": None,
            "decision": None,
            "result": None,
            "history": [],
        }
        self.record(request, actor, "create", "draft", "", now)
        if payload.get("submit"):
            self.record(request, actor, "submit", "submitted", "", now)
        with self.lock(".queue"):
            while True:
                request["id"] = "req-" + secrets.token_hex(6)
                if not (self.directory / (request["id"] + ".json")).exists():
                    break
            self.write(request)
        return public(request, now)

    def show(self, identifier: str) -> dict[str, Any]:
        return public(self.read(identifier), self.clock())

    def list(self) -> list[dict[str, Any]]:
        if not self.directory.exists():
            return []
        summaries = []
        for path in sorted(self.directory.glob("req-*.json")):
            request = self.show(path.stem)
            summaries.append(
                {
                    key: request[key]
                    for key in ("id", "title", "status", "target", "created_at", "updated_at", "claim", "lease_expired")
                }
            )
        return sorted(summaries, key=lambda entry: (entry["created_at"], entry["id"]))

    def human(
        self, identifier: str, action: str, comment: str = "", *, reviewed_event: int | None = None
    ) -> dict[str, Any]:
        text(comment, "Comment", 2000)
        self.identifier(identifier)
        with self.lock(identifier):
            request = self.read(identifier)
            destination = HUMAN.get(action, {}).get(request["status"])
            if not destination:
                raise conflict("This human action is not allowed in the current state.")
            if action == "submit" and request["base_revision"] != revision(self.snapshot_reader(request["target"])):
                raise RequestError(
                    "The schematic changed. Read a new snapshot and create a new draft.", "stale-revision", 6
                )
            if reviewed_event is not None and action in ("approve", "accept"):
                kind = "plan" if action == "approve" else "result"
                current = next(
                    (
                        index
                        for index in range(len(request["history"]) - 1, -1, -1)
                        if request["history"][index]["event"] == kind
                    ),
                    None,
                )
                if reviewed_event != current:
                    raise conflict(f"Review the current {kind} before you {action}.")
            now = self.clock()
            if action in ("approve", "revise", "reject"):
                request["decision"] = {
                    "action": action,
                    "by": os_user(),
                    "at": timestamp(now),
                    "comment": comment,
                }
            if action == "revise":
                request["plan"] = None
                request["result"] = None
            self.record(request, os_user(), action, destination, comment, now)
            self.write(request)
        return public(request, now)

    def claim(
        self,
        identifier: Optional[str],
        actor: str,
        harness: str,
        lease: int = 1800,
    ) -> dict[str, Any]:
        text(actor, "Agent", 128, 1)
        text(harness, "Harness", 128, 1)
        self.validate_lease(lease)
        if identifier:
            self.identifier(identifier)
            return self.claim_one(identifier, actor, harness, lease)
        with self.lock(".queue"):
            for summary in self.list():
                if summary["status"] == "submitted" or (summary["status"] == "claimed" and summary["lease_expired"]):
                    try:
                        return self.claim_one(summary["id"], actor, harness, lease)
                    except RequestError as error:
                        if error.exit_code != 4:
                            raise
        raise RequestError("No request is available.", "not-found", 3)

    def claim_one(self, identifier: str, actor: str, harness: str, lease: int) -> dict[str, Any]:
        with self.lock(identifier):
            request = self.read(identifier)
            now = self.clock()
            if request["status"] != "submitted" and not (request["status"] == "claimed" and expired(request, now)):
                raise conflict("The request is not available for claim.")
            request["claim"] = {
                "agent": actor,
                "harness": harness,
                "claimed_at": timestamp(now),
                "lease_expires_at": timestamp(now + lease),
                "token": secrets.token_hex(24),
            }
            self.record(request, actor, "claim", "claimed", "", now)
            self.write(request)
        return public(request, now, reveal_token=True)

    def validate_lease(self, lease: int) -> None:
        if not isinstance(lease, int) or isinstance(lease, bool) or not 1 <= lease <= 604800:
            raise RequestError("Lease must be 1 to 604800 seconds.")

    def agent(
        self,
        identifier: str,
        action: str,
        actor: str,
        token: str,
        payload: Any = None,
        lease: int = 1800,
    ) -> dict[str, Any]:
        self.identifier(identifier)
        with self.lock(identifier):
            request = self.read(identifier)
            now = self.clock()
            claim = request["claim"]
            if (
                not claim
                or claim["agent"] != actor
                or not isinstance(token, str)
                or not re.fullmatch(r"[0-9a-f]{48}", token)
                or not hmac.compare_digest(claim["token"], token)
            ):
                raise conflict("The claim token or agent does not match.")
            if action not in AGENT or request["status"] not in AGENT[action]:
                raise conflict("This agent action is not allowed in the current state.")
            if action != "heartbeat" and expired(request, now):
                raise conflict("The lease expired. Renew it before this action.")
            message = ""
            if action == "plan":
                request["plan"] = validate_plan(payload, actor, now)
            elif action == "result":
                request["result"] = validate_result(payload, actor, now)
            elif action == "fail":
                message = text(payload, "Failure message", 2000, 1)
            elif action == "heartbeat":
                self.validate_lease(lease)
                claim["lease_expires_at"] = timestamp(now + lease)
            elif action == "release":
                request["claim"] = None
                request["plan"] = None
            destination = AGENT[action][request["status"]] or request["status"]
            self.record(request, actor, action, destination, message, now)
            self.write(request)
        return public(request, now)
