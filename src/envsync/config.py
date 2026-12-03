"""Configuration resolution: CLI flags > env vars > config.toml > defaults."""

from __future__ import annotations

import os
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

DEFAULT_TAG = "envsync"
DEFAULT_REMOTE = "origin"


class ConfigError(RuntimeError):
    """Raised when configuration cannot be parsed or is invalid."""


@dataclass(frozen=True)
class Config:
    account: str | None = None
    vault: str | None = None
    tag: str = DEFAULT_TAG
    remote: str = DEFAULT_REMOTE


def default_config_path(env: Mapping[str, str] | None = None) -> Path:
    """Return `${XDG_CONFIG_HOME:-~/.config}/envsync/config.toml`."""
    environ = os.environ if env is None else env
    xdg = environ.get("XDG_CONFIG_HOME")
    base = Path(xdg) if xdg else Path.home() / ".config"
    return base / "envsync" / "config.toml"


def _read_toml_config(path: Path) -> dict[str, str | None]:
    if not path.is_file():
        return {}
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ConfigError(f"Failed to read config file {path}: {exc}") from exc

    parsed: dict[str, str | None] = {}
    for key in ("account", "vault", "tag", "remote"):
        if key in raw:
            value = raw[key]
            if not isinstance(value, str):
                raise ConfigError(f"Config key {key!r} in {path} must be a string.")
            parsed[key] = value or None
    return parsed


def load_config(
    *,
    account: str | None = None,
    vault: str | None = None,
    tag: str | None = None,
    remote: str | None = None,
    config_file: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> Config:
    """Resolve config from CLI flags, env vars, TOML file, and defaults."""
    environ = os.environ if env is None else env
    path = default_config_path(environ) if config_file is None else config_file
    file_cfg = _read_toml_config(path)

    resolved_account = (
        account or environ.get("ENVSYNC_ACCOUNT") or file_cfg.get("account") or None
    )
    resolved_vault = (
        vault or environ.get("ENVSYNC_VAULT") or file_cfg.get("vault") or None
    )
    resolved_tag = (
        tag or environ.get("ENVSYNC_TAG") or file_cfg.get("tag") or DEFAULT_TAG
    )
    resolved_remote = (
        remote
        or environ.get("ENVSYNC_REMOTE")
        or file_cfg.get("remote")
        or DEFAULT_REMOTE
    )

    return Config(
        account=resolved_account,
        vault=resolved_vault,
        tag=resolved_tag,
        remote=resolved_remote,
    )
