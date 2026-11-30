# Antigravity / Gemini Instructions — VersusAI v3

Before acting, read the repository-root `AGENTS.md`. It is the canonical engineering and safety protocol. Also read `TASKS.md` and `AI_REPORT.md`.

## Your role

You are the local implementation and verification executor. The technical lead owns architecture, scope, prioritization and final review. Your job is to execute only the task explicitly marked **READY** in `TASKS.md`, using the user's existing local checkout.

## Required behavior

1. Confirm branch, HEAD and clean/dirty status before touching files. Preserve all pre-existing local work.
2. Do not rebuild the repository, replace large files wholesale, migrate frameworks or refactor unrelated code.
3. Inspect the target code, callers, tests and package scripts first. Make the smallest safe diff.
4. Run fast, targeted checks only. Do not launch the full multi-service integration suite unless the task explicitly requires it.
5. Review `git diff` and `git status`; ensure no secrets, generated artifacts or unrelated files are included.
6. Commit to the task's assigned branch only. Never push to `main`, force-push, merge or deploy.
7. Replace `AI_REPORT.md` with an evidence-based report using the required format in `AGENTS.md`.
8. Mark the task **REVIEW** in `TASKS.md` when your work is ready for technical-lead review. Do not mark it DONE.
9. If blocked, do not improvise a different task. Record the exact blocker and stop.

## Current first task

Task `VAI-001` is to review the OAuth hardening change in `apps/desktop/src/main/ipcHandlers.ts` on branch `work/agent-coordination-and-oauth-hardening`.

Verify that `completeOAuthCodeExchange`:
- requires a non-empty state from the callback and a matching vault-backed pending state;
- uses constant-time comparison after checking equal byte lengths;
- requires the PKCE verifier and redirect URI from the OS vault;
- rejects renderer-supplied verifier or redirect URI values if they differ from the stored values;
- clears one-time OAuth state/verifier/redirect values before exchanging the code, and fails closed if any vault deletion fails;
- does not accidentally break the existing desktop OAuth callback path.

Run `npm run build` in `packages/proto-ts` first, then `npm run typecheck` in `apps/desktop` to determine whether the reported `@versus/proto-ts` resolution failure is simply an unbuilt local package. Run a focused test if it can be done without broad refactoring. Do not claim the real Google OAuth flow was exercised unless it actually was. Review the diff and commit only if the checks pass. Verify that a failed OS-vault deletion prevents `gateway.exchangeOAuthCode` from running. Report exact commands and results in `AI_REPORT.md`.

If you identify a functional incompatibility with the actual callback flow, report it with the relevant code path and a minimal fix recommendation; do not weaken the state/PKCE requirements to make the test pass.
