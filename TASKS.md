# VersusAI Agent Task Queue

This file is the shared work queue. The technical lead creates and prioritizes tasks. Antigravity executes only one task marked **READY** at a time.

## Status definitions

- **READY** — authorized to execute now.
- **IN PROGRESS** — executor has started; do not duplicate the work.
- **REVIEW** — implementation and report are ready for technical-lead review.
- **BLOCKED** — execution stopped with a concrete blocker.
- **DONE** — accepted by the technical lead.

---

## VAI-008 — Repair Windows installation of the local proto-ts package

**Status:** DONE  
**Branch:** `work/agent-coordination-and-oauth-hardening`  
**Executor:** `ANTIGRAVITY_LOCAL_VERIFY`  
**Dispatch:** `MANUAL_BOOTSTRAP`  
**Target SHA:** `bbd109cab6415e7141f5598135062049309c8910`  
**Technical owner:** Versus  
**Priority:** P0 — Desktop build blocker

### Context

The previous Windows diagnostic proved that `packages/proto-ts/package.json` and its built `dist/index.js` / `dist/index.d.ts` are present, but `apps/desktop/node_modules/@versus/proto-ts/package.json` is missing. The installed package path is inconsistent across C: and D: junction targets. Node resolution, `npm ls` and TypeScript resolution therefore fail before the desktop can typecheck.

Versus added `apps/desktop/.npmrc` with `install-links=true`. npm documents that this makes `file:` dependencies install as packed regular packages instead of symlinks, avoiding dependence on a stale Windows junction target.

### Authorized local verification

1. Confirm branch and clean worktree; sync exactly to Target SHA. Do not overwrite unrelated local work.
2. Read `apps/desktop/.npmrc` and confirm npm resolves `install-links=true` from the desktop project directory.
3. From `apps/desktop`, run `npm install` to repair the installed dependency using the committed project config. Do not delete the entire `node_modules`, change drive mappings, or alter source files. If npm reports that a lockfile is missing or requires a controlled update, capture the exact output and stop before committing lockfile changes.
4. Confirm `apps/desktop/node_modules/@versus/proto-ts/package.json` exists and contains the expected package name, main and types entries.
5. Run `npm ls @versus/proto-ts`, `node -p "require.resolve('@versus/proto-ts')"`, and `npm run typecheck` from `apps/desktop`.
6. Run `npm run test:ipc-security` from `apps/desktop`.
7. If typecheck passes, run `npm run build` from `apps/desktop`. Do not attempt packaging or deployment in this task.

### Acceptance criteria

- npm installs the local file dependency as a regular package, not a junction/symlink.
- Package metadata and built declarations are resolvable from the desktop project.
- `npm ls`, `require.resolve`, desktop typecheck and IPC security tests pass.
- Desktop production build passes if typecheck succeeds.
- No product source changes are made locally.
- Report exact commands, exit codes, resulting package path/type, toolchain versions and tested SHA in `AI_REPORT.md`.
- Set VAI-008 to REVIEW or BLOCKED. Do not mark DONE.

### Safety / out of scope

- Do not delete or recreate the whole `node_modules` directory.
- Do not change junctions, drive mappings, credentials or environment-wide npm configuration.
- Do not edit product source, package manifests or lockfiles locally.
- Do not merge, deploy, modify `main` or change production.

---

## VAI-009 — Full Windows Desktop runtime and integration acceptance

**Status:** READY  
**Branch:** `work/agent-coordination-and-oauth-hardening`  
**Executor:** `ANTIGRAVITY_LOCAL_VERIFY`  
**Dispatch:** `MANUAL_BOOTSTRAP`  
**Target SHA:** `74e5f34ba2bc37b596ba74a652a7a18217020dd7`  
**Technical owner:** Versus  
**Priority:** P0 — first complete Windows desktop acceptance gate

### Context

The previous run reached only the first blocker: Electron could not find the Local Agent binary because no Desktop lifecycle script built it. Versus has now added `apps/desktop/scripts/build-local-agent.mjs`, wired it into dev/build/integration/smoke/updater lifecycle scripts, and added Go setup plus Electron smoke execution to the Windows CI workflow.

The first Phase A run verified dependency resolution, typecheck and IPC security, and successfully built `bin/local-agent.exe`, but integration tests stopped because `bin/cloud-gateway.exe` was not built. Versus added `apps/desktop/scripts/build-cloud-gateway.mjs`; `pretest:integration` now builds both Go services. The next Windows run built both binaries and passed dependency resolution, typecheck and IPC security, but `LocalAgentSupervisor.health()` failed with gRPC `14 UNAVAILABLE: No connection established`. Versus traced the startup race: the Local Agent emits its ready payload after binding listeners while `grpc.Server.Serve()` starts asynchronously. Commit `74e5f34ba2bc37b596ba74a652a7a18217020dd7` makes `LocalAgentSupervisor.start()` wait for the gRPC channel to reach `READY` within the startup deadline and shuts down the child on failure. This task is deliberately NOT a "does the window open?" check. It validates the complete local runtime path, integration boundaries, user-visible UI, packaging resources and process lifecycle. The exact target SHA above is mandatory. Do not silently test an older product commit.

### Phase A — Clean-checkout build and static gates

1. Confirm exact branch, clean worktree and HEAD. Fetch the target SHA and fast-forward only if the worktree is clean and the branch is not divergent. Never reset, clean, stash or overwrite user changes.
2. Record Windows version/build, CPU architecture, Node/npm/Go versions, Antigravity CLI version, starting HEAD and final tested SHA.
3. Read `AGENTS.md`, `TASKS.md`, `AI_REPORT.md`, `apps/desktop/package.json`, `apps/desktop/electron-builder.yml` and the Local Agent build/resolver files.
4. From `apps/desktop`, run `npm ls @versus/proto-ts`, `npm run typecheck`, `npm run test:ipc-security`, `npm run test:integration`, and `npm run build`. Record each command separately with exit code and duration. Do not skip tests just because a later runtime check is the main objective.
5. Verify `bin/local-agent.exe` exists, is non-empty, is a valid Windows x64 executable, and was built from the target checkout. Verify the generated binary is ignored by Git and no binary was staged/committed.
6. Verify the built Desktop output contains main, preload and renderer artifacts.

### Phase B — Electron smoke and actual Windows GUI

1. Run `npm run test:electron-smoke`. Require exit code 0 and the `SMOKE_TEST_PASS` event. Record the full sanitized output.
2. Run `npm run dev` and inspect the actual Windows desktop:
   - A visible Versus AI window opens; no blank page, fatal main-process error, renderer crash or missing asset.
   - Primary login/chat/workspace UI is present and interactive; test navigation, input focus, typing and basic UI interaction.
   - Browser DevTools/console has no uncaught exception or persistent critical resource failure. Do not hide or suppress errors.
   - Local Agent starts, reports healthy, returns system specs and RAG status, and remains connected during the session.
3. Exercise a local workspace operation that does not require external credentials: create/register a disposable test workspace under a temporary directory, verify it appears in the UI/runtime, then remove it and clean only that task-created temporary directory.
4. Close the app normally. Verify Electron and Local Agent processes both exit. Check for orphan processes by PID/process command line; do not kill unrelated processes.

### Phase C — Gateway, authentication, provider streaming and persistence

1. Inspect only whether the workstation already has a configured non-production test environment and test account. Do not print or copy secret values into logs, screenshots, commits or reports.
2. If a non-production OAuth account and a configured real provider are already available, execute the full vertical slice:
   - sign in through the actual Desktop UI;
   - confirm the authenticated Gateway session is restored and the user profile is shown;
   - submit a unique harmless prompt to the configured provider;
   - verify the response arrives incrementally (multiple deltas before completion), not as one buffered final response;
   - verify the completed user/assistant messages are synced and visible in chat history;
   - close and restart Desktop, authenticate/restore session as designed, and verify the same conversation is restored with its messages.
3. Capture timings and sanitized evidence. Never disclose access/refresh tokens, OAuth codes, provider keys, account identifiers or private prompt content.
4. If credentials/provider configuration are absent, do not request or invent secrets and do not use a production account. Mark this phase NOT RUN with the exact missing prerequisite. Do not mark the whole task DONE.
5. Record Gateway/Federation health and relevant sanitized logs. Do not change Gateway config, DNS, TLS, databases or provider settings during verification.

### Phase D — Packaged application and Local Agent resource resolution

1. Run `npm run package:dir` from `apps/desktop`. This must execute the prebuild Local Agent build and package the binary through `electron-builder.yml` extraResources.
2. Inspect the generated unpacked application and confirm `resources/bin/local-agent.exe` exists and is non-empty.
3. Launch the unpacked packaged executable (not the dev Electron command). Verify it resolves and starts the packaged Local Agent, loads the renderer and reaches healthy local runtime.
4. Close it normally and verify no orphan Electron/Local Agent processes remain.
5. Do not create a distributable release, sign, publish, upload, or install over the owner's existing production application. Do not run `dist:win`.

### Reporting and boundaries

- Update `AI_REPORT.md` with a phase-by-phase PASS/FAIL/NOT RUN matrix, exact commands, exit codes, durations, sanitized relevant logs, Windows/toolchain versions, exact tested SHA, process IDs and shutdown evidence.
- Update only the VAI-009 status/details in `TASKS.md`.
- Commit and push only `AI_REPORT.md` and `TASKS.md` to this feature branch. Do not commit build outputs, binaries, caches, screenshots containing personal data, or product source changes.
- If any phase fails, stop at the failure, preserve evidence and mark BLOCKED. Do not patch source locally; Versus owns implementation and will publish a new target SHA for a rerun.
- If Phase C prerequisites are missing, complete all other phases, mark Phase C NOT RUN and task BLOCKED pending a separate authorized test-environment setup. Never treat a skipped phase as a pass.

### Acceptance criteria

- Clean-checkout Local Agent build succeeds through npm lifecycle automation.
- Dependency resolution, typecheck, IPC security tests, integration tests and desktop build all pass.
- Electron smoke emits `SMOKE_TEST_PASS`.
- Actual Windows GUI is visible and interactive; Local Agent health/system-specs/RAG checks pass.
- Disposable local workspace operation succeeds and cleanup is verified.
- If non-production auth/provider configuration exists, real UI login → Gateway → provider streaming → history persistence → restart restoration succeeds.
- Packaged app includes and starts its own Local Agent from `resources/bin`.
- Both dev and packaged shutdown leave no orphan processes.
- No source/config/manifest/lockfile changes are made by Antigravity.
- Task ends REVIEW only if every applicable acceptance item passes; otherwise BLOCKED with explicit NOT RUN prerequisites. Only Versus may mark DONE.

### Safety / out of scope

- No production accounts, production provider keys, production database changes or deployment.
- No OAuth/provider secrets in logs or reports.
- No DNS/TLS/Gateway/provider configuration edits.
- No release signing, publishing, installer distribution or replacement of an installed application.
- No source edits, merge, main modification, force-push or permission bypass.

---

## VAI-001 — Harden and verify desktop OAuth callback binding

**Status:** REVIEW  
**Branch:** `work/agent-coordination-and-oauth-hardening`  
**Owner:** Antigravity (local execution); Versus (review)  
**Priority:** P0 — authentication security

### Context

A review of the current desktop implementation found that `completeOAuthCodeExchange` previously skipped OAuth state validation when a caller supplied `codeVerifier`, and only checked state when the vault value happened to exist. The technical lead has changed the function to require the pending state, PKCE verifier and redirect URI from the OS vault, compare state safely, reject conflicting caller-supplied values, and consume the one-time values before exchanging the authorization code.

### Scope

- Review the implementation in `apps/desktop/src/main/ipcHandlers.ts`.
- Confirm the callback path in `apps/desktop/src/main/index.ts` passes the returned `state` and does not require a renderer-supplied verifier.
- Confirm the Gateway exchange receives the vault-backed verifier and exact stored redirect URI.
- Verify one-time vault-secret deletion is fail-closed: any deletion failure must prevent the authorization-code exchange.
- Add or adjust focused tests only if the existing test structure supports them without a large refactor.
- Build the local proto package first (`npm run build` in `packages/proto-ts`), then run desktop typecheck to distinguish a missing generated `dist` package from a real TypeScript error. Run any focused checks that can run quickly.
- Commit this task to the assigned branch only after checks pass.
- Update `AI_REPORT.md` with exact evidence.

### Acceptance criteria

- Missing state is rejected.
- Missing pending vault state/verifier/redirect URI is rejected.
- Wrong state is rejected; equal-length state comparison is timing-safe.
- A caller cannot override the stored PKCE verifier or redirect URI.
- Valid callback flow uses stored values and remains compatible with the existing deep-link handler.
- No secret values are written to logs or reports.
- Desktop typecheck passes, or any pre-existing failure is precisely identified.
- A focused commit and report are available for review.
- OAuth vault-consumption failure blocks the Gateway exchange.

### Out of scope

- Production Google OAuth configuration changes.
- VPS, Nginx, database or DNS changes.
- Broad Electron IPC refactoring.
- Full multi-service integration suite unless a targeted failure requires it.

---


## VAI-006 — Build the local GitHub Watcher for Versus-directed hardware verification

**Status:** REVIEW  
**Branch:** `work/agent-coordination-and-oauth-hardening`  
**Executor:** `ANTIGRAVITY_LOCAL_IMPLEMENTATION`  
**Dispatch:** `MANUAL_BOOTSTRAP` (the watcher cannot dispatch its own first installation)  
**Technical owner:** Versus  
**Priority:** P1 — agent coordination infrastructure

### Correct operating model

Versus is the primary engineer and technical lead. Versus must do everything feasible through repository/GitHub/browser access: inspect source, design changes, edit files, prepare patches, commit/publish changes where supported, review diffs, and create precise verification tasks.

Antigravity is the local machine and hardware executor. It receives a Versus-authored task from GitHub, synchronizes the exact target revision, runs builds/tests and checks that require the owner's Windows machine, Electron runtime, local environment or physical hardware, then reports factual evidence back through GitHub. It is not the default primary coder and must not independently invent implementation work.

The Local Watcher is the bridge between them. It continuously watches the assigned GitHub branch and automatically dispatches Antigravity only when Versus publishes a new task marked READY for local execution. The owner should not have to manually copy prompts between systems.

### Required discovery

- Inspect the installed Antigravity CLI and confirm supported version, non-interactive/headless execution, output capture and permission controls from its local help/documentation.
- Verify a harmless, bounded CLI smoke test. Do not assume a command or permission flag exists.
- Verify Windows Task Scheduler per-user logon startup, stop/status/logging and uninstall behavior.
- If safe unattended dispatch is not supported, implement only the verified watcher/dry-run portion and report the exact limitation. Never pretend an interactive-only app is running headlessly.

### Watcher dispatch protocol

- Watch only repository `jodoistrodion-svg/versus-ai-engine` and branch `work/agent-coordination-and-oauth-hardening`; never dispatch work from `main`.
- Poll the remote branch at a bounded interval (default 30–60 seconds), using existing Git credential helpers. No embedded tokens, secrets, or credential output.
- Parse `TASKS.md` as structured task metadata. Dispatch only a newly observed task with a stable ID, a new task revision, **Status: READY**, and **Executor: ANTIGRAVITY_LOCAL_VERIFY** (or a separately explicit, narrowly authorized local implementation executor).
- The task must name the exact target commit SHA from Versus, verification commands, acceptance criteria and evidence expected. Ignore arbitrary commit messages, code changes, report changes, old READY tasks and watcher-generated commits as triggers.
- Before dispatch, verify expected local repository, branch, exact synchronization path and clean worktree. Fast-forward only if safe. On dirty worktree, wrong branch, divergence, conflict, network/auth failure or missing target SHA, fail closed and log a clear state. Never stash, reset, clean, force checkout or overwrite user work.
- Use an exclusive lock and durable task-ID + revision deduplication. Exactly one dispatch per READY revision. No duplicate concurrent agents and no retry loop. Retry only on a new task revision or explicit Versus-issued retry token.
- Mark task IN PROGRESS before launching, without losing the Versus-authored task instructions. Watcher status updates must be narrow and must not trigger itself.
- Launch Antigravity in its verified supported headless mode with a bounded timeout and captured output. Do not use `--dangerously-skip-permissions`; use least privilege. If an approval is required, surface it rather than bypassing it.
- Antigravity must read AGENTS.md, GEMINI.md, TASKS.md and AI_REPORT.md, then perform the exact local verification. In LOCAL VERIFY mode it must not modify product source files. Defects are reported to Versus for browser-side implementation. Local source edits require a separate explicit task.
- Treat the agent process exit code as one signal only. Completion requires a fresh GitHub report/commit and task state REVIEW or BLOCKED, tied to the requested target SHA.
- After REVIEW/BLOCKED, return to idle polling. Never merge PRs, deploy, mark DONE, modify production, or make engineering decisions.
- Provide documented commands for install/start, stop, status, logs and uninstall. Prefer per-user Windows Task Scheduler over a Windows service. Autostart installation must be explicit, verified and easy to disable.

### Reliability and safety

- Bounded network/process timeouts, exponential backoff, offline/auth failure handling and readable status.
- Never execute arbitrary shell commands embedded in task text. Only run a controlled dispatcher invocation; the agent follows repo policy and the scoped task.
- No token/secret/private-data logging. Redact sensitive output before writing AI_REPORT.md.
- Stale-lock recovery must verify process identity; never kill unrelated processes.
- Keep watcher implementation and state outside desktop app runtime/release artifacts.
- Do not change main, merge, deploy, alter production, change credentials, or bypass permissions.
- Small, documented implementation. No broad refactors.

### Antigravity verification/reporting behavior

For each dispatched task:
1. Record task ID/revision, target SHA, local starting HEAD, branch, dirty state, Windows version, Antigravity CLI version and relevant toolchain versions.
2. Fetch/synchronize only the assigned branch and target revision, safely.
3. Run only the listed targeted checks plus explicitly requested local runtime/hardware checks.
4. For Electron/desktop, launch the actual local build when requested and report observed behavior, not just compilation.
5. For hardware/device checks, identify the device/model and test procedure where available; do not claim hardware validation if no device was attached.
6. Report exact commands, exit codes, PASS/FAIL/NOT RUN, concise relevant logs, screenshots only when useful and safe, and tested commit SHA.
7. If failure is found, stop before source edits; provide reproduction steps and a minimal proposed fix for Versus.
8. Commit/push the report and status update to the assigned branch; set task REVIEW or BLOCKED.

### Acceptance criteria

- Dry-run detects a newly published READY + ANTIGRAVITY_LOCAL_VERIFY task and shows the planned dispatch without launching an agent.
- A controlled test proves one new task revision dispatches exactly one Antigravity run.
- Ordinary code commits, watcher status commits, report commits, old READY tasks and non-READY states do not dispatch.
- The dispatched agent receives the exact Versus-authored task and target SHA from GitHub.
- Local verification mode prevents unauthorized product source changes and reports defects back to Versus.
- Dirty worktree, wrong branch, divergence, offline/auth failure and missing target SHA fail closed with actionable status.
- Duplicate watcher instances cannot launch parallel agents.
- A REVIEW/BLOCKED report is confirmed from GitHub before the watcher returns to idle.
- Windows per-user startup, stop, status, logs and uninstall are documented and verified where possible.
- No secrets are added; no main merge, deployment or production action occurs.
- AI_REPORT.md contains exact environment, commands, outcomes, limitations and commit SHA.

### Out of scope

- Making Antigravity the primary architect or default source-code implementer.
- Autonomous merge, deployment, production changes or permission bypass.
- GitHub-hosted runners as a substitute for testing the owner's actual local hardware.
- Modifying Antigravity internals or relying on undocumented APIs.

---

## Backlog (not authorized until promoted to READY)

## VAI-002 — Enforce trusted Electron IPC sender and frame validation

**Status:** DONE  
**Branch:** `work/agent-coordination-and-oauth-hardening`  
**Executor:** `ANTIGRAVITY_LOCAL_VERIFY`  
**Dispatch:** `MANUAL_BOOTSTRAP`  
**Target SHA:** `8242b4370f76b465bbbb5787a73bdfd8f38a3415`  
**Technical owner:** Versus  
**Priority:** P0 — desktop security boundary

### Implementation by Versus

- Added `apps/desktop/src/main/ipcSecurity.ts` with a shared fail-closed IPC sender/frame check.
- Routed all 33 `ipcMain.handle` registrations in `ipcHandlers.ts` through one guarded registration function.
- Require a live application window, the exact owning `webContents`, and its main frame.
- In development, require the configured renderer origin and pathname. In packaged builds, require the exact built `renderer/index.html` file.
- Publish `mainWindow` before loading the renderer so its first legitimate IPC calls are not rejected; clear and destroy the window if loading fails.
- Added isolated tests for valid development/packaged URLs, unexpected origins/paths/files, subframes, destroyed windows and mismatched senders.

### Local verification

Run from `apps/desktop`:

1. `npm run test:ipc-security`
2. `npm run typecheck`

If the typecheck reports unresolved `@versus/proto-ts` declarations, first run `npm run build` in `packages/proto-ts`, then repeat the desktop typecheck. Report exact commands, exit codes, toolchain versions and tested HEAD. Do not modify product source during this verification task.

### Acceptance criteria

- All 33 IPC invoke handlers are guarded through the shared validator.
- Calls from a different WebContents, a subframe, a destroyed window, an unexpected development URL or a non-bundled packaged file are rejected.
- The legitimate renderer can invoke IPC during initial page startup.
- `npm run test:ipc-security` passes.
- Desktop typecheck passes, or any remaining unrelated failure is reproduced with exact diagnostics.
- No renderer API contracts, permissions or production settings are weakened.
- Report results against the exact Target SHA and set this task to REVIEW or BLOCKED.

### Out of scope

- Broad IPC payload redesign.
- Renderer API changes.
- Main merge, deployment, production changes or permission bypass.
- **VAI-003:** Review public Gateway TLS configuration and remove legacy IP/certificate pinning only with a verified hostname/certificate migration path.
- **VAI-004:** Establish fast CI checks for Go Gateway, Go Local Agent, Desktop and Python AI Core without triggering expensive end-to-end tests on every documentation-only change.
- **VAI-005:** Review release signing and update publisher verification.


## VAI-007 — Make Antigravity headless dispatch reliable and least-privilege

**Status:** BLOCKED  
**Branch:** `work/agent-coordination-and-oauth-hardening`  
**Executor:** `ANTIGRAVITY_LOCAL_IMPLEMENTATION`  
**Dispatch:** `MANUAL_BOOTSTRAP`  
**Target SHA:** `bb4cc1e98eb9947ec62f6faff84a856f616d1413`  
**Technical owner:** Versus  
**Priority:** P0 — unattended execution blocker

### Context

VAI-006's watcher and its controlled mock-dispatch tests are present, but all three real `agy -p` smoke tests timed out before the first turn (`num_turns: 0`). Therefore the real Watcher → Antigravity → GitHub loop is not verified. The current dispatcher also invokes `agy -p` with `--mode accept-edits`, while the task protocol says ordinary local verification must not modify product source. The report's final commit field is still `pending-commit`, and the latest branch commit is `bb4cc1e`; reconcile evidence and status accurately.

### Scope

- On the actual Windows workstation, diagnose why `agy -p` fails during session initialization. Capture sanitized CLI version, exact command, exit code, timeout, relevant logs and whether interactive Antigravity is available.
- Consult the installed CLI's own `agy --help` and supported documentation. Do not invent flags or bypass approval controls.
- Establish a supported non-interactive invocation that can complete a harmless bounded prompt. If none exists, document the blocker and keep unattended dispatch explicitly disabled/blocked rather than claiming it works.
- Review the dispatch permission mode. Local VERIFY tasks must not receive broad edit permissions. Use a verified read-only/review mode if the CLI supports one; otherwise fail closed and require explicit manual approval for any edit-capable mode.
- Add focused tests for the selected mode, timeout handling, nonzero agent exit, and the rule that a failed headless smoke test cannot be reported as a successful dispatch.
- Verify the actual end-to-end path only if the real CLI smoke test succeeds: a controlled READY task, one Antigravity run, a fresh GitHub report/status commit tied to the requested Target SHA, then return to idle.
- Reconcile AI_REPORT.md final HEAD, task status and actual Watcher PID/status using fresh evidence. Never copy stale PIDs.

### Acceptance criteria

- A real harmless `agy -p` invocation completes within a bounded timeout and returns the expected output, OR the task is BLOCKED with reproducible evidence and unattended agent dispatch is safely disabled.
- No `--dangerously-skip-permissions` or undocumented flags.
- LOCAL_VERIFY dispatch cannot silently run in broad `accept-edits` mode.
- Failed agent startup/timeout is not counted as a successful dispatch or completion.
- Any completion requires a new remote report/status commit and REVIEW/BLOCKED state tied to the requested Target SHA.
- AI_REPORT.md contains the exact final commit SHA and current runtime evidence.
- Commit and push only to this branch; leave main and PR merge state unchanged.

### Out of scope

- Product feature implementation.
- Main merge, deployment, production changes, permission bypass, or credential changes.
