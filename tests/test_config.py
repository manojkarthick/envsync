from pathlib import Path

import pytest

from envsync.config import (
    DEFAULT_REMOTE,
    DEFAULT_TAG,
    ConfigError,
    default_config_path,
    load_config,
)


def test_default_config_path_uses_xdg(tmp_path: Path) -> None:
    xdg = tmp_path / "custom-config"
    path = default_config_path({"XDG_CONFIG_HOME": str(xdg)})
    assert path == xdg / "envsync" / "config.toml"


def test_default_config_path_falls_back_to_home(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    path = default_config_path({})
    assert path == tmp_path / ".config" / "envsync" / "config.toml"


def test_config_defaults_when_no_file_or_env(tmp_path: Path) -> None:
    cfg = load_config(config_file=tmp_path / "missing.toml", env={})
    assert cfg.account is None
    assert cfg.vault is None
    assert cfg.tag == DEFAULT_TAG
    assert cfg.remote == DEFAULT_REMOTE


def test_config_precedence_flags_gt_env_gt_toml_gt_defaults(tmp_path: Path) -> None:
    config_file = tmp_path / "config.toml"
    config_file.write_text(
        'account = "Personal"\n'
        'vault = "FromToml"\n'
        'tag = "toml-tag"\n'
        'remote = "upstream"\n',
        encoding="utf-8",
    )

    # TOML overrides defaults
    cfg_toml = load_config(config_file=config_file, env={})
    assert cfg_toml.account == "Personal"
    assert cfg_toml.vault == "FromToml"
    assert cfg_toml.tag == "toml-tag"
    assert cfg_toml.remote == "upstream"

    # Env overrides TOML
    env = {
        "ENVSYNC_ACCOUNT": "Work",
        "ENVSYNC_VAULT": "FromEnv",
        "ENVSYNC_TAG": "env-tag",
        "ENVSYNC_REMOTE": "env-remote",
    }
    cfg_env = load_config(config_file=config_file, env=env)
    assert cfg_env.account == "Work"
    assert cfg_env.vault == "FromEnv"
    assert cfg_env.tag == "env-tag"
    assert cfg_env.remote == "env-remote"

    # CLI flags override Env and TOML
    cfg_flags = load_config(
        account="FlagAccount",
        vault="FromFlag",
        tag="flag-tag",
        remote="flag-remote",
        config_file=config_file,
        env=env,
    )
    assert cfg_flags.account == "FlagAccount"
    assert cfg_flags.vault == "FromFlag"
    assert cfg_flags.tag == "flag-tag"
    assert cfg_flags.remote == "flag-remote"


def test_config_invalid_toml_raises(tmp_path: Path) -> None:
    config_file = tmp_path / "config.toml"
    config_file.write_text("vault = [not valid\n", encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(config_file=config_file, env={})


def test_config_non_string_value_raises(tmp_path: Path) -> None:
    config_file = tmp_path / "config.toml"
    config_file.write_text("vault = 123\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="must be a string"):
        load_config(config_file=config_file, env={})
