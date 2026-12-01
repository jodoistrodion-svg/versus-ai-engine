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

## VAI-009 — Verify Electron desktop runtime startup on Windows

**Status:** BLOCKED  
**Branch:** `work/agent-coordination-and-oauth-hardening`  
**Executor:** `ANTIGRAVITY_LOCAL_VERIFY`  
**Dispatch:** `MANUAL_BOOTSTRAP`  
**Target SHA:** `8fe004eabbb29b1155791c8793eec0bf19a19be9`  
**Technical owner:** Versus  
**Priority:** P0 — first real desktop runtime gate

### Context

VAI-008 restored the local `@versus/proto-ts` dependency and Antigravity reported a successful Desktop production build on Windows 11. Compilation does not prove Electron can start, load the renderer, launch the bundled/local agent, or shut down cleanly. The Desktop package already exposes `npm run test:electron-smoke`, which launches the built Electron main process with `--smoke-test` and performs renderer/API, security, local-agent health, system-specs, RAG-idle, CSP, asset and UI checks.

### Authorized local verification

1. Confirm the exact branch, clean worktree and Target SHA. Do not overwrite local changes. Read `AGENTS.md`, `TASKS.md` and `AI_REPORT.md`.
2. From `apps/desktop`, confirm the installed dependency remains resolvable with `npm ls @versus/proto-ts`; do not reinstall unless the local package is missing.
3. Run `npm run test:electron-smoke` against the already-built output. Capture the complete sanitized output, exit code, elapsed time, and whether the local-agent child process starts and is cleaned up.
4. If the smoke test passes, run `npm run dev` and verify on the actual Windows desktop:
   - Electron opens a visible Versus AI window without a blank renderer or startup crash.
   - The renderer loads and the primary chat/workspace UI is interactive.
   - The Local Agent starts and the app reports a healthy local runtime.
   - Closing the window/application terminates the Local Agent and does not leave orphaned Versus processes.
5. Record screenshots only if they add useful evidence and contain no personal data or secrets. Redact local paths/usernames if included in logs.
6. Do not start OAuth, alter credentials, change Gateway configuration, send provider requests, or use production accounts in this task. Those are separate integration steps.
7. Do not edit product source, package manifests, lockfiles, generated files or build configuration. If a defect occurs, stop and report exact reproduction steps and logs for Versus to fix.
8. Update `AI_REPORT.md` with the exact tested SHA, Windows/toolchain versions, commands, exit codes, observed window/runtime behavior, Local Agent lifecycle and all PASS/FAIL/NOT RUN results. Update VAI-009 to REVIEW or BLOCKED and commit only `AI_REPORT.md` and `TASKS.md` to this branch.

### Acceptance criteria

- The built Electron smoke test exits 0 and emits its `SMOKE_TEST_PASS` event.
- The visible development app opens and renders the primary UI without a fatal startup/renderer error.
- Local Agent startup and clean shutdown are observed, not inferred from build success.
- No orphaned app/agent process remains after shutdown.
- No source or dependency files are modified during local verification.
- Evidence is tied to the exact Target SHA and recorded in `AI_REPORT.md`.
- Task ends in REVIEW or BLOCKED; only Versus may mark it DONE.

### Safety / out of scope

- No OAuth sign-in, Gateway auth exchange, external AI-provider call or production account use.
- No credential, environment, DNS, TLS, database or deployment changes.
- No packaging, installer signing, release or deployment.
- No main merge, force-push, source edits or permission bypass.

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
