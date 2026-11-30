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

## Current task

Task `VAI-006` is the READY task in `TASKS.md`: implement a local Windows GitHub watcher that polls the assigned branch and launches Antigravity CLI headlessly only for a newly published READY task.

Follow the full VAI-006 specification in `TASKS.md`. Confirm the official CLI/headless mode and installed version before coding. Never use `--dangerously-skip-permissions`. The watcher must fail closed on dirty worktrees, wrong branches, stale/duplicate triggers, network/auth errors, and must never merge, deploy, or touch `main`.

VAI-001 remains in REVIEW pending technical-lead acceptance. Do not silently mark it DONE or broaden VAI-006 to fix its separate desktop package-resolution failure.
