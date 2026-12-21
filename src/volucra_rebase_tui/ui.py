import curses
import os
import tempfile
import unicodedata
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from time import monotonic
from typing import assert_never

from .model import (
    History,
    Line,
    Prompt,
    State,
    choose_in_prompt,
    clear_selection,
    delete_or_drop,
    drag_to,
    extend_selection,
    highlight,
    highlight_first,
    highlight_in_prompt,
    highlight_last,
    insert_after,
    move_down,
    move_highlight,
    move_prompt_highlight,
    move_to_bottom,
    move_to_top,
    move_up,
    prompt_back,
    replace_all,
    replace_line,
    set_action,
    start_message,
    toggle_selection,
    validate,
)
from .rebase_todo import (
    Action,
    BreakLine,
    Command,
    CommandLine,
    CommitLine,
    TodoLine,
    UnknownLine,
    format_todo,
    parse_todo,
)
from .terminal import Key, Mouse, MouseKind, Terminal, Tick

LONGEST_ACTION = max(len(name) for name in [*Action, *Command])
GUTTER_WIDTH = 2
SHORT_HASH = 7
# Author dates look like 31-12-2026
DATE_WIDTH = 10
# The author column only takes room that the subject doesn't need for git's guideline of 50 characters
PREFERRED_SUBJECT_WIDTH = 50
# In narrow windows, author names keep at least this many columns
MIN_AUTHOR_WIDTH = 8
# Author and date only show when this much room stays for the subject
MIN_SUBJECT_WIDTH = 20

# The gutter, the action column and a short hash
MIN_WIDTH = GUTTER_WIDTH + LONGEST_ACTION + 1 + SHORT_HASH
# One line, the base line and the status line
MIN_HEIGHT = 3
TOO_SMALL = "Window too small"

# Characters outside ASCII, by their Unicode names
SELECTION_MARK = "\N{LEFT HALF BLOCK}"
SEPARATOR = "\N{MIDDLE DOT}"
UP_ARROW = "\N{UPWARDS ARROW}"
DOWN_ARROW = "\N{DOWNWARDS ARROW}"
RIGHT_ARROW = "\N{RIGHTWARDS ARROW}"
ELLIPSIS = "\N{HORIZONTAL ELLIPSIS}"

# Milliseconds between two steps of auto-scroll during a drag
SCROLL_INTERVAL = 50
# Milliseconds within which a second press on the same line makes a double-click
DOUBLE_CLICK_INTERVAL = 400

# Color codes
SELECTED = 1

COMMANDS: dict[str, Callable[[State], State]] = {
    "up": lambda state: move_highlight(state, -1),
    "k": lambda state: move_highlight(state, -1),
    "down": lambda state: move_highlight(state, 1),
    "j": lambda state: move_highlight(state, 1),
    "home": highlight_first,
    "end": highlight_last,
    "shift+up": lambda state: extend_selection(state, -1),
    "shift+down": lambda state: extend_selection(state, 1),
    " ": toggle_selection,
    "esc": clear_selection,
    "[": move_up,
    "alt+up": move_up,
    "]": move_down,
    "alt+down": move_down,
    "{": move_to_top,
    "alt+home": move_to_top,
    "}": move_to_bottom,
    "alt+end": move_to_bottom,
    "p": lambda state: set_action(state, Action.PICK),
    "r": lambda state: set_action(state, Action.REWORD),
    "e": lambda state: set_action(state, Action.EDIT),
    "s": lambda state: set_action(state, Action.SQUASH),
    "f": lambda state: set_action(state, Action.FIXUP),
    "d": delete_or_drop,
    "b": lambda state: insert_after(state, [BreakLine()]),
}

# The keys that mark fixups which keep their message, with the action each sets
MESSAGE_KEYS = {"C": Action.FIXUP_KEEP_MESSAGE, "c": Action.FIXUP_EDIT_MESSAGE}

# The keys that insert command lines written in git's editor, with the command each inserts
INSERT_KEYS = {
    "x": Command.EXEC,
    "l": Command.LABEL,
    "t": Command.RESET,
    "m": Command.MERGE,
    "u": Command.UPDATE_REF,
}

# What follows each command word, as git's todo help describes it
COMMAND_USAGE = {
    Command.EXEC: "<command>",
    Command.LABEL: "<label>",
    Command.RESET: "<label>",
    Command.MERGE: "[-C <commit> | -c <commit>] <label> [# <oneline>]",
    Command.UPDATE_REF: "<ref>",
}

# The comment above the list that v opens in git's editor when the todo file has no help from git
TODO_HELP = (
    "Commands:",
    "p, pick <commit> = use the commit",
    "r, reword <commit> = use the commit, but edit its message",
    "e, edit <commit> = use the commit, but stop to amend it",
    "s, squash <commit> = meld into the previous commit and combine the messages",
    "f, fixup [-C | -c] <commit> = meld into the previous commit and keep its message;",
    "                    -C keeps the message of this commit instead, -c edits it",
    "x, exec <command> = run the command in the shell",
    "b, break = stop here",
    "d, drop <commit> = remove the commit",
    "l, label <label> = give the current HEAD a name",
    "t, reset <label> = reset HEAD to the label",
    "m, merge [-C <commit> | -c <commit>] <label> [# <oneline>]",
    "        = merge the label into HEAD, with the message of the -C or -c commit",
    "u, update-ref <ref> = update the ref to this point at the end of the rebase",
    "",
    "The lines run from top to bottom. A removed commit line drops that commit.",
)

# Keys and what they do, as the help screen lists them
HELP: list[tuple[str, str]] = [
    (f"{UP_ARROW}/{DOWN_ARROW}, k/j", "Move the highlight"),
    ("PgUp/PgDn", "Move the highlight by a page"),
    ("Home/End", "Move the highlight to the first / last line"),
    ("Click", "Highlight a line"),
    ("Click in the gutter", "Toggle the line in the selection"),
    ("Double-click", "Toggle the line in the selection"),
    ("Wheel", "Move the highlight"),
    (f"Shift+{UP_ARROW}/{DOWN_ARROW}", "Extend the selection"),
    ("Space", "Toggle the highlighted line in the selection"),
    ("Esc", "Clear the selection; during a drag, cancel the drag"),
    (f"[ / ], Alt+{UP_ARROW}/{DOWN_ARROW}", "Move the selection, or the highlighted line, up / down"),
    ("{ / }, Alt+Home/End", "Move the selection, or the highlighted line, to the top / bottom"),
    ("Drag", "Move the dragged line, or the selection if it is selected"),
    ("p r e s f", "Set pick, reword, edit, squash, fixup"),
    ("C / c", "Set fixup -C / fixup -c, with a message prompt for several commits"),
    ("Enter, double-click", "In a message prompt, keep the message of the highlighted commit"),
    ("Ctrl+Z / Esc", "In a message prompt, step back / cancel"),
    ("d", "Set drop, or delete a line that isn't a commit"),
    ("b", "Insert a break after the highlighted line"),
    ("x l t m u", "Insert exec, label, reset, merge, update-ref lines after the highlight"),
    ("Enter on a command", "Edit an exec, label, reset, merge or update-ref line in git's editor"),
    (f"Enter, {RIGHT_ARROW}", "Show the highlighted commit with git show"),
    ("v", "Edit the whole list as text in git's editor"),
    ("Ctrl+Z / Ctrl+Y", "Undo / redo"),
    ("?", "Show this help"),
    ("q", "Write the todo list and start the rebase"),
    ("a, Ctrl+C", "Abort the rebase"),
]


@dataclass(frozen=True)
class Base:
    label: str
    commit: str
    subject: str


@dataclass(frozen=True)
class CommitInfo:
    """What git log tells about a commit"""

    author: str
    # The author date as DD-MM-YYYY
    date: str
    subject: str


@dataclass(frozen=True)
class Settings:
    """What the tool takes from git besides the todo list and the base"""

    # The string that starts a comment line
    comment: str
    # Whether the todo list uses short commands, from rebase.abbreviateCommands
    abbreviate: bool
    # The command that starts git's editor
    editor: str
    # The help git wrote into the todo file as comment lines, or "" if there was none
    todo_help: str


@dataclass(frozen=True)
class Drag:
    """A line held down by the left button"""

    line_id: int
    row: int
    preview: State | None = None


@dataclass(frozen=True)
class Click:
    """A press of the left button on a line, at a time in seconds from monotonic"""

    line_id: int
    time: float


def is_double_click(previous: Click | None, click: Click) -> bool:
    """Whether click follows previous on the same line soon enough to make a double-click"""
    return (
        previous is not None
        and previous.line_id == click.line_id
        and click.time - previous.time <= DOUBLE_CLICK_INTERVAL / 1000
    )


def selected_attributes() -> int:
    """Return the attributes that selected lines should have"""
    return curses.color_pair(SELECTED) if curses.has_colors() else curses.A_BOLD


def author_column_width(commits: Mapping[str, CommitInfo], width: int) -> int | None:
    """The width of the author column on a screen width wide, or None if author and date don't fit"""
    if not commits:
        return None
    longest = max(text_width(info.author) for info in commits.values())
    # What the other columns leave for the author, the space after it and the subject
    room = width - (GUTTER_WIDTH + LONGEST_ACTION + 1 + SHORT_HASH + 1 + DATE_WIDTH + 1)
    author_width = min(longest, max(MIN_AUTHOR_WIDTH, room - 1 - PREFERRED_SUBJECT_WIDTH))
    return author_width if room - 1 - author_width >= MIN_SUBJECT_WIDTH else None


def char_width(char: str) -> int:
    """The number of terminal cells that char takes"""
    # Combining marks, and joiners like those in some emoji, go onto the character before them
    if unicodedata.category(char) in ("Mn", "Me", "Cf"):
        return 0
    # Wide and fullwidth characters, such as CJK and most emoji
    return 2 if unicodedata.east_asian_width(char) in ("W", "F") else 1


def text_width(text: str) -> int:
    """The number of terminal cells that text takes"""
    return sum(char_width(char) for char in text)


def cut(text: str, width: int) -> str:
    """The longest start of text that takes at most width cells"""
    used = 0
    for index, char in enumerate(text):
        used += char_width(char)
        if used > width:
            return text[:index]
    return text


def clip(text: str, width: int) -> str:
    """text cut off or padded with spaces to width cells"""
    text = cut(text, width)
    # Without the second half of a wide character, one cell stays free
    return text + " " * (width - text_width(text))


def fit(text: str, width: int) -> str:
    """text cut off with an ellipsis or padded with spaces to width cells"""
    if text_width(text) > width:
        text = cut(text, width - 1) + ELLIPSIS
    return clip(text, width)


def commit_text(
    label: str, commit: str, info: CommitInfo | None, subject: str, author_width: int | None
) -> str:
    """The columns for commit with label as its action, and author and date if author_width is given"""
    columns = [f"{label:<{LONGEST_ACTION}}", clip(commit, SHORT_HASH)]
    if author_width is not None:
        author, date = ("", "") if info is None else (info.author, info.date)
        columns += [fit(author, author_width), f"{date:<{DATE_WIDTH}}"]
    return " ".join([*columns, subject])


def row_text(line: TodoLine, commits: Mapping[str, CommitInfo], author_width: int | None) -> str:
    """Return the text to be rendered for 'line', with author and date if author_width is given"""
    match line:
        case CommitLine():
            info = commits.get(line.commit)
            # git log has the whole subject, whatever rebase.instructionFormat put into the todo file
            subject = line.text.removeprefix("#").lstrip() if info is None else info.subject
            return commit_text(line.action.value, line.commit, info, subject, author_width)
        case CommandLine():
            command = line.command
            text = line.text
            return f"{command.value:<{LONGEST_ACTION}} {text}"
        case BreakLine() | UnknownLine():
            return format_todo([line], abbreviate=False).rstrip("\n")
        case _:
            assert_never(line)


def scroll_offset(offset: int, index: int, rows: int, total: int) -> int:
    """The first line to show, as near offset as possible, with the line at index among rows lines"""
    if index < offset:
        return index
    if index >= offset + rows:
        return index - rows + 1
    return max(0, min(offset, total - rows))


def view_offset(offset: int, state: State, rows: int, base: Base | None) -> int:
    """The first line to show, as near offset as possible, with the highlight of state among rows lines"""
    number_of_lines = len(state.lines) if base is None else len(state.lines) + 1
    index = 0 if state.highlight is None else state.index_of(state.highlight)
    offset = scroll_offset(offset, index, rows, number_of_lines)
    if base is not None and index == len(state.lines) - 1:
        # On the oldest line, allow scroll so the base line becomes visible
        offset = scroll_offset(offset, index + 1, rows, number_of_lines)
    return offset


def autoscroll_offset(offset: int, row: int, rows: int, total: int) -> int:
    """The offset after one auto-scroll step with the pointer at row, out of total lines"""
    if row <= 0:
        offset -= 1
    elif row >= rows - 1:
        offset += 1
    return max(0, min(offset, total - rows))


def drop_position(offset: int, row: int, rows: int) -> int:
    """Where a dragged line lands with the pointer at row"""
    # Below the list rows, the line stays on the last one
    return offset + min(row, rows - 1)


def highlighted_line(state: State) -> Line | None:
    """The line under the highlight of state, or None without a highlight"""
    if state.highlight is None:
        return None
    return state.lines[state.index_of(state.highlight)]


def item_file_text(command: Command, texts: Sequence[str], comment: str) -> str:
    """The text of the file in which the user writes texts for command lines in git's editor"""
    header = (
        f"{comment} Each line that isn't empty becomes its own {command} line:\n"
        f"{comment}     {command} {COMMAND_USAGE[command]}\n"
        f"{comment} Lines starting with {comment} are ignored and an empty file cancels.\n"
    )
    return header + "".join(f"{text}\n" for text in texts)


def items_from_file(text: str, comment: str) -> list[str]:
    """The texts that the user wrote in the text of an item file, in the order written"""
    lines = (line.strip() for line in text.splitlines())
    return [line for line in lines if line and not line.startswith(comment)]


def edit_text(terminal: Terminal, settings: Settings, name: str, text: str) -> str | None:
    """text after the user edits it in git's editor in a file called name, or None if the editor fails"""
    with tempfile.TemporaryDirectory(prefix="volucra-rebase-tui-") as directory:
        path = Path(directory, name)
        path.write_text(text, encoding="utf-8", errors="surrogateescape")
        # Like git, run the editor through the shell, as it may come with arguments
        status = terminal.run_program(["sh", "-c", f'{settings.editor} "$@"', settings.editor, str(path)])
        if status != 0:
            return None
        try:
            return path.read_text(encoding="utf-8", errors="surrogateescape")
        except OSError:
            # The editor removed the file
            return None


def write_commands(
    terminal: Terminal, settings: Settings, command: Command, texts: Sequence[str]
) -> list[CommandLine]:
    """The command lines the user writes in git's editor, starting from texts; none if the user cancels"""
    text = edit_text(terminal, settings, f"{command}.txt", item_file_text(command, texts, settings.comment))
    if text is None:
        return []
    return [CommandLine(command, item) for item in items_from_file(text, settings.comment)]


def default_todo_help(comment: str) -> str:
    """The comment lines of TODO_HELP, starting with comment"""
    lines = [*TODO_HELP, f"Lines starting with {comment} are ignored."]
    # An empty line becomes a bare comment string, without a trailing space
    return "".join(f"{comment} {line}".rstrip() + "\n" for line in lines)


def todo_file_text(todo: Sequence[TodoLine], settings: Settings) -> str:
    """The text of the file in which the user edits todo, given in file order, in git's editor"""
    # git's own help matches the installed version of git
    todo_help = settings.todo_help or default_todo_help(settings.comment)
    return todo_help + "\n" + format_todo(todo, settings.abbreviate)


def pager_environment(environment: Mapping[str, str]) -> dict[str, str]:
    """environment for git show, so that less waits for q even when the commit fits on the screen"""
    # Without LESS, git sets it to FRX, and F quits less at once when the output fits
    return {"LESS": "R", **environment}


def line_at(state: State, offset: int, rows: int, row: int) -> int | None:
    """The id of the line shown at row, or None for the base line, empty rows and the status line"""
    index = offset + row
    if row >= rows or index >= len(state.lines):
        return None
    return state.lines[index].id


def draw_status_line(screen: curses.window, state: State, status_message: str) -> None:
    """Draw the status at the bottom of the screen"""
    height, width = screen.getmaxyx()
    available = width - 1
    num_selected = len(state.selection)
    selection_count = f"{num_selected} selected {SEPARATOR} " if num_selected else ""
    right = f"{selection_count}? help"
    left = status_message[: max(0, available - len(right) - 1)]
    status_line = left.ljust(available - len(right)) + right
    screen.addnstr(height - 1, 0, status_line, available, curses.A_DIM)
    if status_message:
        screen.addnstr(height - 1, 0, left, available, curses.A_BOLD)


def too_small(screen: curses.window) -> bool:
    """Whether screen is smaller than MIN_WIDTH by MIN_HEIGHT"""
    height, width = screen.getmaxyx()
    return height < MIN_HEIGHT or width < MIN_WIDTH


def draw_too_small(screen: curses.window) -> None:
    """Present a message that the window is too small"""
    screen.erase()
    width = screen.getmaxyx()[1]
    # Row 0 can be the last row, whose last cell curses can't write
    screen.addnstr(0, 0, TOO_SMALL, width - 1)
    screen.refresh()


def draw(
    screen: curses.window,
    state: State,
    offset: int,
    message: str,
    base: Base | None,
    commits: Mapping[str, CommitInfo],
    focus: tuple[int, ...] | None = None,
) -> None:
    """Present state on screen, with the lines outside focus dimmed if focus is given"""
    if too_small(screen):
        draw_too_small(screen)
        return
    screen.erase()
    height, width = screen.getmaxyx()
    rows = height - 1
    author_width = author_column_width(commits, width)
    for row, line in enumerate(state.lines[offset : offset + rows]):
        attributes = 0
        if state.highlight == line.id:
            attributes |= curses.A_REVERSE
        if focus is not None and line.id not in focus:
            attributes |= curses.A_DIM
        if line.id in state.selection:
            attributes |= selected_attributes()
            screen.addnstr(row, 0, SELECTION_MARK, GUTTER_WIDTH, selected_attributes())
        # The text fills the row, for the highlight bar, but mustn't wrap onto the next one
        text = clip(row_text(line.todo, commits, author_width), width - GUTTER_WIDTH)
        # addnstr counts characters, which can be more or fewer than cells
        screen.addnstr(row, GUTTER_WIDTH, text, len(text), attributes)
    # Draw a base dimmed if given and it should be shown with the current offset.
    if base is not None and 0 <= (base_row := (len(state.lines) - offset)) < rows:
        info = commits.get(base.commit)
        text = commit_text(base.label, base.commit, info, base.subject, author_width)
        text = cut(text, width - GUTTER_WIDTH)
        screen.addnstr(base_row, GUTTER_WIDTH, text, len(text), curses.A_DIM)
    draw_status_line(screen, state, message)
    screen.refresh()


def draw_help(screen: curses.window) -> None:
    """Present key bindings on screen"""
    if too_small(screen):
        draw_too_small(screen)
        return
    screen.erase()
    height, width = screen.getmaxyx()
    rows = max(0, height - 3)
    key_width = max(len(keys) for keys, _ in HELP)
    screen.addnstr(0, 0, "Key bindings", width - 1, curses.A_BOLD)
    for row, (keys, description) in enumerate(HELP[:rows], start=2):
        screen.addnstr(row, 0, f"{keys:<{key_width}}  {description}", width - 1)
    hidden = len(HELP) - rows
    more = f"{hidden} more, enlarge the window {SEPARATOR} " if hidden > 0 else ""
    screen.addnstr(height - 1, 0, f"{more}q, Esc or ? closes the help", width - 1, curses.A_DIM)
    screen.refresh()


def show_help(terminal: Terminal) -> None:
    """Show the key bindings until the user closes the help"""
    while True:
        draw_help(terminal.screen)
        match terminal.read_event():
            case Key("q") | Key("esc") | Key("?"):
                return
            case _:
                pass


def confirm(
    terminal: Terminal,
    state: State,
    offset: int,
    question: str,
    base: Base | None,
    commits: Mapping[str, CommitInfo],
) -> bool:
    """Whether the user answers question with yes"""
    while True:
        draw(terminal.screen, state, offset, question, base, commits)
        match terminal.read_event():
            case Key("y"):
                return True
            case Key():
                return False
            case _:
                pass


def prompt_question(prompt: Prompt) -> str:
    """The question the status line asks in prompt"""
    count = len(prompt.chains)
    progress = f" ({len(prompt.states)} of {count})" if count > 1 else ""
    return f"Keep which message{progress}? Enter chooses, Esc cancels"


def run_prompt(
    terminal: Terminal, prompt: Prompt, offset: int, base: Base | None, commits: Mapping[str, CommitInfo]
) -> State | None:
    """The state once the user has answered prompt and the ones after it, or None if the user cancels"""
    click: Click | None = None
    while True:
        # The list shows the prompt's highlight in place of its own
        shown = replace(prompt.state, highlight=prompt.highlight)
        rows = terminal.screen.getmaxyx()[0] - 1
        offset = view_offset(offset, shown, rows, base)
        question = prompt_question(prompt)
        draw(terminal.screen, shown, offset, question, base, commits, prompt.chain.members)
        choose = False
        match terminal.read_event():
            case Key("up") | Key("k") | Mouse(MouseKind.WHEEL_UP, _, _):
                prompt = move_prompt_highlight(prompt, -1)
            case Key("down") | Key("j") | Mouse(MouseKind.WHEEL_DOWN, _, _):
                prompt = move_prompt_highlight(prompt, 1)
            case Key("enter"):
                choose = True
            case Mouse(MouseKind.PRESS, row, _) if not too_small(terminal.screen):
                line_id = line_at(prompt.state, offset, rows, row)
                # A press anywhere else ends a double-click
                last_click, click = click, None
                if line_id is not None and line_id in prompt.chain.members:
                    click = Click(line_id, monotonic())
                    prompt = highlight_in_prompt(prompt, line_id)
                    choose = is_double_click(last_click, click)
            case Key("ctrl+z"):
                previous = prompt_back(prompt)
                if previous is None:
                    return None
                prompt = previous
            case Key("esc"):
                return None
            case Key("?"):
                show_help(terminal)
            case _:
                pass
        if choose:
            # Each double-click chooses once
            click = None
            result = choose_in_prompt(prompt)
            if isinstance(result, State):
                return result
            prompt = result


def run(
    terminal: Terminal,
    state: State,
    base: Base | None,
    commits: Mapping[str, CommitInfo],
    settings: Settings,
) -> State | None:
    """The state after the user has edited state, or None if the user aborts"""
    history = History(state)

    if curses.has_colors():
        curses.start_color()
        curses.use_default_colors()
        curses.init_pair(SELECTED, curses.COLOR_CYAN, -1)

    offset = 0
    message = ""
    drag: Drag | None = None
    click: Click | None = None
    while True:
        state = history.current
        rows = terminal.screen.getmaxyx()[0] - 1
        number_of_lines = len(state.lines) if base is None else len(state.lines) + 1
        shown = state
        timeout = None
        if drag is not None and drag.preview is not None:
            # The view stays still while dragging, unless the pointer is on an edge
            shown = drag.preview
            scrolled = autoscroll_offset(offset, drag.row, rows, number_of_lines)
            if scrolled != offset and not too_small(terminal.screen):
                timeout = SCROLL_INTERVAL
        else:
            offset = view_offset(offset, state, rows, base)
        draw(terminal.screen, shown, offset, message, base, commits)
        event = terminal.read_event(timeout)
        message = ""
        match event:
            case Mouse(MouseKind.MOVE, row, _) if drag is not None and not too_small(terminal.screen):
                # The drag starts once the pointer leaves the row of the press
                if drag.preview is not None or row != drag.row:
                    position = drop_position(offset, row, rows)
                    drag = Drag(drag.line_id, row, drag_to(state, drag.line_id, position))
                    # A drag is no click
                    click = None
            case Tick() if drag is not None and drag.preview is not None:
                # The list moves under the pointer, and the line with it
                offset = autoscroll_offset(offset, drag.row, rows, number_of_lines)
                position = drop_position(offset, drag.row, rows)
                drag = replace(drag, preview=drag_to(state, drag.line_id, position))
            # A press during a drag means the release got lost
            case Mouse(MouseKind.RELEASE | MouseKind.PRESS, _, _) if drag is not None:
                if drag.preview is not None:
                    history.apply(drag.preview)
                drag = None
            case Key("esc") if drag is not None:
                drag = None
            case _ if drag is not None:
                pass  # Other input waits until the drag ends
            case Key("q"):
                message = validate(state)
                if message is None:
                    return state
            case Key("a") | Key("ctrl+c"):
                if confirm(terminal, state, offset, "Abort the rebase? y/n", base, commits):
                    return None
            case Key("?"):
                show_help(terminal)
            case Key("pageup"):
                history.apply(move_highlight(state, -rows))
            case Key("pagedown"):
                history.apply(move_highlight(state, rows))
            case Key("ctrl+z"):
                history.undo()
            case Key("ctrl+y"):
                history.redo()
            case Key("enter") | Key("right") if (line := highlighted_line(state)) is not None:
                match line.todo:
                    case CommitLine(commit=commit):
                        terminal.run_program(["git", "show", commit], pager_environment(os.environ))
                    case CommandLine(command, text) if event == Key("enter"):
                        if lines := write_commands(terminal, settings, command, [text]):
                            history.apply(replace_line(state, line.id, lines))
                    case _:
                        pass
            case Key(name) if name in INSERT_KEYS:
                if lines := write_commands(terminal, settings, INSERT_KEYS[name], []):
                    history.apply(insert_after(state, lines))
            case Key("v"):
                # With git's name for the file, editors highlight it like a todo list
                text = edit_text(
                    terminal, settings, "git-rebase-todo", todo_file_text(state.to_todo(), settings)
                )
                if text is not None:
                    history.apply(replace_all(state, parse_todo(text, settings.comment)))
            case Key(name) if name in COMMANDS:
                history.apply(COMMANDS[name](state))
            case Key(name) if name in MESSAGE_KEYS:
                result = start_message(state, MESSAGE_KEYS[name])
                if isinstance(result, Prompt):
                    result = run_prompt(terminal, result, offset, base, commits)
                # The whole operation is one undo step
                if result is not None:
                    history.apply(result)
            case Mouse(MouseKind.WHEEL_UP | MouseKind.WHEEL_DOWN, _, _):
                delta = -1 if event.kind is MouseKind.WHEEL_UP else 1
                history.apply(move_highlight(state, delta))
            case Mouse(MouseKind.PRESS, row, column):
                # Prevent mouse actions when results are invisible
                if too_small(terminal.screen):
                    continue

                line_id = line_at(state, offset, rows, row)
                # A press anywhere else ends a double-click
                last_click, click = click, None
                if line_id is None:
                    continue
                if column < GUTTER_WIDTH:
                    history.apply(toggle_selection(state, line_id))
                    continue
                click = Click(line_id, monotonic())
                if is_double_click(last_click, click):
                    # Each double-click toggles once
                    click = None
                    history.apply(toggle_selection(state, line_id))
                else:
                    history.apply(highlight(state, line_id))
                    drag = Drag(line_id, row)
            case _:
                pass
