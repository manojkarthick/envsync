import subprocess
from pathlib import Path

import pytest

from envsync.git import (
    GitError,
    get_remote_url,
    is_tracked_by_git,
    normalize_remote_url,
    resolve_relpath,
    resolve_repo_context,
)


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("git@github.com:acme/webapp.git", "acme/webapp"),
        ("git@github.com:acme/webapp", "acme/webapp"),
        ("https://github.com/acme/webapp.git", "acme/webapp"),
        ("https://github.com/acme/webapp/", "acme/webapp"),
        ("https://user:token@github.com/acme/webapp.git", "acme/webapp"),
        ("ssh://git@git.example.com:2222/acme/webapp.git", "acme/webapp"),
        ("git://github.com/acme/webapp.git", "acme/webapp"),
        ("git@gitlab.com:org/team/webapp.git", "org/team/webapp"),
        ("https://gitlab.com/org/team/sub/webapp.git", "org/team/sub/webapp"),
    ],
)
def test_normalize_remote_url(url: str, expected: str) -> None:
    assert normalize_remote_url(url) == expected


@pytest.mark.parametrize(
    "bad_url",
    [
        "",
        "   ",
        "not-a-url",
        "https://github.com/only-one-segment",
        "git@github.com:single.git",
        "https://github.com/../escape.git",
    ],
)
def test_normalize_remote_url_rejects_invalid(bad_url: str) -> None:
    with pytest.raises(GitError):
        normalize_remote_url(bad_url)


def test_resolve_relpath_normalizes_and_rejects_escape(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    (repo_root / "apps" / "api").mkdir(parents=True)

    assert resolve_relpath(".envrc", repo_root) == ".envrc"
    assert resolve_relpath("apps/api/.env.local", repo_root) == "apps/api/.env.local"
    assert (
        resolve_relpath("apps/api/../api/.env.local", repo_root)
        == "apps/api/.env.local"
    )
    assert resolve_relpath(repo_root / ".env", repo_root) == ".env"

    with pytest.raises(GitError, match="escapes repository root"):
        resolve_relpath("../outside.env", repo_root)

    with pytest.raises(GitError, match="escapes repository root"):
        resolve_relpath(tmp_path / "outside.env", repo_root)

    with pytest.raises(GitError, match="must refer to a file"):
        resolve_relpath(".", repo_root)

    with pytest.raises(GitError, match="cannot be empty"):
        resolve_relpath("   ", repo_root)


def test_resolve_repo_context_in_git_repo_and_subdirectory(tmp_path: Path) -> None:
    repo = tmp_path / "webapp"
    subdir = repo / "apps" / "api"
    subdir.mkdir(parents=True)

    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
    subprocess.run(
        ["git", "remote", "add", "origin", "git@github.com:acme/webapp.git"],
        cwd=repo,
        check=True,
        capture_output=True,
    )

    ctx = resolve_repo_context(cwd=subdir)
    assert ctx.root == repo.resolve()
    assert ctx.key == "acme/webapp"
    assert ctx.in_git_repo is True


def test_resolve_repo_context_missing_remote_raises(tmp_path: Path) -> None:
    repo = tmp_path / "no-remote"
    repo.mkdir()
    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)

    with pytest.raises(GitError):
        get_remote_url("origin", cwd=repo)


def test_resolve_repo_context_with_repo_override_outside_git(tmp_path: Path) -> None:
    plain_dir = tmp_path / "not-a-repo"
    plain_dir.mkdir()

    ctx = resolve_repo_context(repo_override="custom/project", cwd=plain_dir)
    assert ctx.root == plain_dir.resolve()
    assert ctx.key == "custom/project"
    assert ctx.in_git_repo is False


def test_is_tracked_by_git(tmp_path: Path) -> None:
    repo = tmp_path / "tracked"
    repo.mkdir()
    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
    subprocess.run(
        ["git", "config", "user.email", "test@example.com"],
        cwd=repo,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "Test User"],
        cwd=repo,
        check=True,
        capture_output=True,
    )

    tracked = repo / "committed.env"
    tracked.write_text("A=1\n", encoding="utf-8")
    subprocess.run(
        ["git", "add", "committed.env"], cwd=repo, check=True, capture_output=True
    )

    untracked = repo / ".envrc"
    untracked.write_text("export FOO=bar\n", encoding="utf-8")

    assert is_tracked_by_git("committed.env", repo) is True
    assert is_tracked_by_git(".envrc", repo) is False
