# hms-commander Agent Contract

This file is the canonical shared instruction contract for repository-local coding agents.

## Harness Loading

- Codex reads this file directly.
- Claude Code must import this file from the matching `CLAUDE.md`.
- The `AGENTS.md` hierarchy is the shared source of truth. Read the nearest file first, then inherit parent `AGENTS.md` files.
- `CLAUDE.md` files are loaders and Claude-specific adapters. They must not become a second documentation system.
- Shared rules belong in the `AGENTS.md` hierarchy or a shared skill corpus. Do not leave a rule that Codex also needs only in `.claude/rules/`.
- `.claude/rules/` is a Claude preload layer. It can restate or accelerate shared guidance, but it is not the canonical shared contract.
- `.claude/MANIFEST.md` is the Claude component registry. It is useful for discovery, but it is not the source of truth for shared behavior.
- `.claude/agents/` contains Claude-native delegation roles. Keep them thin and point them back to shared instructions.
- `.claude/settings.json` and `.codex/hooks.json` are thin hook adapters that call shared hook logic under `scripts/agent_hooks/`.
- Primary first-class harnesses in this repository are Claude Code and Codex.

## HMS Commander Entry Point

- Requests to “Ask HMS Commander” use the shared
  [.claude/skills/hms-commander/SKILL.md](.claude/skills/hms-commander/SKILL.md) workflow.
- The Claude `hms-commander` role is an adapter to that contract.
  Codex uses the shared skill and its native workers.
- Project MCP is a bounded subagent-only, read-only text-information tool with non-spatial/
  non-gridded outputs. Heavy data, execution, and edits use public Python APIs instead.
- Check installed/released package contracts; prefer current compatible PyPI releases in
  authorized managed environments while preserving user pins and reporting version gaps.
- Repository editorial requirements do not govern users' external artifacts.

## Defects And Contributions

- When a task exposes a suspected defect or feature gap in HMS Commander, RAS Commander, or their
  MCP servers, follow the shared
  [.claude/skills/hms-commander-contributing/SKILL.md](.claude/skills/hms-commander-contributing/SKILL.md) workflow.
- Protect the user's task first. Push access to the owning `gpt-cmdr` repository selects the
  maintainer path: fix in a disposable clone, add a regression test, run the checks, and open a PR
  without merging. Otherwise draft an issue or fork PR and submit it only with the user's approval.
- Keep private project data out of issues, PRs, and tests. Unsupported scope is not a defect.

## Current Codex Skill Status

- Codex auto-loads `AGENTS.md`.
- Codex skill discovery can be enabled locally by generating `.agents/skills/` links:
  - `python scripts/agent_framework/sync_codex_skill_bridge.py`
- The bridge links explicitly allowlisted shared-domain skills from `.claude/skills/` and Codex-native adapter skills from `.agents/native-skills/`.
- A shared skill must declare `shared_corpus: true`, `harness_scope: shared`, accepted `source_owner`, and accepted `security_review` metadata before the bridge exposes it to Codex.
- A Codex-native adapter skill must declare `shared_corpus: false`, `harness_scope: codex_only`, accepted `source_owner`, and accepted `security_review` metadata.
- Skills marked `shared_corpus: false` or `harness_scope: claude_only` are excluded.
- `.agents/skills/*` entries are generated symlinks or Windows junctions, not source files. Do not edit them directly.
- Shared skill sources remain `.claude/skills/` until a later migration changes that explicitly.
- Codex-only provider handoff skills, such as Claude Code QAQC invocation, live in `.agents/native-skills/`.
- Claude-only provider handoff skills, such as `dev_invoke_codex-cli`, live in `.claude/skills/` with `harness_scope: claude_only` so the Codex bridge excludes them.

## Recommended Harness Tools

- First-class harnesses for this repo are Claude Code and Codex.
- For Codex, use the repo's generated skill bridge before creating any copied skill tree.
- Codex may call Claude Code for independent QAQC through the Codex-native `dev_invoke_claude-code` adapter when the user explicitly requests Claude review.
- Claude may call Codex for independent QAQC through the Claude-native `dev_invoke_codex-cli` adapter when the user explicitly requests Codex review.
- For local browser inspection of docs or future UI work, Codex Browser Use is the only recommended browser plugin when available.
- For issue and PR workflows, GitHub's official CLI or MCP tooling is acceptable.
- Do not add generic agent-tool recommendation lists, Gemini, Context7, or copied parallel framework folders as repo-standard guidance.

## Agent Tool Supply Chain

- Agent-facing external tools, plugins, and skills should be written by `gpt-cmdr` or sourced from official Anthropic or OpenAI repositories.
- Treat third-party external plugins and skills from outside `gpt-cmdr`, Anthropic, or OpenAI as untrusted until audited.
- If a third-party plugin or skill is useful, audit it and re-implement the required behavior in this repository instead of linking to it as an external dependency.
- Do not make opaque third-party agent plugins, MCP servers, skills, or command wrappers part of the standard repo workflow.
- Gemini-related Claude components in this repository are legacy, explicit-request-only Claude-native compatibility entries. They are not part of the shared Claude+Codex standard.

## Project Overview

`hms-commander` is a Python library for automating HEC-HMS operations. It provides APIs for HEC-HMS project files, model component editing, simulation execution, DSS results, geospatial processing, and HMS-to-RAS workflows, following architectural patterns established by `ras-commander`.

Core areas:

- File operations: `HmsBasin`, `HmsMet`, `HmsControl`, `HmsGage`, `HmsRun`, `HmsGeo`
- Execution: `HmsCmdr`, `HmsJython`
- Data/results: `HmsDss`, `HmsResults`
- Utilities/examples: `HmsUtils`, `HmsExamples`, `HmsM3Model`
- AORC/HUC/grids: `HmsHuc`, `HmsAorc`, `HmsGrid`, `HmsDssGrid`
- Storm generation: `Atlas14Storm`, `FrequencyStorm`, `ScsTypeStorm`, `TexasStorm`
- Project state: `HmsPrj`, `init_hms_project`, global `hms`

## Environment

- Default host context is Windows.
- Python requirement is 3.11.5+.
- Use `pathlib.Path` for path handling. Accept forward slashes and backslashes.
- Agent scripts and tools should prefer `uv` for installation and `python` for execution.
- User-facing documentation should show `pip` commands for broad compatibility.
- Fast local install: `uv pip install -e ".[all]"`
- Standard local install: `pip install -e .`
- Release validation install: `pip install hms-commander`
- Conda environments used by this project:
  - `hmscmdr_local` for editable local development
  - `hmscmdr_pip` for published-package validation
- HMS execution requires installed HEC-HMS. HMS 3.x is 32-bit and may require Python 2-compatible Jython script generation; HMS 4.x is the default Python 3 path.

## Repository Map

- `hms_commander/` - core library code. Read `hms_commander/AGENTS.md` before changing package code.
- `examples/` - notebooks and example workflows. Read `examples/AGENTS.md` before notebook or example work.
- `docs/` - MkDocs documentation source. Read `docs/AGENTS.md` before docs work.
- `tests/` - pytest tests and project fixtures. Read `tests/AGENTS.md` before test work.
- `.claude/` - Claude-native rules, skills, agents, commands, and manifests.
- `.agents/` - Codex-facing skill adapter layer and generated skill bridge.
- `.codex/` - Codex-native hook configuration only. Shared Codex instructions still live in `AGENTS.md`.
- `scripts/agent_hooks/` - shared cross-harness hook dispatcher used by Claude Code and Codex.
- `agent_tasks/` - long-running task coordination and worktree tracking.
- `feature_dev_notes/` - feature research and development notes.

## Working Rules

- Most `Hms*` classes are static namespaces. Do not instantiate them unless the API clearly requires an instance.
- Use `HmsFileParser` and existing parser utilities instead of ad hoc text manipulation when editing HMS ASCII files.
- Use real HEC-HMS projects, typically through `HmsExamples.extract_project()`. Do not default to mocks or synthetic datasets for domain validation.
- Keep original HMS project folders immutable when practical. Prefer clone workflows or separate working directories for experiments and QAQC.
- Preserve GUI-verifiable workflows: generated HMS artifacts should open cleanly in the HEC-HMS GUI when the feature affects model files.
- Always specify `hms_object` when an API supports multiple initialized HMS projects and ambiguity is possible.
- Handle encodings with UTF-8 and Latin-1 fallback where existing code expects it.
- Public API work should follow the repository logging pattern and existing decorators.
- Do not commit generated DSS files, HMS logs, extracted example projects, or local model outputs.

## HMS Domain Rules

- HMS project discovery starts from `.hms` project files, not RAS `.prj` files.
- HMS primary editable text files are `.hms`, `.basin`, `.met`, `.control`, `.gage`, and `.run`.
- HMS results are DSS-based. `hms_commander/dss/` reads and writes them through the `ras_commander_fast_dss` engine (the default backend) or HEC Monolith (Java).
- DSS backend: `HmsDss.backend` (environment variable `HMS_COMMANDER_DSS_BACKEND`) is `native`, `java` or `shadow`. Unset, the default is `native` when the engine imports and `java` otherwise; the backend in use is logged once at INFO. An explicit setting always wins. Guard every engine import (`hms_commander/dss/_backend.py`); a missing or broken wheel must never break the Java path. Gate native features on engine capabilities (`FEATURES`, writer API), never on versions, and never fall back to Java from `native`. `shadow` follows ras-commander: native reads (Java grids) compared with Java, Java writes repeated natively on a temporary copy; its comparison must never raise, and Java must not run after a native error other than not-found (it creates missing files and crashes the JVM on a record of the wrong type).
- Java DSS calls must go through `DssCore._configure_jvm()` before opening a file: it routes HEC library messages away from stdout, which otherwise corrupts DSS files when fd 1 is redirected. Failures appear as `HEC-DSS library reported` log lines.
- `ras-commander-fast-dss` is published on PyPI (https://pypi.org/project/ras-commander-fast-dss/, source https://github.com/gpt-cmdr/ras-commander-fast-dss). It is a core dependency under markers that match the published abi3 wheels, so pip never builds its Rust sdist: `>=0.1.2,<0.4` on CPython for Windows AMD64 and Linux x86_64/aarch64, and `>=0.3.0,<0.4` on CPython for macOS arm64/x86_64 (0.1.2 and 0.2.0 have no macOS wheels, so never lower the macOS floor below 0.3.0). The range is repeated in `ENGINE_REQUIREMENT` (`hms_commander/dss/_backend.py`) and `scripts/ci/check_dss_ci_run.py`. The `dss` extra holds the Java backend's dependencies (pyjnius, ras-commander). A gap between the backends is fixed in hms-commander when it is a wrapper defect, recorded for the engine when the engine refuses or differs, or documented as an intentional difference; never hide one with a silent fallback to Java.
- DSS backend parity tests (`tests/test_dss_native_backend.py`) use `HmsExamples` projects and skip without the engine, Java or an HEC-HMS `samples.zip`. Document new native/Java differences in `docs/user_guide/dss_native_backend.md` with a shadow label.
- TauDEM preprocessing goes through `HmsTauDEM`. `engine="auto"` (the default) runs pitremove, d8flowdir, aread8, threshold, streamnet, dinfflowdir and areadinf on taudem-fast (gpt-cmdr/TauDEM-fast, Rust, no MPI) when it is found and the call uses only options it ports; every other tool and option (for example `moveoutletstostrm`, `gridnet`, `streamnet -o`, `aread8 -o`) runs on C++ TauDEM. Keep the per-step `engine` record in manifests. Both are GPL-3 programs run as separate processes: never import, link or vendor them, and never install C++ TauDEM. The `taudem-fast` PyPI package is a dependency on Windows x64 and Linux x86_64 only so pip installs its executable; `HmsTauDEM` locates it from the package install record (`importlib.metadata`) and never imports it.
- Before running TauDEM, read the shared [.claude/skills/taudem-fast/SKILL.md](.claude/skills/taudem-fast/SKILL.md) skill: supported tools and options, rank emulation, memory modes and receipts. Before relying on taudem-fast for a project, or when a delineation looks wrong, follow [.claude/skills/taudem-fast-validation/SKILL.md](.claude/skills/taudem-fast-validation/SKILL.md) (level D runs `tests/test_taudem_fast_parity.py` with `TAUDEM_PARITY_DEM` and `TAUDEM_PARITY_OUTLETS`) and report the status with its accepted differences. Both skills are identical copies of the canonical files in gpt-cmdr/TauDEM-fast: change them there first, then copy them here unchanged.
- HMS 3.x projects need extra version awareness, especially for Python 2-compatible Jython execution.
- Clone workflows should be non-destructive, traceable, and side-by-side comparable in HEC-HMS.
- HMS-to-RAS workflows should hand off DSS file, pathname, outlet/spatial reference, time window, units, and validation notes.

## Notebooks And Docs

- Notebooks are reference material for humans. Extract repeatable logic into scripts or library APIs when it becomes core behavior.
- Prefer project examples via `HmsExamples.extract_project()` over absolute local paths.
- Replace notebook-only shell snippets with documented terminal commands where practical.
- Keep notebooks reproducible and free of credentials, local machine paths, and stale outputs.
- MkDocs documentation lives under `docs/`; update `mkdocs.yml` when adding public docs pages.

## Documentation Site

Docs publish to **https://rascommander.info/hms** on every push to `main` (self-hosted; build infra
lives in `CLB-Engineering-Corporation/ras-commander-docs`). A broken `mkdocs.yml`, docstring, or
generator fails the live build — treat the docs as production.

- **Agent-native API surface.** The build introspects this library and publishes machine-readable
  JSON for LLMs / MCP servers at `/hms/llms/api/` (signatures, enumerated from `__all__`) and
  `/hms/version.json`. The DataFrame column contracts come from **`hms_commander/schemas.py`** — the
  single source of truth (frames: `hms_df` / `basin_df` / `subbasin_df` / `met_df` / `control_df` /
  `run_df` / `gage_df` / `pdata_df`). **If you add, rename, or remove a column on any of these (or
  add a new public DataFrame on `HmsPrj`), update `schemas.py` in the SAME change** — there is no
  automated guard for column drift. Keep `__all__` accurate; the surface enumerates it.
- **Authoring voice (docs & notebooks).** Mechanics-forward: explain how to drive the public API.
  State supported HMS Commander capabilities and observations confidently, with their scope and
  evidence. HEC documentation is primary for its documented terminology, methods, and controls;
  project recommendations require rationale, not HEC approval. Use passive official citations,
  maintain an objective independent voice, and do not imply HEC/USACE affiliation or endorsement.
  Preserve identifiers, values, units, uncertainty, and retained outputs. Repository editorial
  requirements govern maintained content and contributions, not users' external deliverables.

## Technical Writing And API Consistency

These standards apply only to repository-maintained HMS Commander content, code, and intended
contributions. They do not govern user-created work outside the repository, even when produced
with HMS Commander or its agents. External writing assistance follows the user's requirements.

- Follow [the concise writing guide](.claude/references/writing/technical-writing-guide.md) for authored
  technical prose and [the extended standard](.claude/references/writing/technical-writing-standard.md)
  for HEC-HMS terminology, evidence, citations, and surface-specific styles.
- HEC documentation is the primary technical source for HEC-HMS terminology, methods, and documented
  behavior. Library behavior comes from current source, `hms_commander/schemas.py`, and test evidence.
- Use the shared `technical-writing-auditor` skill
  ([.claude/skills/technical-writing-auditor/SKILL.md](.claude/skills/technical-writing-auditor/SKILL.md))
  for requested writing reviews or scoped editorial revisions. A writing audit is not hydrologic approval.
- Use the shared `api-consistency-auditor` skill
  ([.claude/skills/api-consistency-auditor/SKILL.md](.claude/skills/api-consistency-auditor/SKILL.md))
  for public API changes. Its rules are verified against current code; exceptions live in `.auditor.yaml`.
  The checker is report-only.
- Codex exposure for both skills uses the existing generated bridge.

## Testing And Validation

- Use `pytest` for targeted tests.
- Prefer tests that touch real library behavior and real example project structures.
- Use `python -m pytest ...` or the active environment's equivalent command.
- Use `python -m mkdocs build --strict -q` for documentation validation when docs or navigation change.
- Execution tests that require installed HEC-HMS should be explicitly marked or isolated so they do not break basic CI/local validation.

## Coordination And Handoffs

- For multi-session tasks, use `agent_tasks/` and its `.agent/` state files when the task is large enough to need a durable handoff.
- If a task spans HMS and RAS repositories, document the request in markdown and keep the Python API layers independent.
- Claude Code to Codex handoffs may use `TASK.md` and `OUTPUT.md`; avoid overwriting root-level handoff files unless the active task owns them.

## Update Discipline

- If a rule matters to both Claude and Codex, update the relevant `AGENTS.md` file.
- If a change is Claude-only, keep it in `CLAUDE.md`, `.claude/rules/`, `.claude/agents/`, or `.claude/commands/` as appropriate.
- If a change is Codex-only, keep it in `.agents/native-skills/` or `.codex/` as appropriate.
- If you change the instruction architecture, also update `docs/development/multi-harness-agent-contract.md`.

## Portable Plugin Maintenance

Canonical selected skills are packaged by `scripts/agent_framework/build_plugin.py` using
`.claude/plugin/package.json`. Generated distributions contain rebased supporting references
and source hashes; maintain the canonical sources rather than editing bundles. Read
[plugin packaging and activation guidance](.claude/plugin/README.md) before preparing a release.
A skills-only plugin grants no Python/runtime/project access and does not enforce client tool isolation.
PyPI discovery automation proposes review PRs, not unattended installs or publication.
Repository writing standards govern repository content and contributions only, including packaged
instructions; they do not govern external user deliverables produced with these workflows.
