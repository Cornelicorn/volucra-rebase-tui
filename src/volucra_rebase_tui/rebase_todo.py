from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import NewType, assert_never

CommitHash = NewType("CommitHash", str)


class Action(StrEnum):
    PICK = "pick"
    REWORD = "reword"
    EDIT = "edit"
    SQUASH = "squash"
    FIXUP = "fixup"
    FIXUP_EDIT_MESSAGE = "fixup -c"
    FIXUP_KEEP_MESSAGE = "fixup -C"
    DROP = "drop"

    def get_string(self, abbreviate: bool) -> str:
        return self.value if not abbreviate else ACTION_SHORTNAMES[self]

    @property
    def is_fixup(self) -> bool:
        return self in (Action.FIXUP, Action.FIXUP_EDIT_MESSAGE, Action.FIXUP_KEEP_MESSAGE)


ACTION_SHORTNAMES_REVERSE: dict[str, Action] = {
    "p": Action.PICK,
    "r": Action.REWORD,
    "e": Action.EDIT,
    "s": Action.SQUASH,
    "f": Action.FIXUP,
    "f -c": Action.FIXUP_EDIT_MESSAGE,
    "f -C": Action.FIXUP_KEEP_MESSAGE,
    "d": Action.DROP,
}
ACTION_SHORTNAMES = {action: short for short, action in ACTION_SHORTNAMES_REVERSE.items()}
ACTION_BY_WORD = {a.value: a for a in Action} | ACTION_SHORTNAMES_REVERSE
FIXUP_FLAGS = {
    "-C": Action.FIXUP_KEEP_MESSAGE,
    "-c": Action.FIXUP_EDIT_MESSAGE,
}


@dataclass(frozen=True)
class CommitLine:
    action: Action
    commit: CommitHash
    text: str


class Command(StrEnum):
    EXEC = "exec"
    LABEL = "label"
    RESET = "reset"
    MERGE = "merge"
    UPDATE_REF = "update-ref"

    def get_string(self, abbreviate: bool) -> str:
        return self.value if not abbreviate else COMMAND_SHORTNAMES[self]


COMMAND_SHORTNAMES_REVERSE: dict[str, Command] = {
    "x": Command.EXEC,
    "l": Command.LABEL,
    "t": Command.RESET,
    "m": Command.MERGE,
    "u": Command.UPDATE_REF,
}
COMMAND_SHORTNAMES = {command: short for short, command in COMMAND_SHORTNAMES_REVERSE.items()}
COMMAND_BY_WORD = {c.value: c for c in Command} | COMMAND_SHORTNAMES_REVERSE


@dataclass(frozen=True)
class CommandLine:
    command: Command
    text: str


@dataclass(frozen=True)
class BreakLine:
    pass


@dataclass(frozen=True)
class UnknownLine:
    text: str


type TodoLine = CommitLine | CommandLine | BreakLine | UnknownLine


def _split_word(text: str) -> tuple[str, str]:
    parts = text.split(maxsplit=1)
    if not parts:
        return "", ""
    if len(parts) == 1:
        return parts[0], ""
    return parts[0], parts[1]


def parse_line(line: str, comment_char: str) -> TodoLine | None:
    if not line.strip():
        return None

    if line.lstrip().startswith(comment_char):
        return None

    verb, rest = _split_word(line)
    if verb in ("b", "break"):
        return BreakLine()

    # Check if this is a CommitLine
    if verb in ACTION_BY_WORD:
        action = ACTION_BY_WORD[verb]
        # fixup can carry -C or -c before the hash
        if action is Action.FIXUP:
            flag, after_flag = _split_word(rest)
            if flag in FIXUP_FLAGS:
                action = FIXUP_FLAGS[flag]
                rest = after_flag
        commit, text = _split_word(rest)
        if not commit:
            return UnknownLine(line)
        return CommitLine(action, CommitHash(commit), text)

    # Check if this is a CommandLine
    if verb in COMMAND_BY_WORD:
        command = COMMAND_BY_WORD[verb]
        return CommandLine(command, rest)

    # We got a verb but we don't know it, treat as unknown line
    return UnknownLine(line)


def parse_todo(text: str, comment_char: str) -> list[TodoLine]:
    return [parsed for line in text.splitlines() if (parsed := parse_line(line, comment_char)) is not None]


def parse_help(text: str, comment_char: str) -> str:
    """The comment lines at the end of text, where git writes its help, or "" if there are none"""
    help_lines: list[str] = []
    for line in reversed(text.rstrip().splitlines()):
        # A blank line separates the help from the list, which can hold comments of its own
        if not line.lstrip().startswith(comment_char):
            break
        help_lines.append(line)
    return "".join(f"{line}\n" for line in reversed(help_lines))


def format_todo(lines: Sequence[TodoLine], abbreviate: bool) -> str:
    ret: list[str] = []
    for line in lines:
        match line:
            case CommitLine():
                ret.append(f"{line.action.get_string(abbreviate)} {line.commit} {line.text}")
            case CommandLine():
                ret.append(f"{line.command.get_string(abbreviate)} {line.text}")
            case BreakLine():
                ret.append("b" if abbreviate else "break")
            case UnknownLine():
                ret.append(line.text)
            case _:
                assert_never(line)
    out = "\n".join(ret)
    out += "\n"
    return out
