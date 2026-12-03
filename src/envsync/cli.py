"""Click CLI entry point for `envsync`."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

import click
from rich.console import Console
from rich.table import Table

from envsync.config import Config, ConfigError, load_config
from envsync.diff import render_diff
from envsync.git import (
    GitError,
    RepoContext,
    is_tracked_by_git,
    resolve_relpath,
    resolve_repo_context,
)
from envsync.op import DocumentItem, OpClient, OpError

DEFAULT_FILE = ".envrc"


@dataclass
class AppState:
    config: Config
    repo_override: str | None
    yes: bool
    console: Console
    err_console: Console
    op: OpClient


class AliasedGroup(click.Group):
    """Click group supporting command aliases (e.g., `list` -> `ls`)."""

    _aliases = {"list": "ls"}

    def get_command(self, ctx: click.Context, cmd_name: str) -> click.Command | None:
        resolved = self._aliases.get(cmd_name, cmd_name)
        return super().get_command(ctx, resolved)


def _fail(state: AppState, message: str, *, exit_code: int = 1) -> None:
    state.err_console.print(f"[red]Error:[/red] {message}")
    sys.exit(exit_code)


def _get_repo_context(state: AppState) -> RepoContext:
    try:
        return resolve_repo_context(state.repo_override, remote=state.config.remote)
    except GitError as exc:
        _fail(state, str(exc))
        raise AssertionError("unreachable")  # pragma: no cover


def _index_repo_documents(
    docs: list[DocumentItem], repo_key: str
) -> dict[str, DocumentItem]:
    """Index managed documents for `repo_key` by relative path."""
    indexed: dict[str, DocumentItem] = {}
    for doc in docs:
        split = doc.split_title()
        if split is None:
            continue
        doc_repo, relpath = split
        if doc_repo == repo_key:
            indexed[relpath] = doc
    return indexed


def _write_secure_file(path: Path, data: bytes) -> None:
    """Atomically write `data` to `path` with `0600` permissions from creation."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=".envsync-")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def _run_direnv_allow(envrc_path: Path, state: AppState) -> None:
    try:
        result = subprocess.run(
            ["direnv", "allow", str(envrc_path)],
            capture_output=True,
            text=True,
            check=False,
        )
    except FileNotFoundError:
        _fail(state, "`direnv` executable not found on PATH.")
        return

    if result.returncode != 0:
        msg = (
            result.stderr.strip()
            or f"`direnv allow` exited with status {result.returncode}."
        )
        _fail(state, msg)
    state.console.print(f"[green]Allowed[/green] {envrc_path.name} with direnv.")


def _resolve_targets(
    files: tuple[str, ...], repo_ctx: RepoContext, state: AppState
) -> list[str]:
    raw_targets = list(files) if files else [DEFAULT_FILE]
    resolved: list[str] = []
    seen: set[str] = set()
    for target in raw_targets:
        try:
            relpath = resolve_relpath(target, repo_ctx.root)
        except GitError as exc:
            _fail(state, str(exc))
            raise AssertionError("unreachable")  # pragma: no cover
        if relpath not in seen:
            seen.add(relpath)
            resolved.append(relpath)
    return resolved


@click.group(cls=AliasedGroup)
@click.version_option(package_name="envsync")
@click.option(
    "--account",
    default=None,
    help="1Password account name for Desktop App authentication.",
)
@click.option("--vault", default=None, help="1Password vault name or ID.")
@click.option(
    "--tag", default=None, help="1Password tag to filter/apply (default: envsync)."
)
@click.option(
    "--remote",
    default=None,
    help="Git remote name to derive <owner>/<repo> from (default: origin).",
)
@click.option(
    "--repo",
    "repo_override",
    default=None,
    help="Explicit repo key override (bypasses git remote detection).",
)
@click.option(
    "-y", "--yes", is_flag=True, help="Skip interactive confirmation prompts."
)
@click.pass_context
def main(
    ctx: click.Context,
    account: str | None,
    vault: str | None,
    tag: str | None,
    remote: str | None,
    repo_override: str | None,
    yes: bool,
) -> None:
    """Sync gitignored per-repo files across machines using 1Password Documents."""
    console = Console()
    err_console = Console(stderr=True)
    try:
        config = load_config(account=account, vault=vault, tag=tag, remote=remote)
    except ConfigError as exc:
        err_console.print(f"[red]Error:[/red] {exc}")
        sys.exit(1)

    op_client = OpClient(account=config.account, vault=config.vault, tag=config.tag)
    ctx.call_on_close(op_client.close)
    ctx.obj = AppState(
        config=config,
        repo_override=repo_override,
        yes=yes,
        console=console,
        err_console=err_console,
        op=op_client,
    )


@main.command()
@click.argument("files", nargs=-1)
@click.pass_obj
def push(state: AppState, files: tuple[str, ...]) -> None:
    """Upload one or more local files to 1Password (default: .envrc)."""
    repo_ctx = _get_repo_context(state)
    targets = _resolve_targets(files, repo_ctx, state)

    try:
        remote_docs = _index_repo_documents(state.op.list_documents(), repo_ctx.key)
    except OpError as exc:
        _fail(state, str(exc))
        return

    for relpath in targets:
        local_path = repo_ctx.root / relpath
        if not local_path.is_file():
            _fail(state, f"Local file not found: {relpath}")

        if repo_ctx.in_git_repo and is_tracked_by_git(relpath, repo_ctx.root):
            state.err_console.print(
                f"[yellow]Warning:[/yellow] {relpath} is tracked by git."
            )

        local_bytes = local_path.read_bytes()
        title = f"{repo_ctx.key}:{relpath}"
        file_name = Path(relpath).name
        remote_doc = remote_docs.get(relpath)

        try:
            if remote_doc is not None:
                remote_bytes = state.op.get_document(remote_doc.id, remote_doc.vault_id)
                if remote_bytes == local_bytes:
                    state.console.print(f"[dim]{relpath}: up to date[/dim]")
                    continue

                render_diff(
                    remote_bytes,
                    local_bytes,
                    from_label=f"1password:{relpath}",
                    to_label=f"local:{relpath}",
                    console=state.console,
                )
                if not state.yes and not click.confirm(
                    f"Update {title} in 1Password?", default=False
                ):
                    state.console.print(f"[yellow]Skipped[/yellow] {relpath}")
                    continue

                state.op.edit_document(
                    remote_doc.id, remote_doc.vault_id, file_name, local_bytes
                )
                state.console.print(f"[green]Updated[/green] {title}")
            else:
                state.op.create_document(title, file_name, local_bytes)
                state.console.print(f"[green]Created[/green] {title}")
        except OpError as exc:
            _fail(state, str(exc))


@main.command()
@click.argument("files", nargs=-1)
@click.option(
    "--allow",
    is_flag=True,
    help="Run `direnv allow` when .envrc is created or updated.",
)
@click.pass_obj
def pull(state: AppState, files: tuple[str, ...], allow: bool) -> None:
    """Download tracked files for the current repo from 1Password."""
    repo_ctx = _get_repo_context(state)

    try:
        remote_docs = _index_repo_documents(state.op.list_documents(), repo_ctx.key)
    except OpError as exc:
        _fail(state, str(exc))
        return

    if files:
        targets = _resolve_targets(files, repo_ctx, state)
    else:
        targets = sorted(remote_docs.keys())
        if not targets:
            state.console.print(f"[dim]No synced files found for {repo_ctx.key}.[/dim]")
            return

    updated_envrc: list[Path] = []

    for relpath in targets:
        remote_doc = remote_docs.get(relpath)
        if remote_doc is None:
            _fail(state, f"No 1Password document found for {repo_ctx.key}:{relpath}")
            return

        try:
            remote_bytes = state.op.get_document(remote_doc.id, remote_doc.vault_id)
        except OpError as exc:
            _fail(state, str(exc))
            return

        local_path = repo_ctx.root / relpath
        if local_path.is_file():
            local_bytes = local_path.read_bytes()
            if local_bytes == remote_bytes:
                state.console.print(f"[dim]{relpath}: up to date[/dim]")
                continue

            render_diff(
                local_bytes,
                remote_bytes,
                from_label=f"local:{relpath}",
                to_label=f"1password:{relpath}",
                console=state.console,
            )
            if not state.yes and not click.confirm(
                f"Overwrite local {relpath}?", default=False
            ):
                state.console.print(f"[yellow]Skipped[/yellow] {relpath}")
                continue

        _write_secure_file(local_path, remote_bytes)
        state.console.print(f"[green]Pulled[/green] {relpath}")

        if Path(relpath).name == DEFAULT_FILE:
            updated_envrc.append(local_path)

    for envrc_path in updated_envrc:
        if allow:
            _run_direnv_allow(envrc_path, state)
        else:
            state.console.print(
                "[yellow]Reminder:[/yellow] "
                f"Run `direnv allow` to activate {envrc_path.name}."
            )


@main.command()
@click.argument("files", nargs=-1)
@click.pass_obj
def diff(state: AppState, files: tuple[str, ...]) -> None:
    """Show differences between local files and 1Password."""
    repo_ctx = _get_repo_context(state)

    try:
        remote_docs = _index_repo_documents(state.op.list_documents(), repo_ctx.key)
    except OpError as exc:
        _fail(state, str(exc))
        return

    if files:
        targets = _resolve_targets(files, repo_ctx, state)
    else:
        target_set = set(remote_docs.keys())
        if (repo_ctx.root / DEFAULT_FILE).is_file():
            target_set.add(DEFAULT_FILE)
        targets = sorted(target_set)

    has_diff = False

    for relpath in targets:
        local_path = repo_ctx.root / relpath
        has_local = local_path.is_file()
        remote_doc = remote_docs.get(relpath)

        if has_local and remote_doc is None:
            state.console.print(f"[yellow]{relpath}: only exists locally[/yellow]")
            has_diff = True
            continue

        if not has_local and remote_doc is not None:
            state.console.print(f"[yellow]{relpath}: only exists in 1Password[/yellow]")
            has_diff = True
            continue

        if not has_local and remote_doc is None:
            state.console.print(
                f"[yellow]{relpath}: missing locally and in 1Password[/yellow]"
            )
            has_diff = True
            continue

        assert remote_doc is not None
        try:
            remote_bytes = state.op.get_document(remote_doc.id, remote_doc.vault_id)
        except OpError as exc:
            _fail(state, str(exc))
            return

        local_bytes = local_path.read_bytes()
        if render_diff(
            remote_bytes,
            local_bytes,
            from_label=f"1password:{relpath}",
            to_label=f"local:{relpath}",
            console=state.console,
        ):
            has_diff = True

    if has_diff:
        sys.exit(1)


@main.command(name="ls")
@click.option(
    "-a", "--all", "show_all", is_flag=True, help="List across all repositories."
)
@click.option("--json", "as_json", is_flag=True, help="Output as JSON.")
@click.pass_obj
def ls_cmd(state: AppState, show_all: bool, as_json: bool) -> None:
    """List managed Documents from 1Password (alias: list)."""
    repo_filter: str | None = None if show_all else _get_repo_context(state).key

    try:
        docs = state.op.list_documents()
    except OpError as exc:
        _fail(state, str(exc))
        return

    entries: list[dict[str, str]] = []
    for doc in docs:
        split = doc.split_title()
        if split is None:
            doc_repo, relpath = doc.title, ""
        else:
            doc_repo, relpath = split

        if repo_filter is not None and doc_repo != repo_filter:
            continue
        entries.append(
            {
                "id": doc.id,
                "repo": doc_repo,
                "file": relpath,
                "vault": doc.vault_name or doc.vault_id,
                "updated_at": doc.updated_at,
            }
        )

    entries.sort(key=lambda item: (item["repo"], item["file"]))

    if as_json:
        click.echo(json.dumps(entries, indent=2))
        return

    if not entries:
        state.console.print("[dim]No managed documents found.[/dim]")
        return

    table = Table()
    table.add_column("Repo", style="cyan")
    table.add_column("File", style="green")
    table.add_column("Vault")
    table.add_column("Updated", style="dim")

    for entry in entries:
        table.add_row(entry["repo"], entry["file"], entry["vault"], entry["updated_at"])

    state.console.print(table)


@main.command()
@click.argument("files", nargs=-1)
@click.pass_obj
def rm(state: AppState, files: tuple[str, ...]) -> None:
    """Archive matching Document(s) in 1Password (never deletes local files)."""
    repo_ctx = _get_repo_context(state)
    targets = _resolve_targets(files, repo_ctx, state)

    try:
        remote_docs = _index_repo_documents(state.op.list_documents(), repo_ctx.key)
    except OpError as exc:
        _fail(state, str(exc))
        return

    for relpath in targets:
        remote_doc = remote_docs.get(relpath)
        title = f"{repo_ctx.key}:{relpath}"
        if remote_doc is None:
            _fail(state, f"No 1Password document found for {title}")
            return

        if not state.yes and not click.confirm(
            f"Archive {title} in 1Password?", default=False
        ):
            state.console.print(f"[yellow]Skipped[/yellow] {relpath}")
            continue

        try:
            state.op.archive_document(remote_doc.id, remote_doc.vault_id)
        except OpError as exc:
            _fail(state, str(exc))
            return

        state.console.print(f"[green]Archived[/green] {title}")
