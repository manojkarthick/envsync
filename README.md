# envsync

Sync gitignored per-repository files (`.envrc`, `.env`, `.env.local`, etc.) across machines using **1Password Documents** via the official `onepassword-sdk`.

## Installation

```bash
uv tool install git+https://github.com/manojkarthick/envsync.git
```

Or from a local checkout:

```bash
uv tool install .
```

For local development:

```bash
uv sync
uv run envsync --help
```

## Authentication

- **1Password Desktop App (recommended):** Enable *Settings → Developer → Integrate with other apps* in the 1Password desktop app, then set your account name via `--account`, `ENVSYNC_ACCOUNT`, or `account` in `config.toml`.
- **Service Account (headless/CI):** Set `OP_SERVICE_ACCOUNT_TOKEN` in the environment.

## Usage

```bash
envsync push [FILE...]           # Upload local file(s) (default: .envrc)
envsync pull [--allow] [FILE...] # Download synced file(s) with 0600 permissions
envsync diff [FILE...]           # Diff local files against 1Password
envsync ls [-a|--all] [--json]   # List managed Documents (alias: list)
envsync rm [FILE...]             # Archive Document(s) in 1Password
```

Global options: `--account`, `--vault`, `--tag`, `--remote`, `--repo`, `-y`/`--yes`.

## Configuration

Optional TOML file at `${XDG_CONFIG_HOME:-~/.config}/envsync/config.toml`:

```toml
account = "Personal" # 1Password Desktop App account name
vault = "Private"    # optional; omit to use your Personal vault
tag = "envsync"      # default
remote = "origin"    # default
```

Precedence: CLI flags > environment variables (`ENVSYNC_ACCOUNT`, `ENVSYNC_VAULT`, `ENVSYNC_TAG`, `ENVSYNC_REMOTE`) > `config.toml` > defaults.

## Development

```bash
make check
```
