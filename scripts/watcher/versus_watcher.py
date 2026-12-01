"""Local GitHub Watcher for VersusAI v3 (VAI-006).

Polls the assigned GitHub branch for newly published READY tasks addressed to
Antigravity local verification, validates local Git state fail-closed, marks
the task IN PROGRESS, dispatches headless `agy -p` with least-privilege flags,
verifies completion (REVIEW or BLOCKED) on GitHub, and returns to idle polling.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

EXPECTED_REPO_SLUG = "jodoistrodion-svg/versus-ai-engine"
EXPECTED_BRANCH = "work/agent-coordination-and-oauth-hardening"
ALLOWED_EXECUTORS = {"ANTIGRAVITY_LOCAL_VERIFY", "ANTIGRAVITY_LOCAL_IMPLEMENTATION"}
TASK_SCHEDULER_NAME = "VersusAI-LocalWatcher"

DEFAULT_POLL_INTERVAL_SEC = 45
MAX_BACKOFF_SEC = 300
GIT_TIMEOUT_SEC = 30
AGENT_TIMEOUT_SEC = 600

SECRET_PATTERNS = [
    re.compile(r"GOCSPX-[A-Za-z0-9_-]+"),
    re.compile(r"AIza[0-9A-Za-z_-]{35}"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9_]{20,}"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{20,}"),
    re.compile(r"\b\d{8,10}:[A-Za-z0-9_-]{35}\b"),
    re.compile(r"(?i)(token|secret|password|api_key)\s*[=:]\s*\S+"),
]


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def redact_secrets(text: str) -> str:
    result = text
    for pattern in SECRET_PATTERNS:
        result = pattern.sub("[REDACTED]", result)
    return result


def default_repo_dir() -> Path:
    return Path(__file__).resolve().parents[2]


def default_state_dir() -> Path:
    local_app_data = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(local_app_data) / "VersusAI" / "watcher"


@dataclass
class TaskEntry:
    task_id: str
    title: str
    status: str
    branch: str
    executor: str
    dispatch_mode: str
    target_sha: str
    retry_token: str
    revision: str
    raw_block: str


def _extract_field(block: str, label: str) -> str:
    m = re.search(rf"^\*\*{re.escape(label)}:\*\*\s*(.+)$", block, flags=re.MULTILINE)
    if not m:
        return ""
    return m.group(1).strip().strip("`").strip()


def parse_tasks_md(content: str) -> list[TaskEntry]:
    """Parse structured `## VAI-XXX — Title` sections from TASKS.md."""
    header_rx = re.compile(r"^##\s+(VAI-\d+)\s+[—-]\s+(.+)$", flags=re.MULTILINE)
    matches = list(header_rx.finditer(content))
    tasks: list[TaskEntry] = []

    for idx, match in enumerate(matches):
        start = match.start()
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(content)
        block = content[start:end].strip()
        # Ignore backlog bullet section if matched after ---
        task_id = match.group(1).strip()
        title = match.group(2).strip()
        status = _extract_field(block, "Status").upper()
        branch = _extract_field(block, "Branch")
        executor = _extract_field(block, "Executor").upper()
        dispatch_mode = _extract_field(block, "Dispatch").upper()
        target_sha = (
            _extract_field(block, "Target SHA")
            or _extract_field(block, "Commit")
            or _extract_field(block, "Target commit SHA")
        )
        retry_token = _extract_field(block, "Retry Token")

        # Normalize status line out of revision hash so READY -> IN PROGRESS -> REVIEW
        # status transitions by watcher/agent do not look like a new Versus revision.
        normalized = re.sub(
            r"^\*\*Status:\*\*.*$",
            "**Status:** <NORMALIZED>",
            block,
            flags=re.MULTILINE,
        )
        revision = hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:12]

        tasks.append(
            TaskEntry(
                task_id=task_id,
                title=title,
                status=status,
                branch=branch,
                executor=executor,
                dispatch_mode=dispatch_mode,
                target_sha=target_sha,
                retry_token=retry_token,
                revision=revision,
                raw_block=block,
            )
        )
    return tasks


def is_dispatchable(
    task: TaskEntry,
    dispatched_keys: dict[str, Any],
    expected_branch: str = EXPECTED_BRANCH,
) -> tuple[bool, str]:
    """Determine if a parsed task is eligible for unattended watcher dispatch."""
    if task.status != "READY":
        return False, f"status is {task.status or 'MISSING'}, not READY"
    if task.branch != expected_branch:
        return False, f"branch '{task.branch}' != '{expected_branch}'"
    if task.executor not in ALLOWED_EXECUTORS:
        return False, f"executor '{task.executor}' is not an allowed local executor"
    if "MANUAL_BOOTSTRAP" in task.dispatch_mode:
        return False, "dispatch mode is MANUAL_BOOTSTRAP"
    if not re.fullmatch(r"[0-9a-fA-F]{7,40}", task.target_sha or ""):
        return False, "missing or invalid Target SHA"

    dedup_key = f"{task.task_id}:{task.revision}:{task.retry_token}"
    if dedup_key in dispatched_keys:
        return False, f"already dispatched ({dedup_key})"
    return True, "eligible"


class WatcherLogger:
    def __init__(self, state_dir: Path) -> None:
        self.state_dir = state_dir
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.log_file = self.state_dir / "watcher.log"

    def log(self, level: str, message: str) -> None:
        line = f"[{utc_now()}] [{level}] {redact_secrets(message)}"
        with self.log_file.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
        if sys.stdout is not None:
            try:
                print(line, flush=True)
            except Exception:
                pass


def run_cmd(
    args: list[str],
    cwd: Path | None = None,
    timeout: int = GIT_TIMEOUT_SEC,
) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            args,
            cwd=str(cwd) if cwd else None,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(
            args=args,
            returncode=124,
            stdout="",
            stderr=f"Command timed out after {timeout}s",
        )


def _is_pid_watcher(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        proc = run_cmd(
            [
                "powershell",
                "-NoProfile",
                "-Command",
                f"(Get-CimInstance Win32_Process -Filter 'ProcessId = {pid}' -ErrorAction SilentlyContinue).CommandLine",
            ],
            timeout=10,
        )
        cmdline = (proc.stdout or "").strip()
        if not cmdline:
            return False
        return "versus_watcher.py" in cmdline
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def acquire_lock(state_dir: Path, logger: WatcherLogger) -> Path:
    state_dir.mkdir(parents=True, exist_ok=True)
    lock_path = state_dir / "watcher.lock"
    if lock_path.exists():
        try:
            data = json.loads(lock_path.read_text(encoding="utf-8"))
            existing_pid = int(data.get("pid", 0))
        except Exception:
            existing_pid = 0
        if existing_pid and _is_pid_watcher(existing_pid):
            raise RuntimeError(f"Another watcher instance is already running (PID {existing_pid})")
        logger.log("WARN", f"Removing stale lockfile for dead/unrelated PID {existing_pid}")
        lock_path.unlink(missing_ok=True)

    lock_payload = {
        "pid": os.getpid(),
        "created_at": utc_now(),
        "script": str(Path(__file__).resolve()),
    }
    lock_path.write_text(json.dumps(lock_payload, indent=2), encoding="utf-8")
    return lock_path


def release_lock(lock_path: Path | None) -> None:
    if lock_path and lock_path.exists():
        try:
            data = json.loads(lock_path.read_text(encoding="utf-8"))
            if int(data.get("pid", 0)) == os.getpid():
                lock_path.unlink(missing_ok=True)
        except Exception:
            lock_path.unlink(missing_ok=True)


def load_state(state_dir: Path) -> dict[str, Any]:
    state_path = state_dir / "state.json"
    if not state_path.exists():
        return {"dispatched": {}, "last_poll": None, "last_status": "idle", "last_error": None}
    try:
        return json.loads(state_path.read_text(encoding="utf-8"))
    except Exception:
        return {"dispatched": {}, "last_poll": None, "last_status": "idle", "last_error": "corrupt state.json reset"}


def save_state(state_dir: Path, state: dict[str, Any]) -> None:
    state_dir.mkdir(parents=True, exist_ok=True)
    tmp_path = state_dir / "state.json.tmp"
    tmp_path.write_text(json.dumps(state, indent=2), encoding="utf-8")
    tmp_path.replace(state_dir / "state.json")


def verify_git_ready(repo_dir: Path, branch: str = EXPECTED_BRANCH) -> tuple[bool, str]:
    """Fail-closed Git check: repo remote, branch, clean worktree, fast-forwardable."""
    remote = run_cmd(["git", "remote", "get-url", "origin"], cwd=repo_dir)
    if remote.returncode != 0 or EXPECTED_REPO_SLUG not in (remote.stdout or ""):
        return False, f"unexpected origin remote: {(remote.stdout or remote.stderr).strip()}"

    cur_branch = run_cmd(["git", "branch", "--show-current"], cwd=repo_dir)
    if cur_branch.returncode != 0 or cur_branch.stdout.strip() != branch:
        return False, f"current branch is '{cur_branch.stdout.strip()}', expected '{branch}'"

    dirty = run_cmd(["git", "status", "--porcelain"], cwd=repo_dir)
    if dirty.returncode != 0 or dirty.stdout.strip():
        return False, "dirty worktree detected; refusing to stash/reset/overwrite"

    fetch = run_cmd(["git", "fetch", "origin", branch], cwd=repo_dir, timeout=GIT_TIMEOUT_SEC)
    if fetch.returncode != 0:
        return False, f"git fetch failed: {fetch.stderr.strip()}"

    ancestor = run_cmd(
        ["git", "merge-base", "--is-ancestor", "HEAD", f"origin/{branch}"],
        cwd=repo_dir,
    )
    if ancestor.returncode != 0:
        return False, f"local HEAD diverged from origin/{branch}; manual resolution required"

    return True, "ok"


def sync_ff_only(repo_dir: Path, branch: str = EXPECTED_BRANCH) -> tuple[bool, str]:
    pull = run_cmd(["git", "pull", "--ff-only", "origin", branch], cwd=repo_dir, timeout=GIT_TIMEOUT_SEC)
    if pull.returncode != 0:
        return False, f"git pull --ff-only failed: {pull.stderr.strip()}"
    return True, "synced"


def verify_target_sha_on_remote(repo_dir: Path, target_sha: str, branch: str = EXPECTED_BRANCH) -> bool:
    check = run_cmd(
        ["git", "merge-base", "--is-ancestor", target_sha, f"origin/{branch}"],
        cwd=repo_dir,
    )
    return check.returncode == 0


def mark_task_in_progress(repo_dir: Path, task_id: str, branch: str = EXPECTED_BRANCH) -> tuple[bool, str]:
    tasks_path = repo_dir / "TASKS.md"
    content = tasks_path.read_text(encoding="utf-8")
    pattern = re.compile(
        rf"(^##\s+{re.escape(task_id)}\s+[—-].*?^\*\*Status:\*\*\s*)READY(\s*$)",
        flags=re.MULTILINE | re.DOTALL,
    )
    updated, count = pattern.subn(r"\1IN PROGRESS\2", content, count=1)
    if count != 1:
        return False, f"could not transition {task_id} from READY to IN PROGRESS"
    tasks_path.write_text(updated, encoding="utf-8")

    add_res = run_cmd(["git", "add", "TASKS.md"], cwd=repo_dir)
    if add_res.returncode != 0:
        return False, add_res.stderr.strip()

    commit_res = run_cmd(
        ["git", "commit", "-m", f"chore(watcher): mark {task_id} IN PROGRESS [skip-watcher]"],
        cwd=repo_dir,
    )
    if commit_res.returncode != 0:
        return False, commit_res.stderr.strip()

    push_res = run_cmd(["git", "push", "origin", branch], cwd=repo_dir, timeout=GIT_TIMEOUT_SEC)
    if push_res.returncode != 0:
        return False, push_res.stderr.strip()
    return True, "marked IN PROGRESS"


def build_agent_prompt(task: TaskEntry, branch: str) -> str:
    return (
        f"You are Antigravity executing authorized GitHub task {task.task_id} "
        f"(revision {task.revision}, target SHA {task.target_sha}) on branch `{branch}`.\n"
        "1. Read AGENTS.md, GEMINI.md, TASKS.md, and AI_REPORT.md in the repository root.\n"
        f"2. Verify you are on `{branch}` and that target commit `{task.target_sha}` is synced.\n"
        f"3. Execute ONLY task `{task.task_id}` according to its Scope and Acceptance criteria.\n"
        "4. If executor is ANTIGRAVITY_LOCAL_VERIFY, do NOT edit product source files; "
        "record reproducible evidence if a defect is found.\n"
        "5. Replace AI_REPORT.md with actual commands, PASS/FAIL/NOT RUN, OS/tool versions, and commit SHA.\n"
        f"6. Update `{task.task_id}` status in TASKS.md to REVIEW or BLOCKED (never DONE).\n"
        f"7. Commit and push only authorized report/status changes to `{branch}`. Never touch main or deploy.\n"
    )


def dispatch_antigravity(
    repo_dir: Path,
    state_dir: Path,
    task: TaskEntry,
    agy_exe: str = "agy",
    timeout_sec: int = AGENT_TIMEOUT_SEC,
    branch: str = EXPECTED_BRANCH,
    mode: str = "plan",
) -> tuple[int, Path]:
    runs_dir = state_dir / "runs"
    runs_dir.mkdir(parents=True, exist_ok=True)
    run_log = runs_dir / f"{task.task_id}_{task.revision}.log"

    prompt = build_agent_prompt(task, branch)
    cmd = [
        agy_exe,
        "-p",
        prompt,
        "--add-dir",
        str(repo_dir),
        "--mode",
        mode,
        "--print-timeout",
        f"{timeout_sec}s",
        "--output-format",
        "text",
    ]
    proc = run_cmd(cmd, cwd=repo_dir, timeout=timeout_sec + 30)
    combined = redact_secrets(
        f"EXIT_CODE={proc.returncode}\n--- STDOUT ---\n{proc.stdout}\n--- STDERR ---\n{proc.stderr}\n"
    )
    run_log.write_text(combined, encoding="utf-8")
    return proc.returncode, run_log


def confirm_completion_on_remote(
    repo_dir: Path,
    task_id: str,
    pre_dispatch_sha: str,
    target_sha: str = "",
    branch: str = EXPECTED_BRANCH,
) -> tuple[bool, str]:
    fetch = run_cmd(["git", "fetch", "origin", branch], cwd=repo_dir, timeout=GIT_TIMEOUT_SEC)
    if fetch.returncode != 0:
        return False, f"post-run git fetch failed: {fetch.stderr.strip()}"

    remote_head = run_cmd(["git", "rev-parse", f"origin/{branch}"], cwd=repo_dir).stdout.strip()
    if remote_head == pre_dispatch_sha:
        return False, "no new report/status commit pushed to remote branch"

    show_tasks = run_cmd(["git", "show", f"origin/{branch}:TASKS.md"], cwd=repo_dir)
    if show_tasks.returncode != 0:
        return False, "could not read remote TASKS.md"

    tasks = {t.task_id: t for t in parse_tasks_md(show_tasks.stdout)}
    t = tasks.get(task_id)
    if not t:
        return False, f"{task_id} missing from remote TASKS.md"
    if t.status not in {"REVIEW", "BLOCKED"}:
        return False, f"{task_id} remote status is {t.status}, expected REVIEW or BLOCKED"

    if target_sha:
        show_report = run_cmd(["git", "show", f"origin/{branch}:AI_REPORT.md"], cwd=repo_dir)
        if show_report.returncode != 0 or target_sha[:7].lower() not in show_report.stdout.lower():
            return False, f"remote AI_REPORT.md does not reference Target SHA {target_sha[:7]}"

    return True, f"confirmed {task_id} -> {t.status} at {remote_head[:7]}"


def poll_once(
    repo_dir: Path,
    state_dir: Path,
    logger: WatcherLogger,
    dry_run: bool = False,
    agy_exe: str = "agy",
    agent_timeout: int = AGENT_TIMEOUT_SEC,
    allow_headless_dispatch: bool = False,
    allow_edit_dispatch: bool = False,
) -> tuple[bool, str]:
    """Execute one watcher poll/dispatch cycle. Returns (ok, summary)."""
    state = load_state(state_dir)
    state["last_poll"] = utc_now()

    ok, reason = verify_git_ready(repo_dir, EXPECTED_BRANCH)
    if not ok:
        state["last_status"] = "blocked_preflight"
        state["last_error"] = reason
        save_state(state_dir, state)
        logger.log("WARN", f"Preflight fail-closed: {reason}")
        return False, reason

    # Read remote TASKS.md before pulling so we inspect the latest GitHub queue cleanly
    show_res = run_cmd(["git", "show", f"origin/{EXPECTED_BRANCH}:TASKS.md"], cwd=repo_dir)
    if show_res.returncode != 0:
        msg = f"failed to read origin/{EXPECTED_BRANCH}:TASKS.md"
        state["last_status"] = "error"
        state["last_error"] = msg
        save_state(state_dir, state)
        logger.log("ERROR", msg)
        return False, msg

    tasks = parse_tasks_md(show_res.stdout)
    dispatched = state.setdefault("dispatched", {})

    candidate: TaskEntry | None = None
    for t in tasks:
        eligible, _why = is_dispatchable(t, dispatched, EXPECTED_BRANCH)
        if eligible:
            if not verify_target_sha_on_remote(repo_dir, t.target_sha, EXPECTED_BRANCH):
                logger.log("WARN", f"{t.task_id}: Target SHA {t.target_sha} not found on origin/{EXPECTED_BRANCH}")
                continue
            candidate = t
            break

    if not candidate:
        state["last_status"] = "idle"
        state["last_error"] = None
        save_state(state_dir, state)
        return True, "idle (no eligible READY tasks)"

    dedup_key = f"{candidate.task_id}:{candidate.revision}:{candidate.retry_token}"
    if dry_run:
        msg = (
            f"DRY-RUN WOULD DISPATCH {candidate.task_id} "
            f"(rev={candidate.revision}, target_sha={candidate.target_sha}, executor={candidate.executor})"
        )
        logger.log("INFO", msg)
        return True, msg

    if not allow_headless_dispatch:
        msg = (
            f"headless_dispatch_disabled: {candidate.task_id} detected, "
            "but unattended agy -p dispatch is disabled until headless smoke test passes"
        )
        state["last_status"] = "blocked_headless_disabled"
        state["last_error"] = msg
        save_state(state_dir, state)
        logger.log("WARN", msg)
        return False, msg

    if candidate.executor == "ANTIGRAVITY_LOCAL_VERIFY" and not allow_edit_dispatch:
        msg = (
            f"blocked_permission_mode: {candidate.task_id} requires LOCAL_VERIFY, "
            "refusing unattended --mode accept-edits without explicit approval"
        )
        state["last_status"] = "blocked_permission_mode"
        state["last_error"] = msg
        save_state(state_dir, state)
        logger.log("WARN", msg)
        return False, msg

    dispatch_mode = "accept-edits" if allow_edit_dispatch else "plan"

    synced, sync_msg = sync_ff_only(repo_dir, EXPECTED_BRANCH)
    if not synced:
        state["last_status"] = "blocked_sync"
        state["last_error"] = sync_msg
        save_state(state_dir, state)
        logger.log("ERROR", sync_msg)
        return False, sync_msg

    marked, mark_msg = mark_task_in_progress(repo_dir, candidate.task_id, EXPECTED_BRANCH)
    if not marked:
        state["last_status"] = "error_mark_in_progress"
        state["last_error"] = mark_msg
        save_state(state_dir, state)
        logger.log("ERROR", mark_msg)
        return False, mark_msg

    pre_sha = run_cmd(["git", "rev-parse", "HEAD"], cwd=repo_dir).stdout.strip()
    dispatched[dedup_key] = {
        "task_id": candidate.task_id,
        "revision": candidate.revision,
        "target_sha": candidate.target_sha,
        "dispatched_at": utc_now(),
        "status": "dispatched",
    }
    state["last_status"] = f"running:{candidate.task_id}"
    state["last_error"] = None
    save_state(state_dir, state)

    logger.log("INFO", f"Dispatching {candidate.task_id} (rev={candidate.revision}, target={candidate.target_sha}, mode={dispatch_mode})")
    exit_code, run_log = dispatch_antigravity(
        repo_dir, state_dir, candidate, agy_exe=agy_exe, timeout_sec=agent_timeout, mode=dispatch_mode
    )
    logger.log("INFO", f"{candidate.task_id} agent exited with code {exit_code}; log={run_log}")

    if exit_code != 0:
        err_msg = f"agent_failed: {candidate.task_id} exited with code {exit_code} (log={run_log})"
        dispatched[dedup_key]["completed_at"] = utc_now()
        dispatched[dedup_key]["exit_code"] = exit_code
        dispatched[dedup_key]["status"] = "failed"
        state["last_status"] = "agent_failed"
        state["last_error"] = err_msg
        save_state(state_dir, state)
        logger.log("ERROR", err_msg)
        return False, err_msg

    confirmed, conf_msg = confirm_completion_on_remote(
        repo_dir, candidate.task_id, pre_sha, target_sha=candidate.target_sha, branch=EXPECTED_BRANCH
    )
    dispatched[dedup_key]["completed_at"] = utc_now()
    dispatched[dedup_key]["exit_code"] = exit_code
    dispatched[dedup_key]["remote_confirmation"] = conf_msg
    state["last_status"] = "idle" if confirmed else "awaiting_review_check"
    state["last_error"] = None if confirmed else conf_msg
    save_state(state_dir, state)

    if confirmed:
        sync_ff_only(repo_dir, EXPECTED_BRANCH)
        logger.log("INFO", f"Completion verified: {conf_msg}. Returning to idle.")
        return True, conf_msg

    logger.log("WARN", f"Post-run check incomplete: {conf_msg}")
    return False, conf_msg


def cmd_daemon(args: argparse.Namespace) -> int:
    repo_dir = Path(args.repo_dir).resolve()
    state_dir = Path(args.state_dir).resolve()
    logger = WatcherLogger(state_dir)
    lock_path = acquire_lock(state_dir, logger)
    backoff = args.interval
    logger.log("INFO", f"Watcher daemon started (PID {os.getpid()}) on {repo_dir} [{EXPECTED_BRANCH}]")
    try:
        while True:
            try:
                ok, summary = poll_once(
                    repo_dir,
                    state_dir,
                    logger,
                    dry_run=False,
                    agy_exe=args.agy,
                    agent_timeout=args.agent_timeout,
                    allow_headless_dispatch=args.enable_headless_dispatch,
                    allow_edit_dispatch=args.allow_edit_dispatch,
                )
            except Exception as exc:
                ok, summary = False, f"unexpected poll error: {exc}"
                logger.log("ERROR", summary)
            if ok:
                backoff = args.interval
                time.sleep(args.interval)
            else:
                logger.log("WARN", f"Backoff {backoff}s after: {summary}")
                time.sleep(backoff)
                backoff = min(backoff * 2, MAX_BACKOFF_SEC)
    except KeyboardInterrupt:
        logger.log("INFO", "Watcher daemon stopped via KeyboardInterrupt")
        return 0
    finally:
        release_lock(lock_path)


def _startup_vbs_path() -> Path:
    appdata = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
    return Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup" / f"{TASK_SCHEDULER_NAME}.vbs"


def cmd_install(args: argparse.Namespace) -> int:
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    runner = str(pythonw if pythonw.exists() else Path(sys.executable))
    script = str(Path(__file__).resolve())
    tr = f'"{runner}" "{script}" --interval {args.interval} daemon'
    res = run_cmd(
        ["schtasks", "/Create", "/TN", TASK_SCHEDULER_NAME, "/TR", tr, "/SC", "ONLOGON", "/RL", "LIMITED", "/F"],
        timeout=15,
    )
    if res.returncode == 0:
        print(res.stdout.strip())
        return 0
    # Fallback for non-elevated per-user logon autostart via Windows Startup folder
    vbs = _startup_vbs_path()
    vbs.parent.mkdir(parents=True, exist_ok=True)
    vbs_cmd = f'"{sys.executable}" "{script}" --interval {args.interval} daemon'
    vbs.write_text(
        f'Set WshShell = CreateObject("WScript.Shell")\r\nWshShell.Run "{vbs_cmd.replace(chr(34), chr(34)*2)}", 0, False\r\n',
        encoding="utf-8",
    )
    print(f"Installed per-user Windows logon startup script: {vbs}")
    return 0


def cmd_uninstall(_args: argparse.Namespace) -> int:
    cmd_stop(_args)
    res = run_cmd(["schtasks", "/Delete", "/TN", TASK_SCHEDULER_NAME, "/F"], timeout=15)
    vbs = _startup_vbs_path()
    if vbs.exists():
        vbs.unlink(missing_ok=True)
        print(f"Removed startup script: {vbs}")
    if res.returncode == 0:
        print(res.stdout.strip())
    return 0


def cmd_start(args: argparse.Namespace) -> int:
    state_dir = Path(args.state_dir).resolve()
    lock_path = state_dir / "watcher.lock"
    if lock_path.exists():
        try:
            pid = int(json.loads(lock_path.read_text(encoding="utf-8")).get("pid", 0))
            if _is_pid_watcher(pid):
                print(f"Watcher already running (PID {pid})")
                return 0
        except Exception:
            pass

    repo_dir = Path(args.repo_dir).resolve()
    script = str(Path(__file__).resolve())
    state_dir.mkdir(parents=True, exist_ok=True)
    boot_log = (state_dir / "daemon_boot.log").open("a", encoding="utf-8")
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) | getattr(
        subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200
    )
    proc = subprocess.Popen(
        [sys.executable, script, "--repo-dir", str(repo_dir), "--state-dir", str(state_dir), "--interval", str(args.interval), "daemon"],
        cwd=str(repo_dir),
        stdin=subprocess.DEVNULL,
        stdout=boot_log,
        stderr=boot_log,
        creationflags=creationflags,
    )
    time.sleep(2.0)
    if proc.poll() is not None:
        print(f"Watcher failed to stay running (exit={proc.returncode}); see {state_dir / 'daemon_boot.log'}")
        return 1
    print(f"Watcher started in background (PID {proc.pid})")
    return 0


def cmd_stop(args: argparse.Namespace) -> int:
    state_dir = Path(args.state_dir).resolve()
    lock_path = state_dir / "watcher.lock"
    if not lock_path.exists():
        print("Watcher is not running (no lockfile)")
        return 0
    data = json.loads(lock_path.read_text(encoding="utf-8"))
    pid = int(data.get("pid", 0))
    if not _is_pid_watcher(pid):
        lock_path.unlink(missing_ok=True)
        print(f"Removed stale lockfile (PID {pid} not a watcher)")
        return 0
    res = run_cmd(["taskkill", "/PID", str(pid), "/F"], timeout=10)
    lock_path.unlink(missing_ok=True)
    print(res.stdout.strip() or res.stderr.strip() or f"Stopped watcher PID {pid}")
    return res.returncode


def cmd_status(args: argparse.Namespace) -> int:
    state_dir = Path(args.state_dir).resolve()
    state = load_state(state_dir)
    lock_path = state_dir / "watcher.lock"
    pid = 0
    alive = False
    if lock_path.exists():
        try:
            pid = int(json.loads(lock_path.read_text(encoding="utf-8")).get("pid", 0))
            alive = _is_pid_watcher(pid)
        except Exception:
            pass
    sched = run_cmd(["schtasks", "/Query", "/TN", TASK_SCHEDULER_NAME], timeout=10)
    print(json.dumps({
        "running": alive,
        "pid": pid if alive else None,
        "scheduled_task_installed": sched.returncode == 0,
        "startup_vbs_installed": _startup_vbs_path().exists(),
        "state_dir": str(state_dir),
        "last_poll": state.get("last_poll"),
        "last_status": state.get("last_status"),
        "last_error": state.get("last_error"),
        "dispatched_count": len(state.get("dispatched", {})),
    }, indent=2))
    return 0


def cmd_logs(args: argparse.Namespace) -> int:
    log_path = Path(args.state_dir).resolve() / "watcher.log"
    if not log_path.exists():
        print("No watcher.log yet")
        return 0
    lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
    for line in lines[-args.lines:]:
        print(line)
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="VersusAI Local GitHub Watcher")
    p.add_argument("--repo-dir", default=str(default_repo_dir()))
    p.add_argument("--state-dir", default=str(default_state_dir()))
    p.add_argument("--interval", type=int, default=DEFAULT_POLL_INTERVAL_SEC)
    p.add_argument("--agy", default="agy")
    p.add_argument("--agent-timeout", type=int, default=AGENT_TIMEOUT_SEC)
    p.add_argument("--enable-headless-dispatch", action="store_true", default=False)
    p.add_argument("--allow-edit-dispatch", action="store_true", default=False)

    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("daemon")
    sub.add_parser("run-once")
    sub.add_parser("dry-run")
    sub.add_parser("install")
    sub.add_parser("uninstall")
    sub.add_parser("start")
    sub.add_parser("stop")
    sub.add_parser("status")
    lp = sub.add_parser("logs")
    lp.add_argument("--lines", type=int, default=40)
    return p


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    if args.command == "daemon":
        return cmd_daemon(args)
    if args.command in ("run-once", "dry-run"):
        repo_dir = Path(args.repo_dir).resolve()
        state_dir = Path(args.state_dir).resolve()
        logger = WatcherLogger(state_dir)
        lock_path = acquire_lock(state_dir, logger)
        try:
            ok, summary = poll_once(
                repo_dir,
                state_dir,
                logger,
                dry_run=(args.command == "dry-run"),
                agy_exe=args.agy,
                agent_timeout=args.agent_timeout,
                allow_headless_dispatch=args.enable_headless_dispatch,
                allow_edit_dispatch=args.allow_edit_dispatch,
            )
            print(summary)
            return 0 if ok else 1
        finally:
            release_lock(lock_path)
    if args.command == "install":
        return cmd_install(args)
    if args.command == "uninstall":
        return cmd_uninstall(args)
    if args.command == "start":
        return cmd_start(args)
    if args.command == "stop":
        return cmd_stop(args)
    if args.command == "status":
        return cmd_status(args)
    if args.command == "logs":
        return cmd_logs(args)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
