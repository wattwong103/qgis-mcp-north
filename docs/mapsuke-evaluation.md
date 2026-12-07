# Mapsuke 1.6.2 evaluation

TASK-29, 2026-12-07. A read-only review of the Mapsuke QGIS plugin against this repo (qgis-mcp-workflows 1.27.0).
Mapsuke was not installed, imported, or run. The goal was to see what to borrow and what installing it would risk.

## Decisions and outcome (2026-12-07)

- **Install:** North chose not to install Mapsuke.
- **Ideas:** North kept all six ("we can do all tasks and fold into one PR"). TASK-30 to TASK-35 are implemented in
  the same PR as this note, and released as 1.28.0. Each task file records which acceptance criteria are met.
- **What running them changed in this note.** The analysis below is kept as written; these points correct it:
  - Idea 1: the headless `SystemExit` effect is now run, not only traced. On QGIS 3.34 the runner closed stdout.
    QGIS Desktop is still unchecked.
  - Idea 3: the crash notes were reproduced on QGIS 3.34, not on 4.2.2. Two were kept: owner objects held in a
    variable, and no use of a replaced renderer. The notes about the GUI thread and event loops were kept too.
    Left out: a removed layer, which raises cleanly; a widget in the offscreen runner, which did not crash; and the
    notes not reproduced (`qgis._3d`, large-polygon labels, pandas datetimes).
  - Idea 5: the catch was wrong on Qt 5. Qt does not deliver the socket timer's event again while
    `process_server` is still running, so a second command waits even without the guard. The guard stays as a
    second line. The render is cancelled with `job.cancel()` after the deadline, not with `cancelWithoutBlocking()`.
    Layout exports get no warning, since the hang was not reproduced.
  - Idea 6: built as a new tool, `qgis_project_inspect`. North can switch to a wider existing call in review.
- **Not checked:** QGIS Desktop in plugin transport (TASK-30 #3, TASK-34 #5, TASK-35 #3) and Windows (TASK-33 #4). The
  plugin-transport render test runs the real socket server in a QGIS Python with an event loop, not in Desktop.

## What was reviewed

- Mapsuke 1.6.2 by MIERUNE Inc., GPL v2, from the QGIS plugin repository. Source: https://github.com/MIERUNE/mapsuke.
- The release zip from the GitHub release `v1.6.2` has sha256 `20c7b48e44e96763836aba6722bb2c7b258d37278ea520255434372a296f872d`,
  the hash given in the brief. Its files match tag `v1.6.2` (commit `1151843`) byte for byte, except `metadata.txt`,
  where the release script writes `version=1.6.2` in place of `version=dev`.
- Read in full: `plugin.py`, `__init__.py`, every module in `core/`, `ui/dock.py`, both bundled `SKILL.md` files, `README.md`.
  Searched for process, file, network and link calls: `ui/chat.py`, `ui/capability_tabs.py`, `ui/session_picker.py`, `ui/icons.py`, `i18n.py`.
- File references below are `path:line` inside the zip's `mapsuke/` folder, or in this repo.
- Not done: running Mapsuke, or checking any claim on a live QGIS. Its metadata asks for QGIS 3.44 to 4.99, so QGIS 4.2.2 is in range.

## The leads, checked

| Lead | Verdict | Evidence and nuance |
|---|---|---|
| Claude Code is launched with `disableAllHooks: true`, `--setting-sources user`, `--tools default --permission-mode dontAsk` | Confirmed | `core/agent.py:136-167`. `--tools default` and `dontAsk` are used when skills, connectors or web search are on, which is always the case in 1.6.2 (next row). Otherwise `--tools ""`. |
| Skills and connectors are on by default in each new chat | Confirmed, and stronger | `core/session.py:107-110` and `732-735`. The settings dialog always saves both flags as on (`ui/capability_tabs.py:146-148`), so 1.6.2 has no switch that turns them off. Only chats saved by older versions can still have them off (`core/session.py:639-640`). Single connectors can be denied per chat, and single personal skills switched off. |
| Agent code runs by `exec` inside QGIS, and Ask mode is the only gate | Confirmed | `core/runtime.py:358-379`, on the GUI thread. The prompt itself says the risk field "is not a sandbox" (`core/protocol.py:52`). Auto mode runs a block whenever the model leaves `risk` empty. Full auto runs every block (`core/session.py:456-461`). |
| The approval card has "Run auto" and "Run always" buttons | Confirmed, labels differ | Buttons read "Run once", "Run Auto", "Run Full auto" (`ui/dock.py:157-161`, wired at `180-181`, `481-488`). Each switch first shows one consent dialog, default No (`ui/dock.py:242-264`). After that, blocks run without asking. |
| Session start syncs `mapsuke-*` skills into the user skills folder, overwrites same-named copies silently, creates missing ones only after Yes | Confirmed | `core/protocol.py:189-210`, `ui/dock.py:43`, `611-628`. Runs on every new chat, restore and session switch. Local edits to a `mapsuke-*` skill are lost at the next start. The README says so too. |
| The system prompt tells the agent to write new skills there | Confirmed, with a condition | `core/protocol.py:213-219`: when the user asks to create or change a skill, the agent writes it there through the Python bridge. |
| `add_tool` registers agent-written Processing scripts that load at every QGIS start | Confirmed | `core/processing_provider.py:260-393`. The source runs once at registration (`322`), then goes to the profile's Processing scripts folder (`315-316`, `358-364`). QGIS imports every script there at start-up, so top-level code in a saved tool runs at each start of that profile. |
| Crash and hang notes in the system prompt | Confirmed | `core/protocol.py:96-114`, plus preview advice at `80-87`. |
| Render timeout and cancel | Confirmed | `core/runtime.py:162-318`. A `QgsMapRendererParallelJob` per map, a single-shot timer (120 s default, `173`, `222-227`), `cancelWithoutBlocking()` on expiry (`257`). Layout previews clone the layout and draw each map item off the GUI thread first. |
| Here: `waitForFinished()` with no deadline at `plugin.py:1148` and nine more | Confirmed: 10 calls | `qgis_mcp_workflows_plugin/plugin.py` 1148 (`render_map_base64`), 1222 (`render_layers_to_path`), 1502 (`render_wkt_features`), 2501 (`render_choropleth`), 2685 (`render_trajectory`), 3109 (`render_od_flows`), 3321 (`render_catchment`), 3488 (`render_diagram_map`), 3692 (`render_link_density`), 7117 (`batch_render`). Six `QgsLayoutExporter` exports have no deadline either, and no cancel: 4352 (`compose_layout`), 4738 (`compose_panels`), 4858 (`export_layout`), 4952 and 4978 (`export_atlas`), 7099 (`batch_render`). |
| Here: previews are dropped above `PREVIEW_MAX_BYTES` | Confirmed | `src/qgis_mcp_workflows/helpers.py:24` (1.5 MB), `133`. This is documented behaviour (`docs/DESIGN.md:969`, `CLAUDE.md`), and the response does not say that a preview was left out. |

The draft from an earlier session was in a temporary folder this session could not reach. Every claim here comes from the code.

## What Mapsuke does that this repo does not

- **A chat inside QGIS Desktop.** A dock runs the user's own Claude Code or Codex CLI, signed in with their subscription or an API key. No MCP setup.
- **The agent writes Python for each step.** It runs in the live project. This makes Mapsuke a generalist: any PyQGIS or Processing task, not a fixed tool list.
- **Approval per code block.** The modes are Ask, Auto (the model rates its own risk) and Full auto. Consent is recorded per mode.
- **Background work with progress and Stop.** Processing runs on `QgsProcessingAlgRunnerTask`, up to 8 per block (`core/runtime.py:61-159`).
- **The agent sees the map.** Previews render off the GUI thread with a timeout, then go back to the model as images. Large images are scaled to 1568 px on the long edge and switch to JPEG above 2 MB (`core/processing_provider.py:32-55`).
- **Its own Processing algorithms:** `project_state` (one-call snapshot), `view_image`, `download_file` (uses QGIS network settings, can be cancelled, avoids a crash in `native:filedownloader`), and `add_tool`.
- **An environment inventory, sent once per chat:** versions, installed Python packages, and the whole Processing catalog with short help (`core/environment.py`, `core/processing_catalog.py`).
- **Saving work as a tool.** After a reusable workflow, the agent offers to save it as a Processing script (`core/protocol.py:165-175`).
- **Session history** in SQLite. Messages sent mid-turn steer the running task. Desktop notifications, sign-in from QGIS, translated UI.
- **Two skills:** map design (projection choice, classification, map elements) and exporting results (PDF/HTML reports, verification).

## What this repo does that Mapsuke does not

- **Any MCP client, inside or outside QGIS.** Headless transport runs without QGIS Desktop, for cron, CI and unattended renders. Mapsuke needs Desktop and its dock open.
- **36 typed workflow tools plus `qgis_eval`.** Fixed schemas, deterministic output, typed errors that end with a `Next:` step. Every figure is drawn the same way each time.
- **Figure-pipeline features:** linked colour scales across panels, diverging and log scales, OD flows, trajectories, link density, section loads, routing, JIS mesh cells, DuckDB queries, atlas and layout export, PPTX decks.
- **Provenance and replay:** a `.provenance.json` sidecar per figure, and `qgis_export_session` writes a replay script from them.
- **Explicit gates:** `allow_python_eval` fails closed. DuckDB is read-only and cut off from files and the network. User recipes need `trust_foreign` to replay.
- **Tests without QGIS:** about 1,000 unit tests on a fake executor, plus live headless tests.
- **What reaches the model is bounded.** Each tool returns a summary. In Mapsuke the agent writes the code that decides what it prints.

The overlap is small: Mapsuke is interactive exploration in QGIS, this repo is a repeatable figure pipeline. Neither replaces the other.

## Ideas worth borrowing, ranked by value for the effort

Each idea has a proposed task. None is implemented in this PR. North keeps or drops each task when reviewing it.

### 1. `qgis_eval` code cannot end the runner (TASK-30). Effort XS, value medium

- **Mapsuke:** catches `BaseException` around `exec`, so `sys.exit()` cannot close QGIS (`core/runtime.py:369-371`).
- **Here:**
  - `execute_code` catches `Exception` only (`qgis_mcp_workflows_plugin/plugin.py:623`), and so do `execute_command` (`plugin.py:426`, `435`) and the headless loop (`src/qgis_mcp_workflows/executors/headless_runner.py:207`).
  - Traced in code, not run: in headless, a `sys.exit()` in eval code ends the runner process. The call fails with "runner closed stdout", and the next call starts a fresh runner, without the loaded project.
  - In the plugin, the `SystemExit` escapes the 25 ms timer slot. What QGIS then does was not checked.
- **Files here:** `qgis_mcp_workflows_plugin/plugin.py` (`execute_code`, Python 3.9-safe), `tests/` (a source check that runs without QGIS, plus a live headless test).

### 2. Scale large previews down instead of dropping them (TASK-31). Effort S, value high

- **Mapsuke:** scales to 1568 px and falls back to JPEG.
- **Here:** a 300 dpi figure is often over 1.5 MB, so the model gets no image of exactly the figures that matter, and is not told why.
- **Proposal:** above the cap, attach a scaled copy and say in the result that it is scaled and from what size. The file on disk stays as it is.
- **Pillow:** it is in `uv.lock` only through the `pptx` extra. The task decides whether it becomes a base dependency, or whether the preview stays dropped, with a stated reason, when Pillow is missing.
- **Files here:** `src/qgis_mcp_workflows/helpers.py`, `tests/test_preview.py`, `docs/DESIGN.md` (output discipline, line 969), `CLAUDE.md` (Key Details). Also `pyproject.toml` and `uv.lock` if Pillow moves.

### 3. Crash and hang notes in `qgis_eval`'s description (TASK-32). Effort S, value medium

- **Proposal:** add a few short, paraphrased warnings to the tool description:
  - Hold a returned settings object in a variable before calling methods on it.
  - Clone symbols from a renderer's ranges or categories held in a variable.
  - Do not touch a renderer, symbol or layer after replacing or removing it.
  - Run `import qgis._3d` before 3D canvas APIs.
  - No event loops, dialogs, `sys.exit` or long loops: in the plugin, eval runs on the GUI thread.
  - Before a layout export, move labels on very large polygons to over-point placement.
- Each note is checked on QGIS 4.2.2 (or against QGIS docs) before it ships. Mapsuke's pandas datetime note stays out unless it reproduces on our bundles.
- **Files here:** `src/qgis_mcp_workflows/server.py` (`qgis_eval` docstring), `docs/DESIGN.md` (§4 `qgis_eval`), `tests/test_eval.py`.

### 4. Headless calls end at their deadline (TASK-33). Effort S to M, value high

- **Here:** `HeadlessExecutor.dispatch` accepts `timeout` and ignores it (`src/qgis_mcp_workflows/executors/headless.py:289-300`; the comment at `360-362` says so). It also holds its lock while it waits.
  - So one hung render blocks that call and every later call, with no end.
  - The plugin transport already gives up on the client side (`src/qgis_mcp_workflows/client.py:96-107`).
- **Proposal:** on expiry, stop the runner, raise a typed error that says the loaded project is gone, and start a fresh runner on the next call.
- **Origin:** this is not a Mapsuke feature. It is the cheap half of idea 5, found while checking it.
- **Files here:** `src/qgis_mcp_workflows/executors/headless.py`, `src/qgis_mcp_workflows/errors.py`, `tests/test_headless_executor.py`, `docs/DESIGN.md` (error model), `CLAUDE.md` (subprocess lifecycle).

### 5. Map renders cancel at a deadline (TASK-34). Effort M to L, value high

- **Here:** the 10 `start()` + `waitForFinished()` pairs listed above block the GUI thread until the render ends. In Desktop, a heavy render freezes QGIS.
- **Proposal:** one helper that waits with a deadline in a local event loop, cancels with `cancelWithoutBlocking()`, and raises a typed error naming what to reduce.
- **Catch:** the nested event loop lets the plugin's 25 ms socket timer fire again. `process_server` then needs a guard so a second command cannot start mid-render.
- **Layout exports have no cancel.** The task covers them with a pre-flight warning for the known label hang, and in headless with TASK-33.
- **Files here:** `qgis_mcp_workflows_plugin/plugin.py` (10 call sites, the helper, the `process_server` guard), `src/qgis_mcp_workflows/errors.py`, `src/qgis_mcp_workflows/server.py` (error mapping), a live test under `requires_headless`, `docs/DESIGN.md`.

### 6. One-call snapshot of the open project (TASK-35). Effort M, value medium

- **Mapsuke:** `project_state` returns, in one call:
  - the project path, CRS and active layer;
  - the canvas extent and scale;
  - up to 100 layers in panel order, each with id, name, type, provider, source, CRS, validity and visibility;
  - for vector layers, geometry type, feature and selection counts, and up to 100 fields.

  (`core/processing_provider.py:58-132`.)
- **Here, nothing gives that in one call:**
  - The `qgis://project` resource stops at 10 layers, without fields, source or layouts (`plugin.py:518-542`, `server.py:284-298`), and clients rarely read resources on their own.
  - `qgis_project_load` loads a file first.
  - `qgis_layer_inspect` takes one path at a time.
- **Proposal:** a read-only tool for the project already open, most useful in plugin transport before `qgis_batch_render`, `qgis_export_layout` or `qgis_export_atlas`. Layer sources go through `publicSource()`, so no passwords.
- **Files here:**
  - `qgis_mcp_workflows_plugin/plugin.py` (handler), `src/qgis_mcp_workflows/server.py` (tool and model), `src/qgis_mcp_workflows/compound.py`, a FakeExecutor test.
  - Tool counts in `CLAUDE.md`, `README.md` and `docs/DESIGN.md`, which `tests/test_docs_consistency.py` pins.
  - A version bump in `pyproject.toml` and `qgis_mcp_workflows_plugin/metadata.txt`, and `CHANGELOG.md`.

### Not proposed: exporting a recipe or replay as a registered Processing script

- **Recipes:** the five built-ins already exist as QGIS algorithms (`native:reprojectlayer`, `native:centroids`, `native:multiparttosingleparts`, `native:createpointslayerfromtable`, `native:polygonfromlayerextent`). A script would add nothing.
- **Replay scripts:** they run on the server's Python through `qgis_mcp_workflows.replay` (`src/qgis_mcp_workflows/session_export.py:1-9`). Many steps compute outside QGIS (panel scales, network assignment, routing, DuckDB).
  - A Processing script would need a second runtime inside QGIS's Python, which is 3.9 on macOS QGIS-LTR.
  - Mapsuke's `add_tool` also shows the cost: saved code runs at every QGIS start.
- High effort, low value for an MCP-driven, headless-first pipeline. Worth revisiting only if North wants to re-run a figure from the QGIS toolbox.

### Also considered, not proposed

- **Background Processing with progress:** each MCP call here is synchronous and bounded. A progress UI has nowhere to show.
- **A map-design checklist like the cartography skill:** the render tools already encode North's conventions. A paraphrased checklist could go in a doc if North wants one. Mapsuke's skill text is not copied here.
- **`download_file`:** no tool here downloads files. Tile basemaps go through QGIS providers.
- **The environment inventory:** `qgis_diagnose` covers versions.

## Risks of installing Mapsuke

1. **Python with your permissions.**
   - Agent code runs inside QGIS with your file and network access: home folder, synced folders, the Claude Code config folder, other QGIS profiles.
   - Stop cancels background jobs and the CLI. It cannot interrupt a block that is already running (`core/session.py:574-584`).
2. **The approval gate.**
   - Ask is the default, and an automatic mode saved without consent falls back to Ask (`core/session.py:92-99`). In Ask, reading each block is the whole defence.
   - A block can hide what it does, for example by running code it reads from a downloaded file.
   - Auto trusts the model's own risk rating. The card offers Auto and Full auto one click and one dialog away.
3. **Claude Code runs without your hooks, under your allow rules.**
   - Every 1.6.2 chat starts the CLI with its built-in tools, hooks off, and `dontAsk`. `dontAsk` refuses calls that would prompt, so what runs is what your user-level allow rules already permit, now with no hook to check it.
   - Your user-level MCP servers and claude.ai connectors load as well. Connectors can be denied one by one in the chat's settings.
   - Web search is off by default and blocked unless turned on (`core/session.py:114`, `core/agent.py:158-162`).
   - The prompt asks the agent not to use a shell for QGIS work (`core/protocol.py:115-117`). That is an instruction, not a control.
4. **Writes to the user skills folder.** This is the folder every Claude Code session on the machine reads.
   - Existing `mapsuke-*` skills are overwritten at each session start.
   - Missing ones are created after Yes.
   - Skills the agent writes on request (through Python, not through Claude Code's tools) load in every later Claude Code session.
   - Declining the prompt keeps the folder clean only while no `mapsuke-*` folder exists.
5. **Code that persists in the QGIS profile.** A tool saved with `add_tool` runs its top-level code at every start of that profile, with no prompt. The agent is told to offer saving tools on its own initiative. It registers one only after you accept.
6. **What leaves the machine.**
   - The first request sends the QGIS, Qt and Python versions, the OS string, every installed Python package, and the Processing catalog.
   - The project snapshot includes layer source paths.
   - Anything the code prints goes to the model provider.
   - For PFLOW or GUFM data, check the data terms before pointing Mapsuke at those files.
7. **Local records.**
   - Full sessions (messages, code, outputs) in the profile's `mapsuke/sessions.sqlite3`, with a CLI working folder beside it (`core/session.py:31-32`, `82`).
   - Claude Code also keeps its own transcripts.
8. **Smaller points.**
   - Links in replies open in the browser when clicked (`ui/chat.py:132`).
   - "Check connections" runs `claude mcp list`, which starts your stdio MCP servers (`ui/capability_tabs.py:173-198`).
9. **Next to this repo's plugin, in the same profile.**
   - Both run on the GUI thread. A render or export from this repo freezes the Mapsuke dock until it ends.
   - Mapsuke code and jobs can add, remove or restyle layers that `qgis_batch_render`, `qgis_export_layout` and `qgis_export_atlas` read from the open project.
   - Mapsuke adds four `mapsuke:` algorithms to the Processing registry, which `qgis_eval` code also sees.

### The three choices

| Choice | What it keeps away | What it does not |
|---|---|---|
| Don't install | Everything | Nothing to try. The ideas above need no install. |
| Separate QGIS 4 profile, Ask mode on, skills prompt declined | This repo's plugin (`install.py` links only the profile it is given, `default` unless `--profile`). Mapsuke's sessions and saved tools stay in the trial profile. | Python's access to your files and network. Claude Code under your allow rules with hooks off. Connectors. Agent-written skills. Usage on your subscription. |
| Default profile | Nothing extra | All of the above, plus sharing the profile you render figures in (risk 9). Saved tools load there at every start. |

**Advice for the second choice:**
- Deny every connector in the chat's settings and leave web search off.
- Use a scratch project with no licensed data.
- Read every block.
- Afterwards, delete the profile and check the user skills folder for `mapsuke-*` folders.

**Recommendation:** don't install for now; the ideas need no install. If North wants to try it hands-on, use a separate profile for a fixed trial.

## Found in this repo along the way

- **The plugin socket does not check `allow_python_eval`.** The gate lives in the MCP server (`src/qgis_mcp_workflows/server.py:5004`). While Run MCP is on, any local process can send `execute_code` to `localhost:9877`. Mapsuke's agent can already run Python in-process, so this adds nothing for Mapsuke. It is noted for completeness, with no task.
- **Headless `timeout` is unused** (idea 4), and `execute_code` does not catch `SystemExit` (idea 1).
- **Baseline on this branch:**
  - `uv run --no-sync pytest tests/ -q`: 982 passed, 103 skipped, 19 deselected (Linux, Python 3.12, no QGIS).
  - `uv tool run ruff check src/ tests/`: no findings.

## Licence

Both projects are GPL v2. This note borrows ideas, not code. Any adopted wording, such as the crash notes or a map-design checklist, is to be paraphrased, unless North decides otherwise.
