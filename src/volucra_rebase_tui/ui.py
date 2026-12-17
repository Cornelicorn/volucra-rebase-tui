import curses
from collections.abc import Callable
from dataclasses import dataclass
from typing import assert_never

from .model import (
    History,
    State,
    clear_selection,
    delete_or_drop,
    extend_selection,
    highlight_first,
    highlight_last,
    insert_after,
    move_down,
    move_highlight,
    move_to_bottom,
    move_to_top,
    move_up,
    set_action,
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
)
from .terminal import Key, Terminal

LONGEST_ACTION = max(len(name) for name in [*Action, *Command])
GUTTER_WIDTH = 2
SHORT_HASH = 7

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

# Keys and what they do, as the help screen lists them
HELP: list[tuple[str, str]] = [
    (f"{UP_ARROW}/{DOWN_ARROW}, k/j", "Move the highlight"),
    ("PgUp/PgDn", "Move the highlight by a page"),
    ("Home/End", "Move the highlight to the first / last line"),
    (f"Shift+{UP_ARROW}/{DOWN_ARROW}", "Extend the selection"),
    ("Space", "Toggle the highlighted line in the selection"),
    ("Esc", "Clear the selection"),
    (f"[ / ], Alt+{UP_ARROW}/{DOWN_ARROW}", "Move the selection, or the highlighted line, up / down"),
    ("{ / }, Alt+Home/End", "Move the selection, or the highlighted line, to the top / bottom"),
    ("p r e s f", "Set pick, reword, edit, squash, fixup"),
    ("d", "Set drop, or delete a line that isn't a commit"),
    ("b", "Insert a break after the highlighted line"),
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


def selected_attributes() -> int:
    """Return the attributes that selected lines should have"""
    return curses.color_pair(SELECTED) if curses.has_colors() else curses.A_BOLD


def row_text(line: TodoLine) -> str:
    """Return the text to be rendered for 'line'"""
    match line:
        case CommitLine():
            action = line.action
            commit = line.commit
            subject = line.text.removeprefix("#").lstrip()
            return f"{action.value:<{LONGEST_ACTION}} {commit[:SHORT_HASH]} {subject}"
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


def draw(screen: curses.window, state: State, offset: int, message: str, base: Base | None) -> None:
    """Present state on screen"""
    if too_small(screen):
        draw_too_small(screen)
        return
    screen.erase()
    height, width = screen.getmaxyx()
    rows = height - 1
    for row, line in enumerate(state.lines[offset : offset + rows]):
        attributes = 0
        if state.highlight == line.id:
            attributes |= curses.A_REVERSE
        if line.id in state.selection:
            attributes |= selected_attributes()
            screen.addnstr(row, 0, SELECTION_MARK, GUTTER_WIDTH, selected_attributes())
        text = row_text(line.todo).ljust(width - GUTTER_WIDTH)
        screen.addnstr(row, GUTTER_WIDTH, text, width - GUTTER_WIDTH, attributes)
    # Draw a base dimmed if given and it should be shown with the current offset.
    if base is not None and 0 <= (base_row := (len(state.lines) - offset)) < rows:
        screen.addnstr(
            base_row,
            GUTTER_WIDTH,
            f"{base.label:<{LONGEST_ACTION}} {base.commit[:SHORT_HASH]} {base.subject}",
            width - GUTTER_WIDTH,
            curses.A_DIM,
        )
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


def confirm(terminal: Terminal, state: State, offset: int, question: str, base: Base | None) -> bool:
    """Whether the user answers question with yes"""
    while True:
        draw(terminal.screen, state, offset, question, base)
        match terminal.read_event():
            case Key("y"):
                return True
            case Key():
                return False
            case _:
                pass


def run(terminal: Terminal, state: State, base: Base | None) -> State | None:
    """The state after the user has edited state, or None if the user aborts"""
    history = History(state)

    if curses.has_colors():
        curses.start_color()
        curses.use_default_colors()
        curses.init_pair(SELECTED, curses.COLOR_CYAN, -1)

    offset = 0
    message = ""
    while True:
        state = history.current
        rows = terminal.screen.getmaxyx()[0] - 1
        index = 0 if state.highlight is None else state.index_of(state.highlight)
        # calculate which section of lines to show given the current highlight
        number_of_lines = len(state.lines) if base is None else len(state.lines) + 1
        offset = scroll_offset(offset, index, rows, number_of_lines)
        if base is not None and index == len(state.lines) - 1:
            # On the oldest line, allow scroll so the base line becomes visible
            offset = scroll_offset(offset, index + 1, rows, number_of_lines)
        draw(terminal.screen, state, offset, message, base)
        event = terminal.read_event()
        message = ""
        match event:
            case Key("q"):
                message = validate(state)
                if message is None:
                    return state
            case Key("a") | Key("ctrl+c"):
                if confirm(terminal, state, offset, "Abort the rebase? y/n", base):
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
            case Key(name) if name in COMMANDS:
                history.apply(COMMANDS[name](state))
            case _:
                pass
