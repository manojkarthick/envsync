"""In-memory unified diff generation with optional `delta` rendering."""

from __future__ import annotations

import difflib
import shutil
import subprocess

from rich.console import Console
from rich.text import Text


def _looks_binary(data: bytes) -> bool:
    return b"\x00" in data


def generate_unified_diff(
    old: bytes,
    new: bytes,
    *,
    from_label: str,
    to_label: str,
) -> str:
    """Return a unified diff string comparing `old` to `new`."""
    if old == new:
        return ""
    if _looks_binary(old) or _looks_binary(new):
        return f"Binary files {from_label} and {to_label} differ\n"

    old_lines = old.decode("utf-8", errors="replace").splitlines(keepends=True)
    new_lines = new.decode("utf-8", errors="replace").splitlines(keepends=True)
    diff_lines = list(
        difflib.unified_diff(
            old_lines,
            new_lines,
            fromfile=from_label,
            tofile=to_label,
        )
    )
    if not diff_lines:
        return ""
    output = "".join(diff_lines)
    if not output.endswith("\n"):
        output += "\n"
    return output


def _render_with_rich(diff_text: str, console: Console) -> None:
    for line in diff_text.splitlines():
        if line.startswith(("+++", "---")):
            console.print(Text(line, style="bold"))
        elif line.startswith("@@"):
            console.print(Text(line, style="cyan"))
        elif line.startswith("+"):
            console.print(Text(line, style="green"))
        elif line.startswith("-"):
            console.print(Text(line, style="red"))
        else:
            console.print(Text(line))


def render_diff(
    old: bytes,
    new: bytes,
    *,
    from_label: str,
    to_label: str,
    console: Console | None = None,
    use_delta: bool = True,
) -> bool:
    """Render an in-memory diff between `old` and `new`.

    Returns True if differences were found, False if byte-identical.
    """
    diff_text = generate_unified_diff(
        old, new, from_label=from_label, to_label=to_label
    )
    if not diff_text:
        return False

    if use_delta and shutil.which("delta") is not None:
        result = subprocess.run(
            ["delta"],
            input=diff_text.encode("utf-8"),
            check=False,
        )
        if result.returncode == 0:
            return True

    target_console = Console() if console is None else console
    _render_with_rich(diff_text, target_console)
    return True
