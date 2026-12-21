import argparse
import subprocess
from collections.abc import Sequence
from pathlib import Path

from .model import State
from .rebase_todo import CommitLine, format_todo, parse_help, parse_todo
from .terminal import Terminal, attach_tty, show_events
from .ui import Base, CommitInfo, Settings, run


def call_git(*args: str) -> str | None:
    """Call git with args"""
    try:
        return subprocess.run(
            [
                "git",
                *args,
            ],
            check=True,
            text=True,
            capture_output=True,
        ).stdout.rstrip("\n")
    except subprocess.CalledProcessError:
        return None


def call_git_config(*args: str) -> str | None:
    """Call git config with args"""
    return call_git("config", *args)


def get_comment_string() -> str:
    """Get the string configured for comments in git"""
    for setting in ("core.commentString", "core.commentChar"):
        value = call_git_config("--get", setting)
        if value and value.strip():
            if value == "auto":
                break
            return value
    return "#"


def get_abbreviation() -> bool:
    """Get config value rebase.abbreviateCommands"""
    return call_git_config("--type=bool", "--get", "rebase.abbreviateCommands") == "true"


def get_editor() -> str:
    """Get the command for git's editor"""
    # git var falls back to vi itself, except on a dumb terminal
    return call_git("var", "GIT_EDITOR") or "vi"


def git_log(commit: str) -> tuple[str, str] | None:
    """Fetch hash and subject for a single commit"""
    git_output = call_git("log", "--max-count=1", "--format=%H %s", commit)
    if git_output is None:
        return None
    commit, _, subject = git_output.partition(" ")
    return commit, subject


def get_commit_info(revisions: Sequence[str]) -> dict[str, CommitInfo]:
    """Fetch author, date and subject of the commits named by revisions, keyed by revision"""
    output = call_git(
        "log",
        "--no-walk",
        # One unknown commit mustn't cost the information about all others
        "--ignore-missing",
        # Signatures would show up between the lines
        "--no-show-signature",
        # %aN is the name after .mailmap, as git log shows it
        "--format=%H%x00%aN%x00%ad%x00%s",
        "--date=format:%d-%m-%Y",
        "--end-of-options",
        *revisions,
    )
    if output is None:
        return {}
    info_by_hash: dict[str, CommitInfo] = {}
    for line in output.splitlines():
        # The tool should start even if some git config adds lines of its own
        match line.split("\0"):
            case [full_hash, author, date, subject]:
                info_by_hash[full_hash] = CommitInfo(author, date, subject)
            case _:
                pass
    # The todo list names commits by abbreviated hashes
    return {
        revision: info
        for full_hash, info in info_by_hash.items()
        for revision in revisions
        if full_hash.startswith(revision)
    }


def get_base(todo_file: Path) -> Base | None:
    """Get the base commit that todo_file will base on"""
    rebase_dir = todo_file.parent
    done = rebase_dir / "done"
    squash_onto = rebase_dir / "squash-onto"
    onto = rebase_dir / "onto"
    if done.exists():
        label = "HEAD"
        rev = "HEAD"
    elif squash_onto.exists():
        return None
    elif onto.exists():
        label = "onto"
        rev = onto.read_text().strip()
    else:
        return None
    commit_info = git_log(rev)
    if commit_info is None:
        return None
    return Base(label, *commit_info)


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

    try:
        attach_tty()
    except OSError as e:
        parser.exit(1, f"volucra-rebase-tui needs a terminal: {e}\n")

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
    comment = get_comment_string()
    todo = parse_todo(text, comment)
    abbreviate = get_abbreviation()
    base = get_base(todo_file)
    revisions: list[str] = [line.commit for line in todo if isinstance(line, CommitLine)]
    if base is not None:
        revisions.append(base.commit)
    commits = get_commit_info(revisions)
    settings = Settings(comment, abbreviate, get_editor(), parse_help(text, comment))
    with Terminal() as terminal:
        result = run(terminal, State.from_todo(todo), base, commits, settings)
    if result is None:
        return 1
    todo_file.write_text(
        format_todo(result.to_todo(), abbreviate),
        encoding="utf-8",
        errors="surrogateescape",
    )
    return 0
