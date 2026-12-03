import io
import subprocess
from unittest.mock import MagicMock

import pytest
from rich.console import Console

from envsync.diff import generate_unified_diff, render_diff


def test_generate_unified_diff_identical_is_empty() -> None:
    assert generate_unified_diff(b"A=1\n", b"A=1\n", from_label="a", to_label="b") == ""


def test_generate_unified_diff_text_changes() -> None:
    diff_text = generate_unified_diff(
        b"A=1\nB=2\n",
        b"A=1\nB=3\n",
        from_label="1password:.env",
        to_label="local:.env",
    )
    assert "--- 1password:.env" in diff_text
    assert "+++ local:.env" in diff_text
    assert "-B=2" in diff_text
    assert "+B=3" in diff_text


def test_generate_unified_diff_binary_files() -> None:
    diff_text = generate_unified_diff(
        b"\x00\x01",
        b"\x00\x02",
        from_label="old",
        to_label="new",
    )
    assert "Binary files old and new differ" in diff_text


def test_render_diff_pipes_to_delta_via_stdin(monkeypatch: pytest.MonkeyPatch) -> None:
    mock_run = MagicMock(return_value=subprocess.CompletedProcess(["delta"], 0))
    monkeypatch.setattr(
        "envsync.diff.shutil.which", lambda name: "/usr/local/bin/delta"
    )
    monkeypatch.setattr("envsync.diff.subprocess.run", mock_run)

    changed = render_diff(
        b"SECRET=old\n",
        b"SECRET=new\n",
        from_label="1password:.env",
        to_label="local:.env",
    )

    assert changed is True
    mock_run.assert_called_once()
    call_args, call_kwargs = mock_run.call_args
    assert call_args[0] == ["delta"]
    assert b"-SECRET=old" in call_kwargs["input"]
    assert b"+SECRET=new" in call_kwargs["input"]


def test_render_diff_falls_back_to_rich_without_delta(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("envsync.diff.shutil.which", lambda name: None)
    buf = io.StringIO()
    console = Console(file=buf, force_terminal=False, color_system=None)

    changed = render_diff(
        b"A=1\n",
        b"A=2\n",
        from_label="old",
        to_label="new",
        console=console,
    )

    assert changed is True
    output = buf.getvalue()
    assert "--- old" in output
    assert "+++ new" in output
    assert "-A=1" in output
    assert "+A=2" in output
