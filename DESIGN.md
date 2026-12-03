# `envsync` Design Document

## Overview

`envsync` is a small CLI that syncs gitignored per-repository files (`.envrc`, `.env`, `.env.local`, etc.) across machines using **1Password Documents** via the official `onepassword-sdk`.

### Goals

- **Zero directory-layout assumptions:** Works regardless of where a repo is cloned on disk or whether it is a git worktree.
- **Zero extra infrastructure:** Uses 1Password as the encrypted, synced backing store—no self-hosted server or secondary git repo required.
- **Zero repo pollution:** Requires no committed pointer or template files inside target repositories.
- **Opaque file handling:** Preserves exact bytes and newlines so both shell scripts (`.envrc`) and dotenv files (`.env`) sync without parsing errors.
- **Minimal footprint in 1Password:** Every managed item uses one flat tag (`envsync`) so it is easy to filter or ignore in the 1Password UI.

### Non-Goals

- Parsing, validating, or merging `.env` key-value pairs or bash syntax.
- Replacing 1Password Environments or `op://` secret references inside `.envrc`.
- Background daemons, filesystem watchers, or automatic shell-hook syncing on `cd`.

---

## 1Password Storage Model

Each synced file is stored as a **1Password Document** item.

| Field | Format | Example |
|---|---|---|
| Category | `Document` | `Document` |
| Title | `<repo>:<relpath>` | `acme/webapp:.envrc`, `acme/webapp:.env`, `acme/webapp:apps/api/.env.local` |
| File name | Basename of `<relpath>` | `.envrc`, `.env`, `.env.local` |
| Tag | Single flat tag (default `envsync`) | `envsync` |
| Vault | Configured vault, or `op` default | `Private` |

### Why Documents?

- Stores raw file bytes natively (no base64 encoding, no newline mangling).
- Automatic per-file version history in 1Password.
- No write conflicts when updating different repos or files.
- A repo that only tracks `.envrc` produces **one Document** in 1Password; adding `.env` later produces a second Document under the same `<repo>:` prefix with no title collision.

### SDK Operations

All operations run in-process via `onepassword-sdk` using `DesktopAuth(account_name=...)` (or `OP_SERVICE_ACCOUNT_TOKEN` for headless/CI environments).

| Operation | SDK call | Notes |
|---|---|---|
| List managed items | `client.items.list(vault_id, ItemListFilterByState(active=True, archived=False))` | Filtered to `ItemCategory.DOCUMENT` and matching `<tag>`. |
| Download content | `client.items.get(vault_id, item_id)` + `client.items.files.read(vault_id, item_id, item.document)` | Returns raw `bytes` in memory. |
| Create document | `client.items.create(ItemCreateParams(category=DOCUMENT, document=DocumentCreateParams(...)))` | Defaults to `VaultType.PERSONAL` when `--vault` is omitted. |
| Update document | `client.items.files.replace_document(item, DocumentCreateParams(...))` | Replaces file bytes in place, preserving item version history. |
| Archive document | `client.items.archive(vault_id, item_id)` | Moves item to Archive instead of permanent deletion. |

Operating on resolved `(vault_id, item_id)` pairs avoids title-ambiguity and special-character issues.

---

## Repository & Path Resolution

### Repository Root & Key

1. Locate the repo root with `git rev-parse --show-toplevel` so commands work from any subdirectory and inside git worktrees.
2. Read the remote URL via `git remote get-url <remote>` (default `origin`).
3. Normalize the URL to `<owner>/<repo>` (stripping host, user, port, leading slash, and trailing `.git`):
   - `git@github.com:acme/webapp.git` → `acme/webapp`
   - `https://github.com/acme/webapp.git` → `acme/webapp`
   - `ssh://git@git.example.com:2222/acme/webapp.git` → `acme/webapp`
   - Nested groups (e.g., GitLab `org/team/webapp.git`) → `org/team/webapp`
4. Allow `--repo <key>` to override the detected key (also enables use outside a git repository, where paths resolve relative to `$PWD`).

### File Paths

- Every file argument is resolved relative to the repo root and normalized to POSIX separators (`apps/api/.env.local`).
- Paths escaping the repo root (`..`) are rejected.

---

## CLI Interface

### Global Options

- `--account <name>` — 1Password account name for Desktop App authentication.
- `--vault <name|id>` — 1Password vault to use.
- `--tag <tag>` — 1Password tag to filter/apply (default: `envsync`).
- `--remote <name>` — Git remote name to derive `<owner>/<repo>` from (default: `origin`).
- `--repo <key>` — Explicit repo key override (bypasses git remote detection).
- `-y`, `--yes` — Skip interactive confirmation prompts.

### Commands

#### `envsync push [FILE...]`

Uploads one or more local files to 1Password.

- **Default target:** `.envrc` when no `FILE` is provided.
- **Behavior per file:**
  1. Verify the local file exists and read its bytes.
  2. Look up `<repo>:<relpath>` in the managed Documents list.
  3. If the remote Document exists:
     - Download its bytes and compare.
     - If byte-identical, print an "up to date" message and skip.
     - Otherwise, display a unified diff (remote → local) and prompt to confirm unless `-y`.
     - Update via `op document edit <id> -`.
  4. If no remote Document exists:
     - Create via `op document create -`.
- If a file is tracked by git (`git ls-files --error-unmatch`), print a warning so you notice before syncing something already committed.

#### `envsync pull [FILE...]`

Downloads tracked files for the current repo from 1Password.

- **Default target:** All Documents matching `<repo>:*` when no `FILE` is provided; otherwise only the specified `FILE` paths.
- **Behavior per file:**
  1. Download Document bytes via `op document get <id>`.
  2. If the local file exists:
     - If byte-identical, print an "up to date" message and skip.
     - Otherwise, display a unified diff (local → remote) and prompt to confirm unless `-y`.
  3. Create missing parent directories if needed and write the file with `0600` permissions.
  4. If `.envrc` was created or updated:
     - With `--allow`, run `direnv allow`.
     - Otherwise, print a reminder to run `direnv allow`.

#### `envsync diff [FILE...]`

Shows differences between local files and 1Password without modifying either side.

- **Default target:** Union of all remote Documents matching `<repo>:*` and local `.envrc` (if present).
- Uses `delta` if available on `PATH`, otherwise falls back to colored unified diff via `difflib`.
- Exits `0` when all files match, `1` when differences exist (or a file exists on only one side).

#### `envsync ls` (alias `list`)

Lists managed Documents from 1Password for the current repository.

- Displays a table of `Repo`, `File`, `Vault`, and `Updated`.
- `-a`, `--all` lists across all repositories (works outside a git repo).
- `--json` outputs a JSON array instead of a table.

#### `envsync rm [FILE...]`

Archives matching Document(s) in 1Password (never deletes local files).

- **Default target:** `.envrc` when no `FILE` is provided.
- Prompts for confirmation unless `-y`, then runs `op document delete <id> --archive`.

---

## Configuration

Optional config file at `${XDG_CONFIG_HOME:-~/.config}/envsync/config.toml`:

```toml
account = "Personal" # 1Password Desktop App account name
vault = "Private"    # optional; omit to use your Personal vault
tag = "envsync"      # default
remote = "origin"    # default
```

Precedence (highest to lowest):
1. CLI flags (`--account`, `--vault`, `--tag`, `--remote`)
2. Environment variables (`ENVSYNC_ACCOUNT`, `ENVSYNC_VAULT`, `ENVSYNC_TAG`, `ENVSYNC_REMOTE`)
3. Config file (`config.toml`)
4. Built-in defaults

---

## Security & Trust Model

- **No secrets on argv:** File contents are always piped via `subprocess.run(..., input=data)`. Nothing sensitive is passed as a command-line argument where `ps` can read it.
- **In-memory diffing:** Remote contents are held in memory for comparison and piped to `delta` over stdin; no temporary plaintext files are written to `/tmp`.
- **Restrictive permissions:** Pulled files are created with mode `0600` from the start (via `os.open` with `0o600` or atomic temp-file rename inside the target directory).
- **Explicit `direnv allow`:** Never runs `direnv allow` automatically unless `--allow` is passed.
- **No local cache or credential storage:** Delegates authentication and session caching entirely to the `op` CLI and 1Password desktop integration.

---

## Implementation Plan

### Stack & Tooling

- **Language:** Python 3.12+ (uses stdlib `tomllib`, `difflib`, `subprocess`, `pathlib`).
- **Packaging:** `uv` + `uv_build` (`src/` layout), installable globally via `uv tool install .`.
- **Dependencies:** `click` (CLI parsing), `rich` (tables, prompts, colored output), `onepassword-sdk` (1Password SDK).
- **Quality & Tasks:** `ruff` (lint + format), `ty` (type check), `pytest` (tests), `Makefile` (common tasks).

### Proposed Package Layout

```text
envsync/
├── Makefile
├── pyproject.toml
├── src/
│   └── envsync/
│       ├── __init__.py
│       ├── cli.py        # Click commands, prompts, exit codes
│       ├── config.py     # TOML + env + CLI flag resolution
│       ├── diff.py       # Unified diff generation + optional delta piping
│       ├── git.py        # Repo root, remote URL normalization, path checks
│       └── op.py         # Thin subprocess wrapper around `op` CLI
└── tests/
    ├── test_config.py
    ├── test_diff.py
    ├── test_git.py
    ├── test_op.py
    └── test_cli.py
```

### Verification Plan

- **Unit tests (`pytest`):**
  - Remote URL normalization (SSH, HTTPS, custom ports, nested org paths, `.git` suffix, invalid/missing remote).
  - Relative path resolution and rejection of `..` traversal outside repo root.
  - Config precedence (flags > env > TOML > defaults).
  - `op` wrapper calls (mocked `subprocess.run` asserting exact args, stdin bytes, and that file content never appears in `args`).
  - CLI flows (`push` create/update/no-op, `pull` single/all/no-op/`0600` permissions/`--allow`, `diff` exit codes, `ls`, `rm`).
- **Manual smoke test:** Verify end-to-end `push`, `diff`, `ls`, `pull`, and `rm` against a real 1Password vault with a test repo.
