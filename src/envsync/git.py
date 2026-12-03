"""Git repository detection, remote URL normalization, and path checks."""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

# Matches SCP-like SSH remotes such as `git@github.com:acme/webapp.git`
# or `github.com:org/team/webapp.git`.
_SCP_REMOTE_RE = re.compile(r"^(?:[^@/\s]+@)?[^:/\s]+:(?P<path>.+)$")


class GitError(RuntimeError):
    """Raised when git metadata or file paths cannot be resolved."""


@dataclass(frozen=True)
class RepoContext:
    root: Path
    key: str
    in_git_repo: bool


def _run_git(
    args: list[str], cwd: Path | None = None
) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            ["git", *args],
            cwd=cwd,
            capture_output=True,
            text=True,
            check=False,
        )
    except FileNotFoundError as exc:
        raise GitError("`git` executable not found on PATH.") from exc


def get_repo_root(cwd: Path | None = None) -> Path:
    """Locate the repository top-level directory (including worktrees)."""
    result = _run_git(["rev-parse", "--show-toplevel"], cwd=cwd)
    if result.returncode != 0:
        msg = result.stderr.strip() or "Not inside a git repository."
        raise GitError(msg)
    return Path(result.stdout.strip()).resolve()


def get_remote_url(remote: str = "origin", cwd: Path | None = None) -> str:
    """Return the configured URL for a git remote."""
    result = _run_git(["remote", "get-url", remote], cwd=cwd)
    if result.returncode != 0:
        msg = result.stderr.strip() or f"Git remote {remote!r} not found."
        raise GitError(msg)
    return result.stdout.strip()


def normalize_remote_url(url: str) -> str:
    """Normalize a git remote URL to `<owner>/<repo>` (including nested groups)."""
    cleaned = url.strip()
    if not cleaned:
        raise GitError("Remote URL is empty.")

    if "://" in cleaned:
        parsed = urlparse(cleaned)
        if not parsed.netloc:
            raise GitError(f"Unsupported remote URL: {url!r}")
        raw_path = parsed.path
    else:
        match = _SCP_REMOTE_RE.match(cleaned)
        if not match:
            raise GitError(f"Unsupported remote URL: {url!r}")
        raw_path = match.group("path")

    path = raw_path.strip("/")
    if path.endswith(".git"):
        path = path[:-4].rstrip("/")

    parts = [part for part in path.split("/") if part]
    if len(parts) < 2 or any(part in {".", ".."} for part in parts):
        raise GitError(f"Could not derive '<owner>/<repo>' from remote URL: {url!r}")

    return "/".join(parts)


def resolve_repo_context(
    repo_override: str | None = None,
    *,
    remote: str = "origin",
    cwd: Path | None = None,
) -> RepoContext:
    """Resolve the repository root and key from `--repo` or git remote metadata."""
    if repo_override is not None:
        key = repo_override.strip()
        if not key:
            raise GitError("`--repo` cannot be empty.")
        try:
            root = get_repo_root(cwd=cwd)
            return RepoContext(root=root, key=key, in_git_repo=True)
        except GitError:
            root = (Path.cwd() if cwd is None else cwd).resolve()
            return RepoContext(root=root, key=key, in_git_repo=False)

    root = get_repo_root(cwd=cwd)
    remote_url = get_remote_url(remote=remote, cwd=root)
    key = normalize_remote_url(remote_url)
    return RepoContext(root=root, key=key, in_git_repo=True)


def resolve_relpath(file_arg: str | Path, repo_root: Path) -> str:
    """Resolve `file_arg` relative to `repo_root` as POSIX, rejecting escapes."""
    root = repo_root.resolve()
    raw = str(file_arg).strip()
    if not raw:
        raise GitError("File path cannot be empty.")

    candidate = (root / raw).resolve()
    try:
        rel = candidate.relative_to(root)
    except ValueError as exc:
        raise GitError(
            f"Path {str(file_arg)!r} escapes repository root {root}."
        ) from exc

    rel_posix = rel.as_posix()
    if rel_posix in {"", "."}:
        raise GitError(
            f"Path {str(file_arg)!r} must refer to a file, not the repository root."
        )
    return rel_posix


def is_tracked_by_git(relpath: str, repo_root: Path) -> bool:
    """Return True if `relpath` is tracked in git."""
    result = _run_git(["ls-files", "--error-unmatch", "--", relpath], cwd=repo_root)
    return result.returncode == 0
