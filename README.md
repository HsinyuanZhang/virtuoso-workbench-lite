# virtuoso-workbench-lite

A localhost browser interface for communication between a remote human and an
agent on a headless EDA server. The human inspects topology and creates a design
request. The agent claims it, sends a plan, waits for approval, and uses
[virtuoso-bridge-lite](https://github.com/Arcadia-1/virtuoso-bridge-lite) for
separately authorized OA edits, parameter tuning, and simulation.

The backend tracks design requests, approval, and results. It does **not** apply
edits or launch simulation. Use the browser to build requests, review agent plans,
and accept results. Agents use the local CLI for claims, plans, and results.

## Library-bound symbol packages

`vwb symbols export --library <alias> --cell <cell> --view symbol --output <path>` reads only explicit symbol cells through Bridge. Repeat `--cell` for more cells. The export is read-only and atomic; the output path is required, and `--force` is required to replace a file. `vwb symbols inspect --file <path>` validates a package without Bridge. The versioned JSON Schema is packaged at `schemas/library-symbols-v1.json`; runtime validation is also strict. Run the synthetic demo with `python -m virtuoso_workbench serve --symbol-package fixtures/demo-symbols.json`. Packages are separate from request state and can be reused with different `--state-dir` values.

Packages bind by library name, SHA-256 identity derived from the resolved path returned by `ddGetObj`, cell, and actual master view. The raw path is not stored or served. This identity binds an installation; it does not prove that library contents have not changed. The content digest excludes the timestamp and digest field. Configured packages load once at startup and always take priority; restart the server to load a newer configured export.

After the first schematic render, the browser requests up to 32 distinct missing
symbol masters once through same-origin `POST /api/symbols/cache`, with JSON
`{"masters":[{"library":"devices","cell":"nmos","view":"symbol"}]}`.
The server uses the existing read-only Bridge exporter and stores one
`library-symbols-v1` package per library in `<state-dir>/symbol-cache/<library>.json`.
A file lock and atomic replacement protect merged updates. A small `.json.meta`
sidecar binds view modification times to the package digest. Each request checks
the live library identity and symbol master-file mtime (view directory as fallback);
identity changes discard the old contents, and changed or unavailable mtimes cause
a new export. This runs on the next schematic load, not as a background OA watcher.
No OA data is changed. Cache files are private local runtime data, not source fixtures.

The response contains `packages` and per-library `errors`, with an 8 MiB response
limit and the existing 8 MiB/256-symbol per-package limits. Old unrequested cells
are evicted if needed to stay below 256 entries. Only symbol views are exported.
Configured entries remain authoritative even when incomplete; cached entries fill
only missing masters. Export failures leave the original rectangle and reason.
Demo mode returns no cache entries and does not create the cache directory.

Geometry uses x-right/y-up coordinates in OA user units. The optional package scale must be exactly `1`; the renderer does not scale OA coordinates. Exported line points, rectangles, polygons, ellipses, arcs, and static labels use the mapped OA attributes; other unverified shapes remain explicit incomplete geometry. Arcs store the full ellipse box and OA start and stop angles in radians, counterclockwise in the symbol frame. Nested instances also cause fallback. The renderer leaves `instance` and `pin` layer shapes out of the drawn artwork and its bounds. Dynamic labels are not evaluated: `cdsName()` and the NLP token `[@instanceName]` become instance-name templates. Other NLP and expression labels are omitted with a visible warning. Static text such as `W=(typ)` is preserved. Re-export an older package if it displays literal NLP tokens. Label font, height, orientation, and justification are displayed in a simplified form, not faithfully reproduced. The instance name is overlaid when no name template exists.

All pin figures and their anchor points are packaged. A live symbol resolves only when every package anchor matches a source anchor within `1e-6` OA user units. Older snapshots without source-anchor metadata may resolve only when each terminal has one verifiable anchor; extra figures use the rectangle fallback. Non-unit instance magnification also uses fallback. A non-nil OA `master~>superMaster` link marks the instance as an unsupported parameterized variant and forces fallback. Parameter values are not snapshot fields; variants that do not expose this link are not guaranteed to be detected. The checked-in geometry is synthetic. A representative library with three MOS master cells and 12 schematic instances was verified read-only with live Bridge 0.7.0 and the TypeScript resolver, including package binding, source-pin matching, and horizontal-flip previews. Full browser visual verification, nested instances, parameterized variants, full PDK coverage, and PDK source version remain unverified.

The demo leaves `MN2` at `R0` even though its snapshot terminal coordinates are mirrored. It intentionally uses the rectangle fallback; the package does not rewrite demo orientation or connectivity.

## Cell edit proposals (backend API)

Cell edits are local proposals, not OA changes. The backend stores one file at
`<state-dir>/edits/<library>/<cell>.json` with schema
`virtuoso-workbench/cell-edit-v1`, library, cell, view, snapshot `base_revision`,
edit `revision`, `updated_at`, `updated_by`, and ordered `changes`. Atomic writes
and a per-cell `flock` protect updates. Files are limited to 2 MiB and retain up
to 20 previous versions. The browser loads these proposals when a cell opens and
auto-saves changes after about 800 ms. The default demo cell name contains a
space; cell edit paths permit safe spaces but never path separators or traversal.

- `GET /api/edits/<library>/<cell>` returns `{edit, revision}`. A missing or
  discarded edit has `edit: null`; revision is initially zero and never resets.
- Same-origin `PUT /api/edits/<library>/<cell>` takes
  `{expected_revision, base_revision, view, changes, author}`. Both the edit
  revision and current schematic revision must match; otherwise it returns 409.
  The body limit remains 65536 bytes. Changes are validated against the snapshot.
- Same-origin `DELETE /api/edits/<library>/<cell>?revision=N` discards the edit.
  It writes a tombstone with an incremented revision and a history entry, so an
  old writer cannot recreate the edit with a stale revision.
- Agents can read through `vwb edit list` and
  `vwb edit show --library L --cell C` (JSON output). There is no edit-write CLI.

`vwb edit export --library L --cell C --output-library OL --output-cell OC
--output DIR` translates the stored proposal and current snapshot into Bridge
1.0 `manifest.json`, `process-map.json`, and `report.json`. The export is
offline and never contacts Virtuoso or writes OA. It uses configured symbol
packages plus the local symbol cache, preserves OA user-unit coordinates through
the process-map grid conversion, and exits nonzero when the report contains
errors while still writing the review files. A stale proposal exits with the
existing revision-conflict code. Existing output files require `--force`.

Design-request schema v1 also accepts `move-instance` (`instance`, `from_xy`,
`to_xy`), `set-orientation` (`instance`, `from_orientation`, `to_orientation`),
and `remove-wire` (`net`, exact snapshot `points`, 2–4096 points). `add-instance`
can include `xy` and `orientation`; `add-pin` can include `xy` and `orientation`;
`connect` can include a route of 2–16 points.
Coordinates must be finite and within ±1000000. Existing requests and
`flip-horizontal` keep their meaning. Operations run in order: a new instance
can be connected later in the list, but removed instance names cannot be reused
in that list. Moving or rotating an instance transforms its terminals, not its
wires. Moved instances keep their old wires in place, as in Virtuoso.

Library inventory endpoints cache successful responses in memory. Add
`?refresh=1` to `/api/libraries` or `/api/libraries/<library>` to query again.
Each cell includes `has_symbol` as well as its view list for a future picker.

## Browser workflow

### Library overview and cell notes

Use **Libraries** to browse the live `ddGetLibList()` from `cds.lib`, or the
bundled synthetic library set when no Bridge endpoint is configured. Project
libraries and collapsed **Reference (PDK / Cadence)** libraries are separate.
This is a read-only OA inventory; no OA view is opened for editing or saved.

```bash
vwb serve --bridge-docker eda-container \
  --reference-root /container/pdk --reference-root /container/cadence \
  --notes-dir /local/workbench-notes
```

`--reference-root` is repeatable and uses absolute container paths. An exact
path or a child directory matches; a sibling with a similar prefix does not.
Paths containing `/tools.lnx86/dfII/` or `/tools/dfII/` are always reference
libraries. Explicit roots add to this built-in rule. This is a display
classification, not an access-control or provenance check. Custom libraries can
also live below an EDA install mount. No library is editable through this UI.

Select a library and filter its cells by name, view, note text or note author.
Cells sort by newest view modification time; unknown times sort last. The table
shows at most 1000 matching rows; use the filter for larger libraries. Select a
cell for view details and notes, or **Open schematic** when that view exists.
Demo schematic cells reuse the bundled toy circuit with the selected cell name.
Times are shown in the browser's local timezone, with a timezone label. They
come from master-file modification times, or view-directory times when no
master exists. The API retains ISO 8601 UTC values. They are not a history of
all edits. **File owner** is the UNIX
owner reported inside Virtuoso, not the last editor. It can be `root` or an
unmapped numeric UID. The last note author is shown separately.

Notes are separate JSON files under `--notes-dir` (default `<state-dir>/notes`).
They never change OA or `cds.lib`. Human saves use the host account name and role
`human`; CLI saves use `--agent` / `VWB_AGENT` and role `agent`:

```bash
vwb note list --library examples
vwb note show --library examples --cell amplifier
vwb note set --library examples --cell amplifier --agent worker-one \
  --message "Bias checked; review the next corner." --base-revision 0
vwb note set --library examples --cell amplifier --agent worker-one --file note.txt
```

Use the same `--state-dir` or `--notes-dir` as the server. Missing notes have
revision 0. Each save increments the revision and keeps up to 50 previous
versions. Text permits 500 Unicode code points, including empty text to clear a
note. The browser counts code points, including emoji, and disables Save above
the limit without truncating input. CLI and HTTP also reject oversized text
rather than truncate it. Existing longer
notes and history remain readable; shorten a longer note before saving it.
Supply `--base-revision` from the note you reviewed to prevent overwriting later
changes. If omitted, the CLI reads the current revision immediately before its
locked save. Conflicts return CLI exit 4 or HTTP 409; the browser keeps your text
and offers an explicit reload. Notes require local POSIX `flock` and atomic
rename, like requests. Directories are 0700; files and locks are 0600. File names
use hashes of validated library/cell names, not raw path components.

Read APIs: `GET /api/libraries`, `GET /api/libraries/<library>` and
`GET /api/notes?library=<library>`. The note list contains current fields only,
without history. Its JSON pages are bounded to 8 MiB; pass `next_cursor` as
`cursor` on the next request until it is null. The library panel follows these
pages and loads history only for the selected cell, through
`GET /api/notes/<library>/<cell>`. CLI `note show` also includes history;
CLI `note list` returns current fields and reports an error above its size limit.
Save with `POST /api/notes` and
`{library,cell,text,base_revision}`. The notes schema is
`virtuoso-workbench/cell-note-v1`. All existing loopback Host/origin checks apply.
Inventory limits: 2000 libraries, 10000 cells per library, 128 views per cell,
and 8 MiB response size (the SKILL parser also bounds values). Oversized
inventories fail rather than silently omit cells. Simulation results are not
part of the overview.

The schematic board has **Original** (read-only live snapshot) and **Edit**
(the proposed result). Boards at least 1200 px wide show both panes; smaller
boards have an Original / Edit toggle. Pan and zoom are shared. Dashed orange
chrome overlays mark changed instances without changing the Virtuoso artwork.
Focus the Edit canvas to use **M** (click an instance, move on the 0.0625 grid,
click to drop), **R** (counterclockwise rotation), **W** (click two terminals),
**I** (Add Instance), **Delete / Backspace**, **U** (undo), **Shift+U** (redo),
or **Esc** (select / cancel placement). Wires can be selected by clicking them.
Toolbar buttons provide the same actions, including **Flip left-right** and a
confirmed **Reset edit**. Existing wires stay in place when a device moves.

The Add Instance dialog has filtered Library / Cell / View columns, project
libraries before reference libraries, and a unique editable instance name.
Cells without symbols are hidden by default; uncheck the toggle to see them
dimmed. Lists are cached for the session; **Refresh** also bypasses the server
cache. Select a symbol and click **OK** to place a ghost in Edit; **R** rotates
the ghost and **Esc** cancels it. Live symbols use configured packages or the
read-only symbol cache. Demo inventory uses a synthetic two-pin amplifier symbol.

All edits, including **Add connect** and **Add parameters** in the inspector,
use one changes list and auto-save to the cell edit API. **Saved rev N** confirms
the write; conflicts keep local changes and offer **Reload**. A changed snapshot
base shows a banner, keeps the proposal visible for review, and blocks Submit
until **Discard edit**. A stale operation whose target no longer exists cannot
be drawn, but remains in the changes list. Add a title, simulation setup,
acceptance targets, and an optional note; **Save draft** or **Submit** first
flushes auto-save, then creates a request with the saved changes and edit base
revision (the design-request v1 field is named `revision`). Submission does not
clear the cell proposal. No operation here changes OA.

Select a request in the Requests panel. The panel polls every five seconds without
overlapping polls. Review changes, plans, results, metrics, and history. Use the
available action buttons and add a review comment. Executing requests cannot be
cancelled by the human. Request highlights appear only on the matching schematic.

App chrome uses the Cursor palette: warm off-white page, white panels, regular
dark text and orange actions/errors. Both canvases keep black backgrounds,
green devices, blue wires, red pins, and white text/selection. Lifecycle badges
use soft pastel fills and explicit status text.

## Advisory connectivity checks

Use **Flip left-right** above Edit to mirror one instance in the
proposal. Use Undo to remove the change. The canvas mirrors its terminals without
moving wires. Checks report broken wire ends before Submit. After approval, the
agent flips that same instance in OA, keeps its bbox center fixed, repairs wires,
and runs `vwb check`. See [orientation conventions](docs/orientation.md).

Use the **Checks** panel to inspect the derived Edit snapshot, including added
symbol pin geometry and drawn routes. Derived geometry is bounded and checked
through the read-only preview API; it is not used to approve or execute requests.
Click a finding to highlight it. Edits update checks after a short
debounce. Errors are red. Warnings are white. Findings never block Submit.

```bash
vwb check --source demo
vwb check --source demo --file request.json
```

Snapshot responses include `checks`. `POST /api/check` checks ordered logical
changes without writing state or editing OA. The demo retains one floating body
terminal, `MN3.B`. See [checks and tolerance](docs/connectivity-checks.md) for the
rules, geometry limits, API, and preview behavior. This is not a full ERC or LVS.

## Architecture

- Python 3.9+ standard-library HTTP server, packaged as `virtuoso_workbench`.
- Strict TypeScript and Canvas frontend built with Vite. Wheels contain the
  static build; deployed servers do not need Node.
- Synthetic demo included. Live snapshots use the optional `virtuoso-bridge`
  package and a working daemon attached to Virtuoso.
- Browser → localhost API → read-only OA snapshot. Human → design request →
  agent plan → human approval → external agent work → result → human acceptance.
- The schema is `virtuoso-workbench/design-request-v1`. Its JSON Schema ships
  inside the package under `schemas/design-request-v1.json`.

## Quick start: demo from source

Use Python 3.9+ and Node 22.x (22.13.0 or later) to build the frontend once:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev]'
npm --prefix frontend ci
npm --prefix frontend run build
vwb
```

Open <http://127.0.0.1:8765>. The demo needs no EDA tools, PDK, or Bridge.
After installation, `python workbench.py` and `python -m virtuoso_workbench`
are equivalent launchers. `vwb --help` lists all flags.

## Wheel deployment (no Node on the server)

After building the frontend:

```bash
python -m build
python scripts/check_wheel.py dist/virtuoso_workbench_lite-0.1.0-py3-none-any.whl
```

Copy the wheel to the target machine, install it with
`python -m pip install path/to/wheel.whl`, and run `vwb`.
Build the frontend before building a wheel. Generated static files are not committed.

## Bridge mode and SSH access

The optional `bridge` extra supports the Bridge 1.0 series. That distribution is
not currently available on PyPI. First install a trusted upstream Bridge checkout
into the same environment, then enable the extra:

```bash
python -m pip install ../virtuoso-bridge-lite
python -m pip install -e '.[bridge]'
# For wheel deployment instead: python -m pip install 'path/to/wheel.whl[bridge]'
```

Bridge 1.0 clients require a matching authenticated daemon and loaded SKILL bridge.
For local or container endpoints, set `VB_BRIDGE_TOKEN` to the client-side path of
the shared token file and `RB_TOKEN_PATH` to the daemon-side path of that same file.
Keep the file owner-only (`0600`); do not disable authentication to use an older daemon.

Start its daemon separately; this application does not start or manage it.

```bash
vwb --bridge-docker eda-container
# Or use a directly reachable daemon:
vwb --bridge-host 127.0.0.1 --bridge-port 65432
```

The Docker option inspects an existing container and requires one IPv4 address.
HTTP defaults to port 8765; use `--port` to change it.

On the human's machine, keep this SSH tunnel open:

```bash
ssh -NT -o ExitOnForwardFailure=yes -L 8765:127.0.0.1:8765 user@eda-server
```

Open <http://127.0.0.1:8765>, enter a library/cell, and click **Open cell**.

## Design requests

Topology and device parameters are structured changes. Simulation setup and
acceptance targets are natural-language text. Requests contain 1–200 ordered
changes. Each change uses an `op` field. Supported operations are `connect`,
`disconnect`, `add-instance`, `remove-instance`, `set-parameters`, and `add-pin`.
`add-pin` can also carry `xy` and one of the eight schematic orientations.

First read the snapshot and its revision:

```bash
vwb snapshot --source demo
```

Save a create payload as `request.json`. Replace `REVISION` with the returned
snapshot revision:

```json
{
  "target": {"source":"demo","library":"examples","cell":"Differential pair","view":"schematic"},
  "revision": "REVISION",
  "title": "Review the input pair width",
  "changes": [{"op":"set-parameters","instance":"MN1","parameters":{"w":"4u"}}],
  "simulation": "Run a DC operating point check in a scratch copy.",
  "acceptance": "Keep both input devices in saturation.",
  "note": "Do not change the original cell.",
  "submit": true
}
```

```bash
vwb request create --file request.json
vwb request list
vwb request show req-0123456789ab
vwb request approve req-0123456789ab --comment "Use a scratch copy."
vwb request accept req-0123456789ab
```

Use approve only after the agent sends a plan. Use accept only after it sends a
result. Use revise to ask for a new plan. Cancel is not allowed during execution.
An agent can report failure instead. See the complete workflow in
[docs/agent-protocol.md](docs/agent-protocol.md), or run `vwb agent guide`.
The [skill file](skills/virtuoso-workbench/SKILL.md) supports Devin, Claude Code,
pi, and other local harnesses. No interactive prompts are required.

The state root is `.workbench` in the launch directory. Override it with
`--state-dir` or `VWB_STATE_DIR`. Requests live in `requests/<id>.json` below it.
This changes the old meaning of `--state-dir`, which selected the handoff folder.
Storage requires POSIX `fcntl.flock` and atomic rename. Use a local filesystem.
Files use mode 0600; state and request directories use mode 0700.

Import old handoffs as draft requests, or review them without importing:

```bash
vwb request import-handoff old-wire.json
vwb --bridge-docker eda-container --review old-wire.json
```

OA reads remain read-only. Any actual route requires separate authorization,
backup, Bridge operations, and verification outside this application.

### Human HTTP API

Snapshot GET endpoints are unchanged. `GET /api/health` returns service health,
the package version, whether the server was started in demo or Bridge mode, and
optional build metadata from `scripts/write_build_info.py`; it never contacts
Bridge. New routes are:

- `GET /api/requests`: token-free summaries.
- `GET /api/requests/<id>`: token-free request with `lease_expired`.
- `POST /api/requests`: the create payload above; maximum 65536 bytes.
- `POST /api/requests/<id>/<action>`: submit, cancel, approve, revise, reject,
  or accept; optional JSON `comment`, maximum 2000 characters and 8192 bytes.
  For approve or accept, send `reviewed_event`: the zero-based index in the
  displayed request history of the latest `plan` or `result` event, respectively.
  If it no longer matches, the server returns 409 without recording a decision.

Send `Content-Type: application/json` and the same-origin `Origin` header for
JSON POST requests. A stale revision returns 409. State conflicts also return
409. The old `POST /api/handoffs` now returns 404. Agent changes use the local
CLI, not HTTP. CLI commands return one JSON object and documented exit codes.
The server writes one JSON startup object with its loopback URL.

## Security model

The listener binds only to `127.0.0.1`. Use localhost plus an authenticated SSH
tunnel. There is no application login or multi-user isolation. Do not expose
the listener or forward the Bridge daemon's port to the browser.

Host/origin checks, request limits, revision checks, and atomic request writes
are safety measures, not an authenticated deployment boundary. Only trusted
users should have local access. Requests, logs, and snapshots can contain private
design data. Never commit them, credentials, license configuration, foundry
material, or production examples. CI needs no Cadence installation.

## Scope and development

The viewer preserves OA wire coordinates. Rectangles and terminal leaders are
display aids. It uses each terminal's first pin figure and checks one schematic
level. Warnings do not replace ERC, LVS, or simulation. The browser still shows
the Step 1 viewer until Part B. Direct OA writeback and simulation execution
remain outside this tool.

See [CONTRIBUTING.md](CONTRIBUTING.md) for checks and [CHANGELOG.md](CHANGELOG.md)
for changes. License: [MIT](LICENSE).
