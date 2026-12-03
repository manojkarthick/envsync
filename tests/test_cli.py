import json
import stat
import subprocess
from pathlib import Path

import pytest
from click.testing import CliRunner

from envsync.cli import main
from envsync.op import DocumentItem


class FakeOpClient:
    """In-memory stand-in for `OpClient` used by CLI tests."""

    def __init__(
        self,
        *,
        account: str | None = None,
        vault: str | None = None,
        tag: str = "envsync",
    ) -> None:
        self.account = account
        self.vault = vault
        self.tag = tag
        self._items: dict[str, DocumentItem] = {}
        self._contents: dict[str, bytes] = {}
        self._next_id = 1
        self.archived: list[str] = []

    def close(self) -> None:
        pass

    def seed(
        self,
        title: str,
        content: bytes,
        *,
        vault_name: str = "Private",
        updated_at: str = "2026-01-01T00:00:00Z",
    ) -> str:
        item_id = f"id-{self._next_id}"
        self._next_id += 1
        self._items[item_id] = DocumentItem(
            id=item_id,
            title=title,
            vault_id="v1",
            vault_name=vault_name,
            updated_at=updated_at,
        )
        self._contents[item_id] = content
        return item_id

    def list_documents(self) -> list[DocumentItem]:
        return list(self._items.values())

    def get_document(self, item_id: str, vault_id: str = "v1") -> bytes:
        return self._contents[item_id]

    def create_document(self, title: str, file_name: str, content: bytes) -> None:
        self.seed(title, content, vault_name=self.vault or "Private")

    def edit_document(
        self, item_id: str, vault_id: str, file_name: str, content: bytes
    ) -> None:
        self._contents[item_id] = content

    def archive_document(self, item_id: str, vault_id: str = "v1") -> None:
        self.archived.append(item_id)
        del self._items[item_id]
        del self._contents[item_id]


@pytest.fixture
def fake_op(monkeypatch: pytest.MonkeyPatch) -> FakeOpClient:
    client = FakeOpClient()
    monkeypatch.setattr(
        "envsync.cli.OpClient",
        lambda *, account=None, vault=None, tag="envsync": client,
    )
    monkeypatch.setattr("envsync.diff.shutil.which", lambda name: None)
    return client


@pytest.fixture
def git_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    repo = tmp_path / "webapp"
    repo.mkdir()
    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
    subprocess.run(
        ["git", "remote", "add", "origin", "git@github.com:acme/webapp.git"],
        cwd=repo,
        check=True,
        capture_output=True,
    )
    monkeypatch.chdir(repo)
    return repo


def test_push_create_noop_and_update(git_repo: Path, fake_op: FakeOpClient) -> None:
    runner = CliRunner()
    envrc = git_repo / ".envrc"
    envrc.write_bytes(b"export FOO=1\n")

    # Create
    res = runner.invoke(main, ["push"])
    assert res.exit_code == 0, res.output
    assert "Created" in res.output
    assert len(fake_op.list_documents()) == 1
    item = fake_op.list_documents()[0]
    assert item.title == "acme/webapp:.envrc"
    assert fake_op.get_document(item.id) == b"export FOO=1\n"

    # No-op when byte-identical
    res_noop = runner.invoke(main, ["push"])
    assert res_noop.exit_code == 0, res_noop.output
    assert "up to date" in res_noop.output

    # Update declined via prompt
    envrc.write_bytes(b"export FOO=2\n")
    res_skip = runner.invoke(main, ["push"], input="n\n")
    assert res_skip.exit_code == 0, res_skip.output
    assert "Skipped" in res_skip.output
    assert fake_op.get_document(item.id) == b"export FOO=1\n"

    # Update accepted with -y
    res_update = runner.invoke(main, ["-y", "push"])
    assert res_update.exit_code == 0, res_update.output
    assert "Updated" in res_update.output
    assert fake_op.get_document(item.id) == b"export FOO=2\n"


def test_push_warns_when_file_is_tracked_by_git(
    git_repo: Path, fake_op: FakeOpClient
) -> None:
    runner = CliRunner()
    tracked = git_repo / ".env"
    tracked.write_bytes(b"TRACKED=1\n")
    subprocess.run(
        ["git", "add", ".env"], cwd=git_repo, check=True, capture_output=True
    )

    res = runner.invoke(main, ["push", ".env"])
    assert res.exit_code == 0, res.output
    assert "Warning:" in res.output
    assert "tracked by git" in res.output


def test_pull_all_sets_0600_and_prints_direnv_reminder(
    git_repo: Path, fake_op: FakeOpClient
) -> None:
    runner = CliRunner()
    fake_op.seed("acme/webapp:.envrc", b"export SECRET=abc\n")
    fake_op.seed("acme/webapp:apps/api/.env.local", b"PORT=8080\n")
    fake_op.seed("other/repo:.envrc", b"OTHER=1\n")

    res = runner.invoke(main, ["pull"])
    assert res.exit_code == 0, res.output
    assert "direnv allow" in res.output

    envrc = git_repo / ".envrc"
    nested = git_repo / "apps" / "api" / ".env.local"
    assert envrc.read_bytes() == b"export SECRET=abc\n"
    assert nested.read_bytes() == b"PORT=8080\n"
    assert stat.S_IMODE(envrc.stat().st_mode) == 0o600
    assert stat.S_IMODE(nested.stat().st_mode) == 0o600

    # Second pull is a no-op
    res_noop = runner.invoke(main, ["pull"])
    assert res_noop.exit_code == 0, res_noop.output
    assert "up to date" in res_noop.output


def test_pull_with_allow_runs_direnv_allow(
    git_repo: Path, fake_op: FakeOpClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = CliRunner()
    fake_op.seed("acme/webapp:.envrc", b"export SECRET=abc\n")

    real_run = subprocess.run
    direnv_calls: list[list[str]] = []

    def fake_run(cmd: list[str], *args, **kwargs) -> subprocess.CompletedProcess[str]:
        if cmd and cmd[0] == "direnv":
            direnv_calls.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, "", "")
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr("envsync.cli.subprocess.run", fake_run)

    res = runner.invoke(main, ["pull", "--allow"])
    assert res.exit_code == 0, res.output
    assert len(direnv_calls) == 1
    assert direnv_calls[0][0:2] == ["direnv", "allow"]
    assert Path(direnv_calls[0][2]) == (git_repo / ".envrc").resolve()


def test_diff_exit_codes(git_repo: Path, fake_op: FakeOpClient) -> None:
    runner = CliRunner()
    envrc = git_repo / ".envrc"
    envrc.write_bytes(b"A=1\n")

    # Local only -> exit 1
    res_local_only = runner.invoke(main, ["diff"])
    assert res_local_only.exit_code == 1
    assert "only exists locally" in res_local_only.output

    # Identical -> exit 0
    item_id = fake_op.seed("acme/webapp:.envrc", b"A=1\n")
    res_match = runner.invoke(main, ["diff"])
    assert res_match.exit_code == 0

    # Content differs -> exit 1
    fake_op.edit_document(item_id, "v1", ".envrc", b"A=2\n")
    res_diff = runner.invoke(main, ["diff"])
    assert res_diff.exit_code == 1
    assert "-A=2" in res_diff.output
    assert "+A=1" in res_diff.output


def test_ls_and_list_alias_and_all_flag(git_repo: Path, fake_op: FakeOpClient) -> None:
    runner = CliRunner()
    fake_op.seed("acme/webapp:.envrc", b"A=1\n")
    fake_op.seed("other/service:.env", b"B=2\n")

    # Defaults to current repository
    res_current = runner.invoke(main, ["ls"])
    assert res_current.exit_code == 0, res_current.output
    assert "acme/webapp" in res_current.output
    assert "other/service" not in res_current.output

    # --all lists across all repositories (and alias `list` works)
    res_all = runner.invoke(main, ["list", "--all"])
    assert res_all.exit_code == 0, res_all.output
    assert "acme/webapp" in res_all.output
    assert "other/service" in res_all.output


def test_ls_json_output(git_repo: Path, fake_op: FakeOpClient) -> None:
    runner = CliRunner()

    # Empty list outputs valid empty JSON array
    res_empty = runner.invoke(main, ["ls", "--json"])
    assert res_empty.exit_code == 0, res_empty.output
    assert json.loads(res_empty.output) == []

    id1 = fake_op.seed("acme/webapp:.envrc", b"A=1\n")
    fake_op.seed("other/service:.env", b"B=2\n")

    # Defaults to current repository
    res_current = runner.invoke(main, ["ls", "--json"])
    assert res_current.exit_code == 0, res_current.output
    filtered = json.loads(res_current.output)
    assert filtered == [
        {
            "id": id1,
            "repo": "acme/webapp",
            "file": ".envrc",
            "vault": "Private",
            "updated_at": "2026-01-01T00:00:00Z",
        }
    ]

    # --all includes all repositories
    res_all = runner.invoke(main, ["ls", "--all", "--json"])
    assert res_all.exit_code == 0, res_all.output
    data = json.loads(res_all.output)
    assert [entry["repo"] for entry in data] == ["acme/webapp", "other/service"]


def test_rm_archives_remote_and_preserves_local(
    git_repo: Path, fake_op: FakeOpClient
) -> None:
    runner = CliRunner()
    envrc = git_repo / ".envrc"
    envrc.write_bytes(b"KEEP_ME=1\n")
    item_id = fake_op.seed("acme/webapp:.envrc", b"KEEP_ME=1\n")

    res = runner.invoke(main, ["-y", "rm"])
    assert res.exit_code == 0, res.output
    assert "Archived" in res.output
    assert fake_op.archived == [item_id]
    assert envrc.is_file()
    assert envrc.read_bytes() == b"KEEP_ME=1\n"
