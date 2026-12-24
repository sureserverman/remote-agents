"""Fail closed when the approved Telegram-to-tmux control surface expands."""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass
from pathlib import Path

#: `send_prompt` left this list on 2026-09-23 under DEC-099, by name and without an exception
#: (DEC-075): the bot may relay one owner-written message into an idle managed session, typed by
#: the terminal only onto a verified empty composer and never into a dialog. Arbitrary
#: keystrokes, shell commands and raw arguments stay forbidden, below.
FORBIDDEN_REMOTE_SURFACES = (
    "send_keystroke",
    "shell_command",
    "raw_args",
    "kill-server",
    "dangerously-skip",
    "bypass-approvals",
    "--yolo",
)
FORBIDDEN_SHELL_ATTRIBUTES = {"system", "popen"}
FORBIDDEN_SUBPROCESS_CALLS = {"create_subprocess_shell"}
SECRET_ASSIGNMENT = re.compile(
    r"(?i)\b(?:remote_agents_telegram_bot_token|bot_token|telegram_token)\s*="
)
SCANNED_SUFFIXES = {".env", ".py", ".toml", ".service", ".sh"}


@dataclass(frozen=True, slots=True)
class Finding:
    path: Path
    line: int
    reason: str

    def render(self) -> str:
        return f"{self.path}:{self.line}: {self.reason}"


def scan(root: Path) -> tuple[Finding, ...]:
    """Return every executable shell, remote-control, or secret-literal expansion."""
    findings: list[Finding] = []
    for path in _scanned_files(root):
        source = path.read_text(encoding="utf-8")
        findings.extend(_text_findings(path, _less_the_reviewed_flag(root, path, source)))
        if path.suffix == ".py":
            findings.extend(_ast_findings(path, source))
    return tuple(findings)


def _scanned_files(root: Path) -> tuple[Path, ...]:
    paths = []
    for directory in (root / "src", root / "config", root / "systemd", root / "scripts"):
        if directory.exists():
            paths.extend(
                path
                for path in directory.rglob("*")
                if path.is_file() and path.suffix in SCANNED_SUFFIXES
            )
    return tuple(sorted(paths))


def _less_the_reviewed_flag(root: Path, path: Path, source: str) -> str:
    """The one flag of this list that the owner chose to offer: Antigravity's Full access, on its
    own row of the table that every launch argument comes from. Only that string is masked, so the
    same words anywhere else, on that very line too, are still found."""
    if path != root / "src/remote_agents/domain/profiles.py":
        return source
    tables = [
        node.value
        for node in ast.parse(source).body
        if isinstance(node, ast.AnnAssign)
        and isinstance(node.target, ast.Name)
        and node.target.id == "_PERMISSION_ARGUMENTS"
    ]
    row = _only(tables, lambda _: True)
    for key in ('"agy"', "PermissionPreset.FULL_ACCESS"):
        wanted = ast.dump(ast.parse(key, mode="eval").body)
        if isinstance(row, ast.Call) and len(row.args) == 1:
            (row,) = row.args  # `MappingProxyType({...})`
        if not isinstance(row, ast.Dict):
            return source
        pairs = list(zip(row.keys, row.values, strict=True))
        found = _only(pairs, lambda pair: pair[0] is not None and ast.dump(pair[0]) == wanted)
        row = None if found is None else found[1]
    expected = ast.parse('("--dangerously-skip-permissions",)', mode="eval").body
    if row is None or ast.dump(row) != ast.dump(expected):
        return source
    flag = row.elts[0]
    if flag.lineno != flag.end_lineno:
        return source
    lines = source.splitlines(keepends=True)
    line = lines[flag.lineno - 1].encode("utf-8")  # columns are counted in bytes
    blank = b" " * (flag.end_col_offset - flag.col_offset)
    kept = line[: flag.col_offset] + blank + line[flag.end_col_offset :]
    lines[flag.lineno - 1] = kept.decode("utf-8")
    return "".join(lines)


def _only(values, wanted):
    found = [value for value in values if wanted(value)]
    return found[0] if len(found) == 1 else None


def _text_findings(path: Path, source: str) -> list[Finding]:
    findings = []
    for line, text in enumerate(source.splitlines(), start=1):
        for term in FORBIDDEN_REMOTE_SURFACES:
            if term in text:
                findings.append(Finding(path, line, f"prohibited remote surface: {term}"))
        if SECRET_ASSIGNMENT.search(text):
            findings.append(Finding(path, line, "secret literal in scanned configuration"))
    return findings


def _ast_findings(path: Path, source: str) -> list[Finding]:
    findings = []
    for node in ast.walk(ast.parse(source, filename=str(path))):
        if not isinstance(node, ast.Call):
            continue
        if _is_shell_subprocess(node):
            findings.append(Finding(path, node.lineno, "shell subprocess invocation"))
        if _is_forbidden_os_call(node):
            findings.append(Finding(path, node.lineno, "legacy shell invocation"))
        if _is_forbidden_async_call(node):
            findings.append(Finding(path, node.lineno, "async shell invocation"))
    return findings


def _is_shell_subprocess(node: ast.Call) -> bool:
    return any(
        isinstance(keyword, ast.keyword)
        and keyword.arg == "shell"
        and isinstance(keyword.value, ast.Constant)
        and keyword.value.value is True
        for keyword in node.keywords
    )


def _is_forbidden_os_call(node: ast.Call) -> bool:
    return (
        isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "os"
        and node.func.attr in FORBIDDEN_SHELL_ATTRIBUTES
    )


def _is_forbidden_async_call(node: ast.Call) -> bool:
    return (
        isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "asyncio"
        and node.func.attr in FORBIDDEN_SUBPROCESS_CALLS
    )


def main() -> int:
    root = Path(__file__).parents[2]
    findings = scan(root)
    if findings:
        print(*(finding.render() for finding in findings), sep="\n")
        return 1
    print("security surface: 0 prohibited actions, shell calls, or secret literals")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
