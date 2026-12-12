import argparse
import subprocess
from pathlib import Path

from .rebase_todo import format_todo, parse_todo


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


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser("volucra-rebase-tui")
    parser.add_argument("todo_file", type=Path)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    todo_file: Path = args.todo_file

    text = todo_file.read_text(encoding="utf-8", errors="surrogateescape")
    todo_file.write_text(
        format_todo(parse_todo(text, get_comment_string()), get_abbreviation()),
        encoding="utf-8",
        errors="surrogateescape",
    )
    return 0
