"""Focused unit & controlled end-to-end tests for VersusAI Local GitHub Watcher."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import versus_watcher as vw  # noqa: E402

SAMPLE_TASKS = """# Queue

## VAI-001 — Old reviewed task
**Status:** REVIEW
**Branch:** `work/agent-coordination-and-oauth-hardening`
**Executor:** `ANTIGRAVITY_LOCAL_VERIFY`
**Target SHA:** `abcdef1`

## VAI-006 — Bootstrap task
**Status:** READY
**Branch:** `work/agent-coordination-and-oauth-hardening`
**Executor:** `ANTIGRAVITY_LOCAL_IMPLEMENTATION`
**Dispatch:** `MANUAL_BOOTSTRAP`
**Target SHA:** `abcdef1`

## VAI-007 — Real verify task
**Status:** READY
**Branch:** `work/agent-coordination-and-oauth-hardening`
**Executor:** `ANTIGRAVITY_LOCAL_VERIFY`
**Target SHA:** `abcdef1`

Verify OAuth desktop behavior.
"""


class WatcherUnitTests(unittest.TestCase):
    def test_parse_and_eligibility_filters(self) -> None:
        tasks = vw.parse_tasks_md(SAMPLE_TASKS)
        self.assertEqual([t.task_id for t in tasks], ["VAI-001", "VAI-006", "VAI-007"])

        dispatched: dict[str, dict] = {}
        self.assertEqual(vw.is_dispatchable(tasks[0], dispatched)[0], False)  # REVIEW
        self.assertEqual(vw.is_dispatchable(tasks[1], dispatched)[0], False)  # MANUAL_BOOTSTRAP
        self.assertEqual(vw.is_dispatchable(tasks[2], dispatched), (True, "eligible"))

        key = f"{tasks[2].task_id}:{tasks[2].revision}:{tasks[2].retry_token}"
        dispatched[key] = {"status": "dispatched"}
        self.assertEqual(vw.is_dispatchable(tasks[2], dispatched)[0], False)  # deduped

    def test_missing_target_sha_and_wrong_branch_fail_closed(self) -> None:
        bad_tasks = vw.parse_tasks_md(
            "## VAI-008 — No SHA\n**Status:** READY\n**Branch:** `main`\n**Executor:** `ANTIGRAVITY_LOCAL_VERIFY`\n"
        )
        ok, reason = vw.is_dispatchable(bad_tasks[0], {})
        self.assertFalse(ok)
        self.assertIn("branch", reason)

    def test_secret_redaction(self) -> None:
        raw = "leaked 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 and ghp_1234567890abcdefghij1234"
        red = vw.redact_secrets(raw)
        self.assertNotIn("GOCSPX-", red)
        self.assertNotIn("ghp_", red)
        self.assertIn("[REDACTED]", red)

    def test_controlled_full_dispatch_cycle_and_dirty_fail_closed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            bare = tmp_path / "remote.git"
            work = tmp_path / "jodoistrodion-svg" / "versus-ai-engine"
            state_dir = tmp_path / "state"
            bare.mkdir(parents=True)
            work.parent.mkdir(parents=True)

            subprocess.run(["git", "init", "--bare", str(bare)], check=True, capture_output=True)
            subprocess.run(["git", "clone", str(bare), str(work)], check=True, capture_output=True)
            subprocess.run(["git", "-C", str(work), "config", "user.name", "Test"], check=True)
            subprocess.run(["git", "-C", str(work), "config", "user.email", "test@example.com"], check=True)
            subprocess.run(
                ["git", "-C", str(work), "checkout", "-b", vw.EXPECTED_BRANCH],
                check=True,
                capture_output=True,
            )

            # Create initial commit (target SHA)
            (work / "README.md").write_text("base\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(work), "add", "README.md"], check=True)
            subprocess.run(["git", "-C", str(work), "commit", "-m", "init"], check=True, capture_output=True)
            target_sha = subprocess.check_output(
                ["git", "-C", str(work), "rev-parse", "--short", "HEAD"], text=True
            ).strip()

            # Publish READY VAI-099 task
            (work / "TASKS.md").write_text(
                f"## VAI-099 — Controlled test\n"
                f"**Status:** READY\n"
                f"**Branch:** `{vw.EXPECTED_BRANCH}`\n"
                f"**Executor:** `ANTIGRAVITY_LOCAL_VERIFY`\n"
                f"**Target SHA:** `{target_sha}`\n",
                encoding="utf-8",
            )
            (work / "AI_REPORT.md").write_text("pending\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(work), "add", "TASKS.md", "AI_REPORT.md"], check=True)
            subprocess.run(["git", "-C", str(work), "commit", "-m", "publish VAI-099"], check=True, capture_output=True)
            subprocess.run(
                ["git", "-C", str(work), "push", "-u", "origin", vw.EXPECTED_BRANCH],
                check=True,
                capture_output=True,
            )

            # Set origin URL to include repo slug while pointing to local bare repo via git -c or file URL?
            # Verify via a wrapper or temporarily patch EXPECTED_REPO_SLUG for local bare test
            orig_slug = vw.EXPECTED_REPO_SLUG
            vw.EXPECTED_REPO_SLUG = "remote.git"
            try:
                logger = vw.WatcherLogger(state_dir)

                # 1. Dry-run detects VAI-099 without launching
                ok_dry, msg_dry = vw.poll_once(work, state_dir, logger, dry_run=True)
                self.assertTrue(ok_dry)
                self.assertIn("DRY-RUN WOULD DISPATCH VAI-099", msg_dry)

                # 1b. Default poll_once must fail closed when headless dispatch is disabled
                ok_dis, msg_dis = vw.poll_once(work, state_dir, logger, dry_run=False)
                self.assertFalse(ok_dis)
                self.assertIn("headless_dispatch_disabled", msg_dis)

                # 1c. LOCAL_VERIFY must refuse silent accept-edits unless allow_edit_dispatch=True
                ok_perm, msg_perm = vw.poll_once(
                    work, state_dir, logger, dry_run=False, allow_headless_dispatch=True, allow_edit_dispatch=False
                )
                self.assertFalse(ok_perm)
                self.assertIn("blocked_permission_mode", msg_perm)

                # 1d. Non-zero agent exit (124 timeout / 1 failure) must NOT be treated as success
                fail_cmd = tmp_path / "fail_agy.cmd"
                fail_cmd.write_text("@echo off\r\nexit /b 124\r\n", encoding="utf-8")
                ok_fail, msg_fail = vw.poll_once(
                    work, state_dir, logger, dry_run=False, agy_exe=str(fail_cmd),
                    allow_headless_dispatch=True, allow_edit_dispatch=True,
                )
                self.assertFalse(ok_fail)
                self.assertIn("agent_failed", msg_fail)

                # Reset state & TASKS.md back to READY for controlled success test
                (state_dir / "state.json").unlink(missing_ok=True)
                t_reset = (work / "TASKS.md").read_text(encoding="utf-8").replace("**Status:** IN PROGRESS", "**Status:** READY")
                (work / "TASKS.md").write_text(t_reset, encoding="utf-8")
                subprocess.run(["git", "-C", str(work), "add", "TASKS.md"], check=True)
                subprocess.run(["git", "-C", str(work), "commit", "-m", "reset VAI-099"], check=True, capture_output=True)
                subprocess.run(["git", "-C", str(work), "push", "origin", vw.EXPECTED_BRANCH], check=True, capture_output=True)

                # 2. Controlled mock agy script that verifies no --dangerously-skip-permissions,
                # updates AI_REPORT.md (referencing Target SHA) + TASKS.md -> REVIEW, and pushes.
                count_file = tmp_path / "dispatch_count.txt"
                mock_cmd = tmp_path / "mock_agy.cmd"
                mock_py = tmp_path / "mock_agy.py"
                mock_py.write_text(
                    f"""import pathlib, subprocess, sys
assert "--dangerously-skip-permissions" not in sys.argv
cf = pathlib.Path(r"{count_file}")
n = int(cf.read_text()) + 1 if cf.exists() else 1
cf.write_text(str(n))
repo = pathlib.Path(r"{work}")
t = (repo / "TASKS.md").read_text(encoding="utf-8").replace("**Status:** IN PROGRESS", "**Status:** REVIEW")
(repo / "TASKS.md").write_text(t, encoding="utf-8")
(repo / "AI_REPORT.md").write_text("VAI-099 PASS target={target_sha}\\n", encoding="utf-8")
subprocess.run(["git", "-C", str(repo), "add", "TASKS.md", "AI_REPORT.md"], check=True)
subprocess.run(["git", "-C", str(repo), "commit", "-m", "report VAI-099"], check=True)
subprocess.run(["git", "-C", str(repo), "push", "origin", "{vw.EXPECTED_BRANCH}"], check=True)
print("MOCK_AGY_DONE")
""",
                    encoding="utf-8",
                )
                mock_cmd.write_text(f'@echo off\r\n"{sys.executable}" "{mock_py}" %*\r\n', encoding="utf-8")

                ok_run, msg_run = vw.poll_once(
                    work, state_dir, logger, dry_run=False, agy_exe=str(mock_cmd),
                    allow_headless_dispatch=True, allow_edit_dispatch=True,
                )
                self.assertTrue(ok_run, msg_run)
                self.assertIn("confirmed VAI-099 -> REVIEW", msg_run)
                self.assertEqual(count_file.read_text(), "1")

                # 3. Second poll_once must stay idle and NOT re-dispatch
                ok_idle, msg_idle = vw.poll_once(work, state_dir, logger, dry_run=False, agy_exe=str(mock_cmd))
                self.assertTrue(ok_idle)
                self.assertIn("idle", msg_idle)
                self.assertEqual(count_file.read_text(), "1")

                # 4. Dirty worktree must fail closed
                (work / "dirty.txt").write_text("uncommitted", encoding="utf-8")
                ok_dirty, msg_dirty = vw.poll_once(work, state_dir, logger, dry_run=False, agy_exe=str(mock_cmd))
                self.assertFalse(ok_dirty)
                self.assertIn("dirty worktree", msg_dirty)
                self.assertTrue((work / "dirty.txt").exists())
            finally:
                vw.EXPECTED_REPO_SLUG = orig_slug


if __name__ == "__main__":
    unittest.main(verbosity=2)
