import argparse
import subprocess
from pathlib import Path

from .rebase_todo import format_todo, parse_todo
from .terminal import Terminal, show_events


def call_git_config(*args: str) -> str | None:
    try:
        return subprocess.run(
            [
                "git",
                "config",
                *args,
            ],
            check=True,
            text=True,
            capture_output=True,
        ).stdout.rstrip("\n")
    except subprocess.CalledProcessError:
        return None


def get_comment_string() -> str:
    for setting in ("core.commentString", "core.commentChar"):
        value = call_git_config("--get", setting)
        if value and value.strip():
            if value == "auto":
                break
            return value
    return "#"


def get_abbreviation() -> bool:
    return call_git_config("--type=bool", "--get", "rebase.abbreviateCommands") == "true"


def get_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser("volucra-rebase-tui")
    parser.add_argument("todo_file", type=Path, nargs="?")
    parser.add_argument(
        "--debug-input",
        action="store_true",
        help="Instead of running the app, display keyboard and mouse input as they were interpreted",
    )
    return parser


def main() -> int:
    parser = get_parser()
    args = parser.parse_args()

    if args.debug_input:
        with Terminal() as terminal:
            show_events(terminal)
        return 0

    todo_file: Path | None = args.todo_file
    if todo_file is None:
        parser.error("todo_file is required")
    if not todo_file.is_file():
        parser.error(f"{todo_file} is not a file")

    text = todo_file.read_text(encoding="utf-8", errors="surrogateescape")
    todo_file.write_text(
        format_todo(parse_todo(text, get_comment_string()), get_abbreviation()),
        encoding="utf-8",
        errors="surrogateescape",
    )
    return 0
