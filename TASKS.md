# VersusAI Agent Task Queue

This file is the shared work queue. The technical lead creates and prioritizes tasks. Antigravity executes only one task marked **READY** at a time.

## Status definitions

- **READY** — authorized to execute now.
- **IN PROGRESS** — executor has started; do not duplicate the work.
- **REVIEW** — implementation and report are ready for technical-lead review.
- **BLOCKED** — execution stopped with a concrete blocker.
- **DONE** — accepted by the technical lead.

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


## VAI-006 — Build a local GitHub task watcher for Antigravity

**Status:** READY  
**Branch:** `work/agent-coordination-and-oauth-hardening`  
**Owner:** Antigravity (local implementation); Versus (architecture and review)  
**Priority:** P1 — agent workflow automation

### Goal

Implement a persistent, low-risk watcher on the owner's Windows workstation. It polls the assigned GitHub working branch and automatically launches Antigravity CLI for a newly published task when, and only when, that task is explicitly marked `READY` in the remote `TASKS.md`. This removes the need for the owner to manually copy each new Versus prompt into Antigravity.

### Required discovery before implementation

- Confirm the installed Antigravity CLI executable and version (`agy --version` / `agy --help` as supported).
- Confirm the documented headless invocation works locally: `agy -p "<prompt>" --output-format json`. Do not assume the CLI exists or that the app's interactive UI can be driven.
- Confirm Windows startup/background mechanism available on this machine. Prefer a per-user Windows Task Scheduler logon task over a Windows service.
- If the CLI/headless mode or safe background launch is unavailable, do not fake a daemon. Report the exact blocker and propose the smallest supported alternative.

### Watcher behavior

- Watch only this repository and the configured branch: `work/agent-coordination-and-oauth-hardening`. Never watch or execute tasks from `main`.
- Poll the remote branch (reasonable default: 30–60 seconds) using the existing Git remote credential helper. Do not embed, print, store in source, or request a GitHub token.
- Read the remote `TASKS.md`; launch only one task whose status changed to `READY` in a newly observed remote commit. The task must have a stable ID and explicit scope/acceptance criteria.
- Before launch, verify the local checkout is on the configured branch and has a clean worktree. Fast-forward from origin only when safe. If dirty, on another branch, diverged, or conflicted, stop and log a clear blocked state; never stash, reset, clean, force checkout, or overwrite user work.
- Acquire an exclusive process lock so two watcher instances or duplicate polls cannot launch parallel agents.
- Mark the task `IN PROGRESS` in the shared queue before execution, using a focused commit on the same branch. If that cannot be done safely, do not launch.
- Launch Antigravity headlessly with a prompt directing it to read `AGENTS.md`, `GEMINI.md`, `TASKS.md`, and `AI_REPORT.md`, then execute only the selected READY task under the existing protocol.
- Never use `--dangerously-skip-permissions`. Use the narrowest supported Antigravity permission mode and scoped allow rules; actions needing unavailable approval must fail visibly rather than being silently treated as success.
- Capture exit code and structured output. Do not treat exit code 0 alone as task success: verify the remote branch contains a new report/commit and task status is `REVIEW` or `BLOCKED`.
- After one attempt for a task ID + READY revision, do not retry-loop. Wait for a new task revision or explicit manual retry/reset.
- When the agent reports `REVIEW` or `BLOCKED`, release the run lock and return to idle polling. Never merge PRs, deploy, change production, or mark tasks `DONE`.
- Provide explicit commands to install/start, stop, status, view logs, and uninstall the watcher. Install per-user autostart only after verifying the configuration and documenting it in the report.

### Reliability and security requirements

- Use a bounded network timeout, exponential backoff, and clear offline/authentication handling.
- Do not execute arbitrary shell text from TASKS.md. Treat it as task description only; Antigravity must follow repository agent policy and the task's explicit scope.
- Do not log tokens, credential-helper output, secrets, or private user data.
- Do not run multiple agents concurrently. Do not let the watcher consume its own `IN PROGRESS` / `REVIEW` commits as new READY work.
- Handle stale locks safely; never kill unrelated processes.
- Keep watcher code/config/logs out of the desktop app runtime and release artifacts unless explicitly justified.
- Keep implementation small, documented, and easy to disable. No broad refactors or unrelated fixes.

### Acceptance criteria

- A documented dry-run mode detects a new remote READY task without launching Antigravity.
- A controlled test proves one READY revision triggers exactly one headless Antigravity run.
- IN PROGRESS, REVIEW, BLOCKED, old READY revisions, and unrelated branch commits do not trigger a run.
- Dirty worktree / wrong branch / offline / auth failure all fail closed with actionable status.
- Duplicate watcher instances cannot start parallel runs.
- Agent completion is verified from GitHub state, not guessed from process output.
- Windows per-user startup, stop, status, logs, and uninstall procedures are documented and verified where possible.
- No secrets are added; no main merge or deployment occurs.
- Update `AI_REPORT.md` with exact commands, environment, results, limitations, and commit SHA; set VAI-006 to `REVIEW`.

### Out of scope

- Autonomous merge to main, deployment, production changes, credential creation, or permission bypass.
- A GitHub-hosted workflow that cannot access the owner's local checkout.
- Modifying Antigravity application internals or relying on undocumented private APIs.

## Backlog (not authorized until promoted to READY)

- **VAI-002:** Audit IPC sender/frame validation and apply a consistent trusted-renderer guard.
- **VAI-003:** Review public Gateway TLS configuration and remove legacy IP/certificate pinning only with a verified hostname/certificate migration path.
- **VAI-004:** Establish fast CI checks for Go Gateway, Go Local Agent, Desktop and Python AI Core without triggering expensive end-to-end tests on every documentation-only change.
- **VAI-005:** Review release signing and update publisher verification.
