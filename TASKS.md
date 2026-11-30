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

## Backlog (not authorized until promoted to READY)

- **VAI-002:** Audit IPC sender/frame validation and apply a consistent trusted-renderer guard.
- **VAI-003:** Review public Gateway TLS configuration and remove legacy IP/certificate pinning only with a verified hostname/certificate migration path.
- **VAI-004:** Establish fast CI checks for Go Gateway, Go Local Agent, Desktop and Python AI Core without triggering expensive end-to-end tests on every documentation-only change.
- **VAI-005:** Review release signing and update publisher verification.
