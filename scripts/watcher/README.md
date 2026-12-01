# VersusAI Local GitHub Watcher (`VAI-006`)

Windows per-user background watcher bridging Versus (GitHub) → Antigravity (`agy -p`) → GitHub (`AI_REPORT.md` + `TASKS.md`).

## Commands

Run from repository root or via PowerShell:

```powershell
powershell -ExecutionPolicy Bypass -File scripts/watcher/versus-watcher.ps1 install
powershell -ExecutionPolicy Bypass -File scripts/watcher/versus-watcher.ps1 start
powershell -ExecutionPolicy Bypass -File scripts/watcher/versus-watcher.ps1 status
powershell -ExecutionPolicy Bypass -File scripts/watcher/versus-watcher.ps1 logs
powershell -ExecutionPolicy Bypass -File scripts/watcher/versus-watcher.ps1 dry-run
powershell -ExecutionPolicy Bypass -File scripts/watcher/versus-watcher.ps1 stop
powershell -ExecutionPolicy Bypass -File scripts/watcher/versus-watcher.ps1 uninstall
```

## Runtime State & Safety

- State, lockfile (`watcher.lock`), and logs (`watcher.log`, `runs/*.log`) are stored outside the repository in `%LOCALAPPDATA%\VersusAI\watcher\`.
- Polls only `jodoistrodion-svg/versus-ai-engine` branch `work/agent-coordination-and-oauth-hardening`.
- Dispatches only `Status: READY` tasks with `Executor: ANTIGRAVITY_LOCAL_VERIFY` (or `ANTIGRAVITY_LOCAL_IMPLEMENTATION` without `Dispatch: MANUAL_BOOTSTRAP`) and a valid `Target SHA` present on `origin/work/agent-coordination-and-oauth-hardening`.
- Fails closed on dirty worktree, wrong branch, divergence, missing Target SHA, or network/auth errors.
- Uses `agy -p ... --mode accept-edits` (never `--dangerously-skip-permissions`).
