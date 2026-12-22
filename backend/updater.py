"""Git-based update checker and installer for H Docker."""

from __future__ import annotations
import asyncio
import os
import signal
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

@dataclass
class UpdateStatus:
    """Current state of update operation."""
    state: str  # idle, checking, available, downloading, installing, complete, failed
    current_commit: str
    latest_commit: str
    update_available: bool
    changelog: list[dict[str, str]]
    error: str | None
    progress: int  # 0-100

class UpdateManager:
    """Manages git-based updates for H Docker."""

    def __init__(self, repo_path: Path | str = Path.cwd()) -> None:
        self.repo_path = Path(repo_path)
        self._status = UpdateStatus(
            state="idle",
            current_commit="",
            latest_commit="",
            update_available=False,
            changelog=[],
            error=None,
            progress=0,
        )
        self._is_docker = Path("/.dockerenv").exists()
        self._update_task: asyncio.Task[None] | None = None
        
        # Validate git remote origin matches expected repository
        self._expected_origin = os.getenv(
            "UPDATE_REPO_URL", 
            "https://github.com/HosamSheboun/H-Docker.git"
        )
        self._validate_remote_origin()

    def _validate_remote_origin(self) -> None:
        """Ensure origin remote matches expected repository URL."""
        if not self._is_git_repo():
            return
        
        try:
            result = self._run_git("remote", "get-url", "origin", check=False)
            if result.returncode != 0:
                return
            
            actual_origin = result.stdout.strip()
            
            # Normalize URLs for comparison (handle .git suffix, trailing slashes)
            actual = actual_origin.rstrip('/').rstrip('.git')
            expected = self._expected_origin.rstrip('/').rstrip('.git')
            
            if actual != expected:
                print(
                    f"[UpdateManager] Warning: Git remote origin mismatch. "
                    f"Expected: {expected}, Got: {actual}. "
                    f"Set UPDATE_REPO_URL env var if intentional."
                )
        except RuntimeError as exc:
            # Log warning but don't block app startup
            print(f"[UpdateManager] Warning: {exc}")

    def _run_git(self, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
        """Execute git command and return result."""
        try:
            result = subprocess.run(
                ["git", *args],
                cwd=self.repo_path,
                capture_output=True,
                text=True,
                check=check,
                timeout=30,
            )
            return result
        except subprocess.CalledProcessError as exc:
            raise RuntimeError(f"Git command failed: {exc.stderr.strip()}") from exc
        except FileNotFoundError as exc:
            raise RuntimeError("Git is not installed or not in PATH") from exc
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError("Git command timed out") from exc

    def _is_git_repo(self) -> bool:
        """Check if current directory is a git repository."""
        try:
            self._run_git("rev-parse", "--git-dir")
            return True
        except RuntimeError:
            return False

    def _get_current_commit(self) -> str:
        """Get current HEAD commit hash."""
        result = self._run_git("rev-parse", "HEAD")
        return result.stdout.strip()

    def _get_remote_commit(self, branch: str = "main") -> str:
        """Get latest remote commit hash."""
        # Fetch latest changes without merging
        self._run_git("fetch", "origin", branch)
        result = self._run_git("rev-parse", f"origin/{branch}")
        return result.stdout.strip()

    def _get_changelog(self, from_commit: str, to_commit: str) -> list[dict[str, str]]:
        """Get list of commits between two refs."""
        try:
            result = self._run_git(
                "log",
                f"{from_commit}..{to_commit}",
                "--pretty=format:%H|%an|%ar|%s",
                "--no-merges",
            )
            if not result.stdout.strip():
                return []

            changelog = []
            for line in result.stdout.strip().split("\n"):
                parts = line.split("|", 3)
                if len(parts) == 4:
                    changelog.append({
                        "hash": parts[0][:7],
                        "author": parts[1],
                        "time": parts[2],
                        "message": parts[3],
                    })
            return changelog
        except RuntimeError:
            return []

    def _has_uncommitted_changes(self) -> bool:
        """Check if there are uncommitted changes in working directory."""
        result = self._run_git("status", "--porcelain", check=False)
        return bool(result.stdout.strip())

    def _get_current_branch(self) -> str:
        """Get current branch name."""
        result = self._run_git("rev-parse", "--abbrev-ref", "HEAD")
        return result.stdout.strip()

    async def check_for_updates(self) -> dict[str, Any]:
        """Check if updates are available from remote."""
        self._status.state = "checking"
        self._status.progress = 10
        self._status.error = None

        try:
            if not self._is_git_repo():
                self._status.state = "failed"
                self._status.error = "Not a git repository"
                return self.get_status()

            self._status.progress = 30
            current = self._get_current_commit()
            self._status.current_commit = current[:7]

            # Get current branch (main or master)
            branch = self._get_current_branch()
            if branch == "HEAD":
                # Detached HEAD state, default to main
                branch = "main"

            self._status.progress = 60
            latest = self._get_remote_commit(branch)
            self._status.latest_commit = latest[:7]

            self._status.progress = 80
            if current != latest:
                self._status.update_available = True
                self._status.changelog = self._get_changelog(current, latest)
            else:
                self._status.update_available = False
                self._status.changelog = []

            self._status.state = "available" if self._status.update_available else "idle"
            self._status.progress = 100

        except RuntimeError as exc:
            self._status.state = "failed"
            self._status.error = str(exc)
            self._status.progress = 0

        return self.get_status()

    async def install_update(self) -> dict[str, Any]:
        """Pull latest changes and restart application."""
        if self._update_task and not self._update_task.done():
            return {"error": "Update already in progress"}

        # Set state before creating task to avoid race condition
        self._status.state = "downloading"
        self._status.progress = 0
        self._status.error = None
        
        self._update_task = asyncio.create_task(self._install_update_impl())
        return self.get_status()

    async def _install_update_impl(self) -> None:
        """Implementation of update installation."""
        start_time = time.time()
        from_commit = self._status.current_commit

        try:
            if not self._is_git_repo():
                raise RuntimeError("Not a git repository")

            # Check for uncommitted changes
            if self._has_uncommitted_changes():
                raise RuntimeError(
                    "Uncommitted changes detected. Please commit or stash changes before updating."
                )

            self._status.progress = 20

            # Get current branch
            branch = self._get_current_branch()
            if branch == "HEAD":
                branch = "main"

            # Pull latest changes
            self._status.state = "installing"
            self._status.progress = 40
            self._run_git("pull", "origin", branch)

            to_commit = self._get_current_commit()[:7]
            self._status.progress = 60

            # Check if requirements.txt changed
            requirements_changed = self._check_file_changed("requirements.txt")

            if self._is_docker:
                # Docker mode: trigger rebuild
                self._status.progress = 70
                await self._rebuild_docker()
                self._status.progress = 90
            else:
                # Bare metal mode: reinstall dependencies if needed
                if requirements_changed:
                    self._status.progress = 70
                    await self._reinstall_dependencies()
                    self._status.progress = 85

                # Restart application
                self._status.progress = 90
                await self._restart_application()

            self._status.state = "complete"
            self._status.progress = 100
            self._status.current_commit = to_commit
            
            # Record successful update to database
            duration = time.time() - start_time
            self._record_update(from_commit, to_commit, "complete", None, duration)

        except RuntimeError as exc:
            self._status.state = "failed"
            self._status.error = str(exc)
            self._status.progress = 0
            
            # Record failed update to database
            duration = time.time() - start_time
            self._record_update(from_commit, self._status.latest_commit, "failed", str(exc), duration)

    def _check_file_changed(self, filename: str) -> bool:
        """Check if file changed in last pull."""
        try:
            result = self._run_git("diff", "HEAD@{1}", "HEAD", "--name-only", check=False)
            return filename in result.stdout
        except RuntimeError:
            return False

    async def _rebuild_docker(self) -> None:
        """Rebuild and restart Docker container."""
        try:
            proc = await asyncio.create_subprocess_exec(
                "docker-compose", "up", "-d", "--build",
                cwd=self.repo_path,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            await proc.communicate()
            if proc.returncode != 0:
                raise RuntimeError("Docker rebuild failed")
        except FileNotFoundError as exc:
            raise RuntimeError("docker-compose not found in PATH") from exc

    async def _reinstall_dependencies(self) -> None:
        """Reinstall Python dependencies."""
        try:
            proc = await asyncio.create_subprocess_exec(
                sys.executable, "-m", "pip", "install", "-r", "requirements.txt",
                cwd=self.repo_path,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            await proc.communicate()
            if proc.returncode != 0:
                raise RuntimeError("Dependencies installation failed")
        except Exception as exc:
            raise RuntimeError(f"Failed to install dependencies: {exc}") from exc

    async def _restart_application(self) -> None:
        """Restart the application process gracefully."""
        # Schedule graceful shutdown after response is sent
        # Send SIGTERM to self - FastAPI will handle it gracefully
        # The service manager (systemd, supervisor, etc.) should restart it
        def restart_later():
            os.kill(os.getpid(), signal.SIGTERM)

        loop = asyncio.get_event_loop()
        loop.call_later(2.0, restart_later)

    def _record_update(
        self, 
        from_commit: str, 
        to_commit: str, 
        status: str, 
        error: str | None = None,
        duration: float = 0
    ) -> None:
        """Record update attempt to database."""
        try:
            # Import here to avoid circular dependency at module level
            from backend.alerts import AlertManager
            alert_mgr = AlertManager()
            
            with alert_mgr._db() as conn:
                conn.execute(
                    """
                    INSERT INTO updates 
                        (timestamp, from_commit, to_commit, status, error_message, duration_seconds)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        datetime.now(timezone.utc).isoformat(),
                        from_commit,
                        to_commit,
                        status,
                        error,
                        duration
                    )
                )
        except Exception as exc:
            # Don't fail the update if logging fails
            print(f"[UpdateManager] Warning: Failed to record update to database: {exc}")

    def get_status(self) -> dict[str, Any]:
        """Get current update status."""
        return {
            "state": self._status.state,
            "current_commit": self._status.current_commit,
            "latest_commit": self._status.latest_commit,
            "update_available": self._status.update_available,
            "changelog": self._status.changelog,
            "error": self._status.error,
            "progress": self._status.progress,
            "is_docker": self._is_docker,
        }

    def reset(self) -> None:
        """Reset update status to idle."""
        if self._update_task and not self._update_task.done():
            return  # Don't reset while update in progress

        self._status.state = "idle"
        self._status.error = None
        self._status.progress = 0
