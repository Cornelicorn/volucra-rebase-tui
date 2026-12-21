import curses
import dataclasses
import os
import unicodedata
import unittest
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import cast
from unittest.mock import patch

from volucra_rebase_tui import model
from volucra_rebase_tui.model import State
from volucra_rebase_tui.rebase_todo import (
    Action,
    BreakLine,
    Command,
    CommandLine,
    CommitHash,
    CommitLine,
    TodoLine,
    UnknownLine,
    format_todo,
    parse_todo,
)
from volucra_rebase_tui.terminal import Event, Key, Mouse, MouseKind, Resize, Terminal, Tick, Unknown
from volucra_rebase_tui.ui import (
    DOUBLE_CLICK_INTERVAL,
    ELLIPSIS,
    GUTTER_WIDTH,
    HELP,
    MIN_HEIGHT,
    MIN_WIDTH,
    SCROLL_INTERVAL,
    TOO_SMALL,
    Base,
    CommitInfo,
    Settings,
    author_column_width,
    autoscroll_offset,
    char_width,
    clip,
    cut,
    drop_position,
    fit,
    item_file_text,
    items_from_file,
    line_at,
    pager_environment,
    row_text,
    run,
    scroll_offset,
    text_width,
    todo_file_text,
)

BASE = Base("onto", "9876543210fedcba", "Base subject")
WHEEL_UP = Mouse(MouseKind.WHEEL_UP, 0, 10)
WHEEL_DOWN = Mouse(MouseKind.WHEEL_DOWN, 0, 10)


def press(row: int, column: int = 10) -> Mouse:
    """A press of the left button at row and column."""
    return Mouse(MouseKind.PRESS, row, column)


def move(row: int, column: int = 10) -> Mouse:
    """A move to row and column with a button held."""
    return Mouse(MouseKind.MOVE, row, column)


def release(row: int, column: int = 10) -> Mouse:
    """A release of the left button at row and column."""
    return Mouse(MouseKind.RELEASE, row, column)


def click(row: int, column: int = 10) -> list[Mouse]:
    """A press and release of the left button at row and column."""
    return [press(row, column), release(row, column)]


def make_state(texts: Sequence[str], at: int = 0, selection: Iterable[int] = ()) -> State:
    """A state with texts as todo lines in screen order, newest first, whose ids are their positions.

    The line at position `at` is highlighted, as if the highlight had just moved there.
    """
    state = State.from_todo(parse_todo("\n".join(reversed(texts)), "#"))
    if not texts:
        return state
    ids = frozenset(selection)
    return dataclasses.replace(state, highlight=at, anchor=at, selection=ids, range_base=ids)


def commits(count: int, at: int = 0, selection: Iterable[int] = (), action: str = "pick") -> State:
    """A state with count commits, "subject 00" at the top, whose short hashes are like "0000000"."""
    return make_state([f"{action} {i:07d}abcdef subject {i:02d}" for i in range(count)], at, selection)


def index_of_highlight(state: State | None) -> int:
    """The screen position of the highlighted line in state."""
    assert state is not None and state.highlight is not None
    return state.index_of(state.highlight)


@dataclass(frozen=True)
class Shown:
    """What the screen showed: the text of every row, and the text and attributes of every cell."""

    rows: tuple[str, ...]
    attributes: tuple[tuple[int, ...], ...]
    cells: tuple[tuple[str, ...], ...]

    def row_of(self, text: str) -> int:
        """The first row that contains text."""
        for row, shown_text in enumerate(self.rows):
            if text in shown_text:
                return row
        raise AssertionError(f"{text!r} isn't on the screen:\n" + "\n".join(self.rows))

    def column_of(self, text: str) -> int:
        """The cell in which the first occurrence of text on the screen starts."""
        row = self.row_of(text)
        index = self.rows[row].index(text)
        length = 0
        for column, cell in enumerate(self.cells[row]):
            if length == index and cell:
                return column
            length += len(cell)
        raise AssertionError(f"{text!r} starts inside a cell")

    def attributes_of(self, text: str) -> int:
        """The attributes of the first character of text on the screen."""
        return self.attributes[self.row_of(text)][self.column_of(text)]

    def has_highlight_bar(self) -> bool:
        """Whether a row is drawn reversed across its last column."""
        return any(attributes[-1] & curses.A_REVERSE for attributes in self.attributes)


def cells_of(char: str) -> int:
    """The cells that char takes on the fake screen: 2 for wide characters, none for combining marks."""
    if unicodedata.combining(char) or char == "\N{ZERO WIDTH JOINER}":
        return 0
    return 2 if unicodedata.east_asian_width(char) in ("W", "F") else 1


class FakeScreen:
    """Stands in for the curses window and keeps what was drawn on it.

    Like curses, it refuses writes outside the window and into the bottom-right cell. It also refuses
    text that would wrap onto the next row, which curses allows, because wrapped text garbles the screen.
    Wide characters take two cells, and the second one holds no text. Combining marks join the cell
    before them.
    """

    def __init__(self, height: int, width: int) -> None:
        self.resize(height, width)

    def resize(self, height: int, width: int) -> None:
        self.height = height
        self.width = width
        self.erase()

    def getmaxyx(self) -> tuple[int, int]:
        return self.height, self.width

    def erase(self) -> None:
        self.chars = [[" "] * self.width for _ in range(self.height)]
        self.cell_attributes = [[0] * self.width for _ in range(self.height)]

    def refresh(self) -> None:
        pass

    def addnstr(self, row: int, column: int, text: str, n: int, attributes: int = 0) -> None:
        written = text if n < 0 else text[:n]
        end = column + sum(cells_of(char) for char in written)
        if not (0 <= row < self.height and 0 <= column < self.width) or end > self.width:
            raise curses.error(f"addnstr() at row {row}, column {column} past the window")
        if row == self.height - 1 and end == self.width:
            raise curses.error("addnstr() into the bottom-right cell")
        position = column
        for char in written:
            cells = cells_of(char)
            if cells == 0:
                self.chars[row][position - 1] += char
                continue
            self.chars[row][position : position + cells] = [char, ""][:cells]
            self.cell_attributes[row][position : position + cells] = [attributes] * cells
            position += cells

    def shown(self) -> Shown:
        return Shown(
            tuple("".join(chars) for chars in self.chars),
            tuple(tuple(attributes) for attributes in self.cell_attributes),
            tuple(tuple(chars) for chars in self.chars),
        )


@dataclass(frozen=True)
class Size:
    """A queued resize of the fake terminal to height and width."""

    height: int
    width: int


@dataclass(frozen=True)
class Pause:
    """Time that passes before the next queued event."""

    milliseconds: int


@dataclass(frozen=True)
class Edit:
    """What the next program writes into the file named by its last argument, and its exit status.

    With text None, the program removes the file instead.
    """

    text: str | None
    status: int = 0


class FakeTerminal:
    """Stands in for the terminal: hands out queued events and keeps what the screen showed before each.

    It also keeps the timeout of each read. Queue the event for an expired timeout like any other.
    Its clock stands still except for queued pauses. Programs don't run; it keeps their arguments,
    environments and, for an editor, the text it got. An editor writes the queued edit if one is next
    in the queue, and otherwise exits without writing.
    """

    def __init__(self, events: Sequence[Event | Size | Pause | Edit], height: int, width: int) -> None:
        self.screen = FakeScreen(height, width)
        self.events = list(events)
        self.seen: list[Shown] = []
        self.timeouts: list[int | None] = []
        self.clock = 0.0
        self.programs: list[list[str]] = []
        self.environments: list[Mapping[str, str] | None] = []
        self.edited: list[str] = []

    def run_program(self, args: Sequence[str], env: Mapping[str, str] | None = None) -> int:
        self.programs.append(list(args))
        self.environments.append(env)
        if args[0] != "sh":
            return 0
        path = Path(args[-1])
        self.edited.append(path.read_text())
        if not self.events or not isinstance(self.events[0], Edit):
            return 0
        edit = self.events.pop(0)
        assert isinstance(edit, Edit)
        if edit.text is None:
            path.unlink()
        else:
            path.write_text(edit.text)
        return edit.status

    def read_event(self, timeout: int | None = None) -> Event:
        self.seen.append(self.screen.shown())
        self.timeouts.append(timeout)
        while True:
            if not self.events:
                raise AssertionError("the tool waits for more input after the last queued event")
            event = self.events.pop(0)
            if isinstance(event, Edit):
                raise AssertionError(f"no editor ran for {event}")
            if not isinstance(event, Pause):
                break
            self.clock += event.milliseconds / 1000
        if isinstance(event, Size):
            self.screen.resize(event.height, event.width)
            return Resize()
        return event


# git's comment string, full command words, an editor that is only a name and no help from git
SETTINGS = Settings("#", False, "edit", todo_help="")
# Commit info as from a failed git log call
NO_COMMITS: Mapping[str, CommitInfo] = {}


def run_with(
    state: State,
    *events: Event | Size | Pause | Edit,
    base: Base | None = None,
    commits: Mapping[str, CommitInfo] = NO_COMMITS,
    height: int = 12,
    width: int = 100,
    settings: Settings = SETTINGS,
) -> tuple[State | None, FakeTerminal]:
    """What run returns for state after events, and the fake terminal it ran on."""
    terminal = FakeTerminal(events, height, width)
    with patch("volucra_rebase_tui.ui.monotonic", lambda: terminal.clock):
        return run(cast("Terminal", terminal), state, base, commits, settings), terminal


class UiTestCase(unittest.TestCase):
    def setUp(self) -> None:
        # Colours need a real terminal; without them, the tool falls back to plain attributes
        self.enterContext(patch("curses.has_colors", return_value=False))


def plain_text(line: TodoLine) -> str:
    """The row text of line without commit info."""
    return row_text(line, NO_COMMITS, None)


# What git log says about the commit 0123456789
ADA: Mapping[str, CommitInfo] = {"0123456789": CommitInfo("Ada Lovelace", "10-12-2025", "Add the parser")}


class RowTextTest(unittest.TestCase):
    def test_commit_shows_action_short_hash_and_subject(self) -> None:
        text = plain_text(CommitLine(Action.REWORD, CommitHash("0123456789abcdef"), "Fix the parser"))
        self.assertTrue(text.startswith("reword"))
        self.assertIn("0123456 Fix the parser", text)
        self.assertNotIn("01234567", text)

    def test_fixup_flags_show_as_their_own_actions(self) -> None:
        for action in (Action.FIXUP_KEEP_MESSAGE, Action.FIXUP_EDIT_MESSAGE):
            with self.subTest(action=action):
                text = plain_text(CommitLine(action, CommitHash("0123456789"), "Subject"))
                self.assertTrue(text.startswith(action.value))

    def test_hashes_line_up_whatever_the_action(self) -> None:
        columns = {
            plain_text(CommitLine(action, CommitHash("0123456789"), "Subject")).index("0123456")
            for action in Action
        }
        self.assertEqual(len(columns), 1)

    def test_command_text_starts_in_the_hash_column(self) -> None:
        hash_column = plain_text(CommitLine(Action.PICK, CommitHash("0123456789"), "Subject")).index(
            "0123456"
        )
        for command in Command:
            with self.subTest(command=command):
                text = row_text(CommandLine(command, "argument"), ADA, 12)
                self.assertTrue(text.startswith(command.value))
                self.assertEqual(text.index("argument"), hash_column)

    def test_comment_marker_before_the_subject_is_left_out(self) -> None:
        # git writes "pick <hash> # <subject>" with some rebase.instructionFormat settings
        text = plain_text(CommitLine(Action.PICK, CommitHash("0123456789"), "# Fix the parser"))
        self.assertIn("0123456 Fix the parser", text)

    def test_break_and_unknown_lines_show_as_written(self) -> None:
        self.assertEqual(row_text(BreakLine(), ADA, 12), "break")
        self.assertEqual(row_text(UnknownLine("frobnicate x y"), ADA, 12), "frobnicate x y")

    def test_author_and_date_stand_between_hash_and_subject(self) -> None:
        line = CommitLine(Action.PICK, CommitHash("0123456789"), "Add the parser")
        self.assertEqual(
            row_text(line, ADA, 14), "pick       0123456 Ada Lovelace   10-12-2025 Add the parser"
        )

    def test_subject_comes_from_git_log(self) -> None:
        # rebase.instructionFormat can put other text into the todo file
        line = CommitLine(Action.PICK, CommitHash("0123456789"), "# [Ada] Add the pa")
        self.assertTrue(row_text(line, ADA, 12).endswith(" Add the parser"))
        self.assertTrue(row_text(line, ADA, None).endswith("0123456 Add the parser"))

    def test_long_author_is_cut_off_with_an_ellipsis(self) -> None:
        line = CommitLine(Action.PICK, CommitHash("0123456789"), "Add the parser")
        self.assertIn(f" Ada Lov{ELLIPSIS} 10-12-2025 ", row_text(line, ADA, 8))

    def test_commit_without_info_keeps_the_subject_column(self) -> None:
        known = row_text(CommitLine(Action.PICK, CommitHash("0123456789"), "Add the parser"), ADA, 12)
        unknown = row_text(CommitLine(Action.DROP, CommitHash("abc"), "# Fix the parser"), ADA, 12)
        self.assertEqual(unknown.index("Fix the parser"), known.index("Add the parser"))


# A commit by an author with a 38 characters long name
LONG_NAME: Mapping[str, CommitInfo] = {
    "0123456789": CommitInfo("Augusta Ada King, Countess of Lovelace", "10-12-2025", "Add the parser")
}


class AuthorColumnTest(unittest.TestCase):
    def test_longest_author_sets_the_width(self) -> None:
        commits = {
            "1111111": CommitInfo("Ada Lovelace", "10-12-2025", "First"),
            "2222222": CommitInfo("Grace Hopper", "11-12-2025", "Second"),
            "3333333": CommitInfo("Alan", "12-12-2025", "Third"),
        }
        self.assertEqual(author_column_width(commits, 100), len("Ada Lovelace"))

    # In these tests, gutter, action, hash and date take 32 columns, with a space after each column.
    # The author column and its space come next, and the subject takes the rest.

    def test_wide_window_shows_whole_names(self) -> None:
        self.assertEqual(author_column_width(LONG_NAME, 32 + 38 + 1 + 50), 38)
        self.assertEqual(author_column_width(LONG_NAME, 200), 38)

    def test_author_gives_way_to_the_first_50_columns_of_the_subject(self) -> None:
        self.assertEqual(author_column_width(LONG_NAME, 32 + 37 + 1 + 50), 37)
        self.assertEqual(author_column_width(LONG_NAME, 32 + 9 + 1 + 50), 9)

    def test_narrow_window_keeps_8_columns_for_the_author(self) -> None:
        self.assertEqual(author_column_width(LONG_NAME, 32 + 8 + 1 + 50), 8)
        self.assertEqual(author_column_width(LONG_NAME, 80), 8)

    def test_no_author_and_date_without_commit_info(self) -> None:
        self.assertIsNone(author_column_width(NO_COMMITS, 100))

    def test_no_author_and_date_once_the_subject_gets_too_little_room(self) -> None:
        self.assertEqual(author_column_width(LONG_NAME, 32 + 8 + 1 + 20), 8)
        self.assertIsNone(author_column_width(LONG_NAME, 32 + 8 + 1 + 19))
        short_name = {"1111111": CommitInfo("Ada", "10-12-2025", "First")}
        self.assertEqual(author_column_width(short_name, 32 + 3 + 1 + 20), 3)
        self.assertIsNone(author_column_width(short_name, 32 + 3 + 1 + 19))


class CommitColumnsTest(UiTestCase):
    START = ("pick 0123456789 Add the parser", "pick 1111111 Unknown to git")

    def test_lines_show_author_and_date(self) -> None:
        _, terminal = run_with(make_state(self.START), Key("q"), commits=ADA)
        rows = terminal.seen[0].rows
        self.assertIn("0123456 Ada Lovelace 10-12-2025 Add the parser", rows[0])
        self.assertEqual(rows[1].index("Unknown to git"), rows[0].index("Add the parser"))

    def test_base_line_shows_author_and_date(self) -> None:
        commits = {**ADA, BASE.commit: CommitInfo("Grace Hopper", "01-12-2025", "Ignored")}
        _, terminal = run_with(make_state(self.START), Key("q"), base=BASE, commits=commits)
        rows = terminal.seen[0].rows
        self.assertIn("onto       9876543 Grace Hopper 01-12-2025 Base subject", rows[2])

    def test_author_column_follows_the_window_width(self) -> None:
        events = [Size(12, 90), Key("q")]
        _, terminal = run_with(make_state(self.START), *events, commits=LONG_NAME, width=140)
        wide, narrow = terminal.seen[0].rows[0], terminal.seen[1].rows[0]
        self.assertIn(" Augusta Ada King, Countess of Lovelace 10-12-2025 Add the parser", wide)
        self.assertIn(f" Augusta{ELLIPSIS} 10-12-2025 Add the parser", narrow)

    def test_narrow_window_leaves_out_author_and_date(self) -> None:
        _, terminal = run_with(make_state(self.START), Key("q"), base=BASE, commits=ADA, width=50)
        rows = terminal.seen[0].rows
        self.assertIn("0123456 Add the parser", rows[0])
        self.assertIn("9876543 Base subject", rows[2])

    def test_prompt_and_question_show_author_and_date(self) -> None:
        commit_info = {"0000001abcdef": CommitInfo("Ada Lovelace", "10-12-2025", "Add the parser")}
        events = [Key("C"), Key("esc"), Key("a"), Key("n"), Key("q")]
        _, terminal = run_with(commits(6, selection={1, 2}), *events, commits=commit_info)
        prompt, question = terminal.seen[1], terminal.seen[3]
        self.assertIn("Keep which message", prompt.rows[-1])
        self.assertIn("Abort", question.rows[-1])
        for shown in (prompt, question):
            self.assertIn("Ada Lovelace", shown.rows[1])


ACUTE = "\N{COMBINING ACUTE ACCENT}"


class DisplayWidthTest(unittest.TestCase):
    def test_cells_of_each_kind_of_character(self) -> None:
        widths = {
            "a": 1,
            "ä": 1,
            "→": 1,
            "漢": 2,
            "\N{FULLWIDTH LATIN CAPITAL LETTER A}": 2,
            "🎉": 2,
            ACUTE: 0,
            "\N{ZERO WIDTH JOINER}": 0,
        }
        for char, width in widths.items():
            with self.subTest(char=char):
                self.assertEqual(char_width(char), width)

    def test_text_width_adds_up_the_cells(self) -> None:
        self.assertEqual(text_width("日本語 ok"), 9)
        self.assertEqual(text_width(f"Cafe{ACUTE}"), 4)
        self.assertEqual(text_width(""), 0)

    def test_cut_keeps_what_fits(self) -> None:
        self.assertEqual(cut("日本語", 6), "日本語")
        self.assertEqual(cut("日本語", 5), "日本")
        self.assertEqual(cut("abc", 0), "")

    def test_cut_keeps_combining_marks_with_their_character(self) -> None:
        self.assertEqual(cut(f"e{ACUTE}x", 1), f"e{ACUTE}")
        self.assertEqual(cut(f"xe{ACUTE}", 1), "x")

    def test_clip_fills_the_cell_a_wide_character_leaves_free(self) -> None:
        self.assertEqual(clip("日本語", 5), "日本 ")
        self.assertEqual(clip("ab", 4), "ab  ")

    def test_fit_puts_the_ellipsis_after_what_fits(self) -> None:
        self.assertEqual(fit("日本語の名前", 6), f"日本{ELLIPSIS} ")
        self.assertEqual(fit("日本語の名前", 7), f"日本語{ELLIPSIS}")
        self.assertEqual(fit("日本", 4), "日本")

    def test_wide_hash_keeps_the_subject_column(self) -> None:
        # v lets the user write anything in place of a hash
        wide = plain_text(CommitLine(Action.PICK, CommitHash("漢字漢字"), "Subject"))
        narrow = plain_text(CommitLine(Action.PICK, CommitHash("0123456789"), "Subject"))
        self.assertEqual(text_width(wide.partition("Subject")[0]), narrow.index("Subject"))

    def test_author_column_counts_cells(self) -> None:
        commits = {
            "1111111": CommitInfo("山田太郎山田太郎", "10-12-2025", "First"),
            "2222222": CommitInfo("Ada Lovelace", "11-12-2025", "Second"),
        }
        self.assertEqual(author_column_width(commits, 200), 16)


class WideCharacterTest(UiTestCase):
    def test_wide_subject_stops_at_the_right_edge_with_the_bar_to_the_end(self) -> None:
        start = make_state([f"pick 0123456789 {'漢字' * 40}", "pick 1111111 Second"])
        _, terminal = run_with(start, Key("q"), width=40)
        shown = terminal.seen[0]
        self.assertIn("0123456 漢字漢字", shown.rows[0])
        self.assertTrue(shown.attributes[0][-1] & curses.A_REVERSE)

    def test_combining_marks_dont_shorten_the_bar(self) -> None:
        start = make_state([f"pick 0123456789 {f'e{ACUTE}' * 60}", "pick 1111111 Second"])
        _, terminal = run_with(start, Key("q"), width=40)
        self.assertTrue(terminal.seen[0].attributes[0][-1] & curses.A_REVERSE)

    def test_wide_authors_keep_date_and_subject_lined_up(self) -> None:
        commits = {
            "0123456789": CommitInfo("山田太郎", "10-12-2025", "First"),
            "1111111": CommitInfo("Ada Lovelace", "11-12-2025", "Second"),
        }
        start = make_state(["pick 0123456789 First", "pick 1111111 Second"])
        _, terminal = run_with(start, Key("q"), commits=commits)
        shown = terminal.seen[0]
        self.assertEqual(shown.column_of("10-12-2025"), shown.column_of("11-12-2025"))
        self.assertEqual(shown.column_of("First"), shown.column_of("Second"))

    def test_long_wide_author_ends_in_an_ellipsis(self) -> None:
        commits = {
            "0123456789": CommitInfo("山田太郎山田太郎山田太郎山田太郎山田太郎", "10-12-2025", "First"),
            "1111111": CommitInfo("Ada Lovelace", "11-12-2025", "Second"),
        }
        start = make_state(["pick 0123456789 First", "pick 1111111 Second"])
        _, terminal = run_with(start, Key("q"), commits=commits, width=80)
        shown = terminal.seen[0]
        self.assertIn(f"山田太{ELLIPSIS}", shown.rows[0])
        self.assertEqual(shown.column_of("10-12-2025"), shown.column_of("11-12-2025"))

    def test_wide_base_subject_stops_at_the_right_edge(self) -> None:
        base = Base("onto", "9876543210fedcba", "基" * 40)
        _, terminal = run_with(make_state(["pick 1111111 First"]), Key("q"), base=base, width=40)
        self.assertIn("9876543 基基", terminal.seen[0].rows[1])


class ScrollOffsetTest(unittest.TestCase):
    def test_keeps_the_offset_while_the_line_is_visible(self) -> None:
        self.assertEqual(scroll_offset(5, 7, 10, 30), 5)

    def test_line_above_the_view_becomes_the_first_row(self) -> None:
        self.assertEqual(scroll_offset(5, 3, 10, 30), 3)

    def test_line_below_the_view_becomes_the_last_row(self) -> None:
        self.assertEqual(scroll_offset(5, 20, 10, 30), 11)

    def test_no_empty_rows_below_a_list_that_could_fill_them(self) -> None:
        # The list shrank to 30 lines while the view started at 25
        self.assertEqual(scroll_offset(25, 27, 10, 30), 20)

    def test_short_list_starts_at_the_top(self) -> None:
        self.assertEqual(scroll_offset(3, 4, 10, 5), 0)

    def test_line_is_always_visible(self) -> None:
        for total in range(1, 15):
            for rows in range(1, 12):
                for index in range(total):
                    for offset in range(20):
                        result = scroll_offset(offset, index, rows, total)
                        self.assertGreaterEqual(result, 0)
                        self.assertTrue(result <= index < result + rows, (offset, index, rows, total))


class LineAtTest(unittest.TestCase):
    def test_rows_of_the_list_give_their_line(self) -> None:
        state = commits(20)
        self.assertEqual(line_at(state, 0, 6, 0), 0)
        self.assertEqual(line_at(state, 5, 6, 0), 5)
        self.assertEqual(line_at(state, 5, 6, 5), 10)

    def test_base_line_empty_rows_and_status_line_give_none(self) -> None:
        for row in (3, 4, 10):
            with self.subTest(row=row):
                self.assertIsNone(line_at(commits(3), 0, 10, row))

    def test_status_line_of_a_long_list_gives_none(self) -> None:
        self.assertIsNone(line_at(commits(20), 0, 6, 6))


class AutoscrollOffsetTest(unittest.TestCase):
    def test_top_row_scrolls_up(self) -> None:
        self.assertEqual(autoscroll_offset(5, 0, 6, 20), 4)

    def test_last_row_and_below_scroll_down(self) -> None:
        for row in (5, 6, 9):
            with self.subTest(row=row):
                self.assertEqual(autoscroll_offset(5, row, 6, 20), 6)

    def test_other_rows_keep_the_offset(self) -> None:
        for row in (1, 4):
            with self.subTest(row=row):
                self.assertEqual(autoscroll_offset(5, row, 6, 20), 5)

    def test_stops_at_both_ends(self) -> None:
        self.assertEqual(autoscroll_offset(0, 0, 6, 20), 0)
        self.assertEqual(autoscroll_offset(14, 5, 6, 20), 14)

    def test_short_list_never_scrolls(self) -> None:
        for row in (0, 5):
            with self.subTest(row=row):
                self.assertEqual(autoscroll_offset(0, row, 6, 4), 0)


class DropPositionTest(unittest.TestCase):
    def test_line_lands_at_the_row_of_the_pointer(self) -> None:
        self.assertEqual(drop_position(5, 3, 6), 8)

    def test_below_the_list_rows_the_line_lands_on_the_last_one(self) -> None:
        for row in (6, 20):
            with self.subTest(row=row):
                self.assertEqual(drop_position(5, row, 6), 10)


# The key bindings from the plan that milestone 4 covers, with what each one does
BINDINGS: dict[str, Callable[[State], State]] = {
    "up": lambda state: model.move_highlight(state, -1),
    "k": lambda state: model.move_highlight(state, -1),
    "down": lambda state: model.move_highlight(state, 1),
    "j": lambda state: model.move_highlight(state, 1),
    "home": model.highlight_first,
    "end": model.highlight_last,
    "shift+up": lambda state: model.extend_selection(state, -1),
    "shift+down": lambda state: model.extend_selection(state, 1),
    " ": model.toggle_selection,
    "[": model.move_up,
    "alt+up": model.move_up,
    "]": model.move_down,
    "alt+down": model.move_down,
    "{": model.move_to_top,
    "alt+home": model.move_to_top,
    "}": model.move_to_bottom,
    "alt+end": model.move_to_bottom,
    "p": lambda state: model.set_action(state, Action.PICK),
    "r": lambda state: model.set_action(state, Action.REWORD),
    "e": lambda state: model.set_action(state, Action.EDIT),
    "s": lambda state: model.set_action(state, Action.SQUASH),
    "f": lambda state: model.set_action(state, Action.FIXUP),
    "d": model.delete_or_drop,
    "b": lambda state: model.insert_after(state, [BreakLine()]),
}


class KeyBindingTest(UiTestCase):
    def test_every_binding_does_what_the_plan_says(self) -> None:
        for name, command in BINDINGS.items():
            with self.subTest(key=name):
                start = commits(6, at=2, action="pick" if name == "r" else "reword")
                expected = command(start)
                self.assertNotEqual(expected, start, "The start state must show the command's effect")
                result, _ = run_with(start, Key(name), Key("q"))
                self.assertEqual(result, expected)

    def test_c_keys_mark_a_single_commit(self) -> None:
        for name, action in (("C", Action.FIXUP_KEEP_MESSAGE), ("c", Action.FIXUP_EDIT_MESSAGE)):
            with self.subTest(key=name):
                start = commits(6, at=2)
                result, _ = run_with(start, Key(name), Key("q"))
                self.assertEqual(result, model.start_message(start, action))
                assert result is not None
                self.assertEqual(
                    result.lines[2].todo, dataclasses.replace(start.lines[2].todo, action=action)
                )

    def test_esc_clears_the_selection(self) -> None:
        start = commits(6, at=2, selection={1, 3})
        result, _ = run_with(start, Key("esc"), Key("q"))
        self.assertEqual(result, model.clear_selection(start))

    def test_page_keys_move_the_highlight_by_the_rows_of_the_list(self) -> None:
        start = commits(30, at=12)
        result, _ = run_with(start, Key("pagedown"), Key("q"), height=8)
        self.assertEqual(index_of_highlight(result), 19)
        result, _ = run_with(start, Key("pageup"), Key("q"), height=8)
        self.assertEqual(index_of_highlight(result), 5)

    def test_undo_returns_to_the_state_before_the_change(self) -> None:
        start = commits(6, at=2)
        result, _ = run_with(start, Key(" "), Key("]"), Key("ctrl+z"), Key("q"))
        self.assertEqual(result, model.toggle_selection(start))

    def test_redo_repeats_the_undone_change(self) -> None:
        start = commits(6, at=2)
        result, _ = run_with(start, Key(" "), Key("]"), Key("ctrl+z"), Key("ctrl+y"), Key("q"))
        self.assertEqual(result, model.move_down(model.toggle_selection(start)))

    def test_input_without_a_binding_changes_nothing(self) -> None:
        start = commits(6, at=2)
        result, _ = run_with(start, Key("w"), Unknown("\x1b[99~"), Key("q"))
        self.assertEqual(result, start)


class GitShowTest(UiTestCase):
    def test_enter_and_right_show_the_highlighted_commit_in_the_pager(self) -> None:
        for name in ("enter", "right"):
            with self.subTest(key=name):
                start = commits(6, at=2)
                result, terminal = run_with(start, Key(name), Key("q"))
                self.assertEqual(terminal.programs, [["git", "show", "0000002abcdef"]])
                self.assertEqual(result, start)

    def test_less_waits_for_q_even_for_a_short_commit(self) -> None:
        with patch.dict(os.environ, {"PATH": "/bin"}, clear=True):
            _, terminal = run_with(commits(6, at=2), Key("enter"), Key("q"))
        self.assertEqual(terminal.environments, [{"PATH": "/bin", "LESS": "R"}])

    def test_lines_that_are_not_commits_and_an_empty_list_show_nothing(self) -> None:
        for texts in (["break", "pick 1111111 subject"], []):
            with self.subTest(texts=texts):
                _, terminal = run_with(make_state(texts), Key("enter"), Key("right"), Key("a"), Key("y"))
                self.assertEqual(terminal.programs, [])

    def test_nothing_is_shown_during_a_drag_or_in_a_message_prompt(self) -> None:
        drag = [press(0), move(2), Key("enter"), Key("right"), release(2)]
        prompt = [Key("C"), Key("right"), Key("enter")]
        _, terminal = run_with(commits(6, selection={1, 2}), *drag, *prompt, Key("q"))
        self.assertEqual(terminal.programs, [])


def execs(*texts: str) -> list[CommandLine]:
    """exec lines with texts, in todo order."""
    return [CommandLine(Command.EXEC, text) for text in texts]


# The keys from the plan that insert command lines, with the command each inserts
INSERTS = {
    "x": Command.EXEC,
    "l": Command.LABEL,
    "t": Command.RESET,
    "m": Command.MERGE,
    "u": Command.UPDATE_REF,
}
# What follows each command word, as git writes it
COMMAND_TEXTS = {
    Command.EXEC: "make test",
    Command.LABEL: "onto",
    Command.RESET: "onto",
    Command.MERGE: "-C 3333333 topic # Merge branch 'topic'",
    Command.UPDATE_REF: "refs/heads/topic",
}


class ItemFileTest(unittest.TestCase):
    def test_comment_on_top_then_one_text_per_line(self) -> None:
        text = item_file_text(Command.EXEC, ["make", "make test"], ";")
        *header, first, second = text.splitlines()
        self.assertTrue(header)
        for line in header:
            self.assertTrue(line.startswith(";"), line)
        self.assertIn("exec", header[0])
        self.assertEqual((first, second), ("make", "make test"))
        self.assertTrue(text.endswith("\n"))

    def test_texts_come_back_in_the_order_written(self) -> None:
        texts = ["make", "make test", "echo '#1'"]
        self.assertEqual(items_from_file(item_file_text(Command.EXEC, texts, "#"), "#"), texts)

    def test_empty_lines_comments_and_surrounding_spaces_are_left_out(self) -> None:
        text = "  make  \n\n# a comment\n  # an indented comment\n\tmake test\n"
        self.assertEqual(items_from_file(text, "#"), ["make", "make test"])

    def test_comments_start_with_the_comment_string(self) -> None:
        self.assertEqual(items_from_file("// ignored\n# kept\n", "//"), ["# kept"])

    def test_header_shows_what_follows_the_command_word(self) -> None:
        usages = {
            Command.LABEL: "label <label>",
            Command.MERGE: "merge [-C <commit> | -c <commit>] <label>",
            Command.UPDATE_REF: "update-ref <ref>",
        }
        for command, usage in usages.items():
            with self.subTest(command=command):
                self.assertIn(usage, item_file_text(command, [], "#"))

    def test_merge_keeps_its_oneline_comment(self) -> None:
        text = COMMAND_TEXTS[Command.MERGE]
        self.assertEqual(items_from_file(item_file_text(Command.MERGE, [text], "#"), "#"), [text])


class InsertExecTest(UiTestCase):
    def test_x_inserts_what_the_editor_writes_after_the_highlighted_line(self) -> None:
        start = commits(3, at=1)
        result, terminal = run_with(start, Key("x"), Edit("make test\n"), Key("q"))
        self.assertEqual(result, model.insert_after(start, execs("make test")))
        self.assertEqual(terminal.edited, [item_file_text(Command.EXEC, [], "#")])

    def test_editor_runs_through_the_shell_with_its_arguments(self) -> None:
        settings = dataclasses.replace(SETTINGS, editor="code --wait")
        _, terminal = run_with(commits(3), Key("x"), Edit("make"), Key("q"), settings=settings)
        sh, option, script, name, path = terminal.programs[0]
        self.assertEqual([sh, option, script, name], ["sh", "-c", 'code --wait "$@"', "code --wait"])
        self.assertFalse(Path(path).exists())

    def test_each_line_becomes_an_exec_line_and_the_first_gets_the_highlight(self) -> None:
        start = commits(3, at=1)
        result, _ = run_with(start, Key("x"), Edit("make\n\n# a comment\n  make test \n"), Key("q"))
        self.assertEqual(result, model.insert_after(start, execs("make", "make test")))

    def test_comment_string_comes_from_git(self) -> None:
        start = commits(3)
        events = [Key("x"), Edit("; ignored\n# kept\n"), Key("q")]
        result, terminal = run_with(start, *events, settings=Settings(";", False, "edit", todo_help=""))
        self.assertEqual(result, model.insert_after(start, execs("# kept")))
        self.assertTrue(terminal.edited[0].startswith(";"))

    def test_empty_text_or_an_editor_error_cancels(self) -> None:
        start = commits(3, at=1)
        cases = ([Edit("")], [Edit("# only a comment\n\n")], [Edit("make", status=1)], [Edit(None)], [])
        for edits in cases:
            with self.subTest(edits=edits):
                result, terminal = run_with(start, Key("x"), *edits, Key("q"))
                self.assertEqual(result, start)
                self.assertEqual(len(terminal.programs), 1)

    def test_insert_into_an_empty_list(self) -> None:
        result, _ = run_with(make_state([]), Key("x"), Edit("make"), Key("q"))
        self.assertEqual(result, model.insert_after(make_state([]), execs("make")))

    def test_insert_is_one_undo_step(self) -> None:
        start = commits(3, at=1)
        result, _ = run_with(start, Key("x"), Edit("make\nmake test"), Key("ctrl+z"), Key("q"))
        self.assertEqual(result, start)


class EditExecTest(UiTestCase):
    START = ("pick 1111111 newer", "exec make", "pick 2222222 older")

    def test_enter_opens_the_command_in_the_editor(self) -> None:
        start = make_state(self.START, at=1)
        result, terminal = run_with(start, Key("enter"), Edit("make lint\n"), Key("q"))
        self.assertEqual(terminal.edited, [item_file_text(Command.EXEC, ["make"], "#")])
        self.assertEqual(result, model.replace_line(start, 1, execs("make lint")))

    def test_first_line_replaces_the_command_and_the_rest_follow_it(self) -> None:
        start = make_state(self.START, at=1)
        result, _ = run_with(start, Key("enter"), Edit("make lint\nmake test\n"), Key("q"))
        self.assertEqual(result, model.replace_line(start, 1, execs("make lint", "make test")))
        assert result is not None
        self.assertEqual(result.highlight, 1)

    def test_empty_text_or_an_editor_error_keeps_the_old_command(self) -> None:
        start = make_state(self.START, at=1)
        for edit in (Edit(""), Edit("make lint", status=1)):
            with self.subTest(edit=edit):
                result, _ = run_with(start, Key("enter"), edit, Key("q"))
                self.assertEqual(result, start)

    def test_right_arrow_does_not_edit(self) -> None:
        _, terminal = run_with(make_state(self.START, at=1), Key("right"), Key("q"))
        self.assertEqual(terminal.programs, [])

    def test_edit_is_one_undo_step(self) -> None:
        start = make_state(self.START, at=1)
        result, _ = run_with(start, Key("enter"), Edit("make lint\nmake test"), Key("ctrl+z"), Key("q"))
        self.assertEqual(result, start)


class CommandKindsTest(UiTestCase):
    def test_each_key_inserts_its_command(self) -> None:
        start = commits(3, at=1)
        for name, command in INSERTS.items():
            with self.subTest(key=name):
                text = COMMAND_TEXTS[command]
                result, terminal = run_with(start, Key(name), Edit(f"{text}\n"), Key("q"))
                self.assertEqual(result, model.insert_after(start, [CommandLine(command, text)]))
                self.assertEqual(terminal.edited, [item_file_text(command, [], "#")])

    def test_enter_edits_every_command_line(self) -> None:
        for command, text in COMMAND_TEXTS.items():
            with self.subTest(command=command):
                start = make_state(["pick 1111111 newer", f"{command} {text}", "pick 2222222 older"], at=1)
                result, terminal = run_with(start, Key("enter"), Edit("changed\n"), Key("q"))
                self.assertEqual(terminal.edited, [item_file_text(command, [text], "#")])
                self.assertEqual(result, model.replace_line(start, 1, [CommandLine(command, "changed")]))


# A list in screen order, newest first, with several kinds of lines
MIXED = (
    "pick 3333333 newest",
    "exec make test",
    "fixup -C 2222222 middle",
    "break",
    "pick 1111111 oldest",
)


# Help as git writes it into the todo file, shortened
GIT_HELP = """\
# Rebase 1111111..3333333 onto 0000000 (3 commands)
#
# Commands:
# p, pick <commit> = use commit
#
"""


class TodoFileTest(unittest.TestCase):
    def test_help_from_git_on_top_then_the_list_in_git_format(self) -> None:
        todo = make_state(MIXED).to_todo()
        text = todo_file_text(todo, dataclasses.replace(SETTINGS, todo_help=GIT_HELP))
        self.assertEqual(text, GIT_HELP + "\n" + format_todo(todo, abbreviate=False))

    def test_without_help_from_git_the_tool_has_its_own(self) -> None:
        todo = make_state(MIXED).to_todo()
        text = todo_file_text(todo, SETTINGS)
        list_text = format_todo(todo, abbreviate=False)
        self.assertTrue(text.endswith("\n\n" + list_text))
        for line in text.removesuffix(list_text).splitlines():
            self.assertTrue(line == "" or line.startswith("#"), line)
            self.assertEqual(line, line.rstrip())

    def test_own_help_lists_the_commands_like_git(self) -> None:
        text = todo_file_text([], SETTINGS)
        short_and_long = {
            "p": "pick",
            "r": "reword",
            "e": "edit",
            "s": "squash",
            "f": "fixup",
            "x": "exec",
            "b": "break",
            "d": "drop",
            "l": "label",
            "t": "reset",
            "m": "merge",
            "u": "update-ref",
        }
        for short, word in short_and_long.items():
            with self.subTest(command=word):
                self.assertIn(f"\n# {short}, {word} ", text)

    def test_short_commands_and_the_comment_string_come_from_the_settings(self) -> None:
        todo = make_state(MIXED).to_todo()
        text = todo_file_text(todo, Settings(";", True, "edit", todo_help=""))
        self.assertTrue(text.startswith(";"))
        self.assertTrue(text.endswith(format_todo(todo, abbreviate=True)))

    def test_list_comes_back_unchanged(self) -> None:
        todo = make_state(MIXED).to_todo()
        with_git_help = dataclasses.replace(SETTINGS, todo_help=GIT_HELP)
        for settings in (SETTINGS, Settings(";", True, "edit", todo_help=""), with_git_help):
            with self.subTest(settings=settings):
                self.assertEqual(parse_todo(todo_file_text(todo, settings), settings.comment), todo)


class EditAsTextTest(UiTestCase):
    def test_v_opens_the_list_in_a_file_called_git_rebase_todo(self) -> None:
        start = make_state(MIXED, at=1)
        result, terminal = run_with(start, Key("v"), Key("q"))
        self.assertEqual(terminal.edited, [todo_file_text(start.to_todo(), SETTINGS)])
        *_, path = terminal.programs[0]
        self.assertEqual(Path(path).name, "git-rebase-todo")
        self.assertFalse(Path(path).parent.exists())
        self.assertEqual(result, model.replace_all(start, start.to_todo()))

    def test_edited_text_replaces_the_list(self) -> None:
        start = make_state(MIXED, at=2, selection={0, 4})
        text = "# a comment\npick 1111111 oldest\n\nexec make\nf -C 2222222 middle\npick 3333333 newest\n"
        result, _ = run_with(start, Key("v"), Edit(text), Key("q"))
        self.assertEqual(result, model.replace_all(start, parse_todo(text, "#")))
        assert result is not None
        self.assertEqual(result.selection, frozenset())

    def test_short_commands_and_the_comment_string_come_from_git(self) -> None:
        start = make_state(MIXED)
        settings = Settings(";", True, "edit", todo_help="")
        text = "; pick 3333333 newest\np 1111111 oldest\n"
        result, terminal = run_with(start, Key("v"), Edit(text), Key("q"), settings=settings)
        self.assertEqual(terminal.edited, [todo_file_text(start.to_todo(), settings)])
        self.assertEqual(result, model.replace_all(start, parse_todo(text, ";")))

    def test_editor_error_keeps_the_list(self) -> None:
        start = make_state(MIXED, at=1, selection={0})
        for edit in (Edit("pick 1111111 oldest\n", status=1), Edit(None)):
            with self.subTest(edit=edit):
                result, _ = run_with(start, Key("v"), edit, Key("q"))
                self.assertEqual(result, start)

    def test_empty_file_empties_the_list_in_one_undo_step(self) -> None:
        start = make_state(MIXED)
        # git would refuse the empty list, so q warns and Ctrl+Z brings the list back
        result, terminal = run_with(start, Key("v"), Edit(""), Key("q"), Key("ctrl+z"), Key("q"))
        self.assertEqual(result, start)
        self.assertNotIn("3333333", "".join(terminal.seen[1].rows))
        self.assertIn("Nothing to do", "".join(terminal.seen[2].rows))


class PagerEnvironmentTest(unittest.TestCase):
    def test_less_waits_for_q_unless_less_is_set(self) -> None:
        self.assertEqual(pager_environment({"PATH": "/bin"}), {"PATH": "/bin", "LESS": "R"})

    def test_own_less_options_stay(self) -> None:
        self.assertEqual(pager_environment({"LESS": "-FX"}), {"LESS": "-FX"})


class QuitAndAbortTest(UiTestCase):
    def test_q_returns_the_edited_list(self) -> None:
        start = commits(6, at=2)
        result, _ = run_with(start, Key("]"), Key("q"))
        self.assertEqual(result, model.move_down(start))

    def test_q_shows_a_warning_instead_of_quitting_when_git_would_refuse(self) -> None:
        start = make_state(["pick 1111111 newer", "squash 2222222 older"])
        warning = model.validate(start)
        assert warning is not None
        result, terminal = run_with(start, Key("q"), Key("w"), Key("a"), Key("y"), width=120)
        self.assertIsNone(result)
        self.assertIn(warning, terminal.seen[1].rows[-1])
        self.assertIn("older", terminal.seen[1].rows[1])

    def test_warning_disappears_with_the_next_input(self) -> None:
        start = make_state(["pick 1111111 newer", "squash 2222222 older"])
        warning = model.validate(start)
        assert warning is not None
        _, terminal = run_with(start, Key("q"), Key("w"), Key("a"), Key("y"), width=120)
        self.assertNotIn(warning, terminal.seen[2].rows[-1])

    def test_abort_after_y(self) -> None:
        for name in ("a", "ctrl+c"):
            with self.subTest(key=name):
                result, _ = run_with(commits(3), Key(name), Key("y"))
                self.assertIsNone(result)

    def test_abort_asks_with_the_list_still_visible(self) -> None:
        _, terminal = run_with(commits(3), Key("a"), Key("y"))
        self.assertIn("y/n", terminal.seen[1].rows[-1])
        terminal.seen[1].row_of("subject 02")

    def test_any_other_key_returns_to_the_list(self) -> None:
        for name in ("n", "q", "esc", "ctrl+c"):
            with self.subTest(key=name):
                start = commits(3, at=1)
                result, terminal = run_with(start, Key("a"), Key(name), Key("q"))
                self.assertEqual(result, start)
                self.assertNotIn("y/n", terminal.seen[2].rows[-1])

    def test_resize_during_the_question_is_no_answer(self) -> None:
        result, terminal = run_with(commits(3), Key("a"), Size(8, 60), Key("y"))
        self.assertIsNone(result)
        self.assertIn("y/n", terminal.seen[2].rows[-1])


class HelpTest(UiTestCase):
    def test_question_mark_shows_the_key_bindings(self) -> None:
        _, terminal = run_with(commits(3), Key("?"), Key("q"), Key("q"), height=len(HELP) + 4)
        help_screen = terminal.seen[1]
        for keys, description in HELP:
            help_screen.row_of(keys)
            help_screen.row_of(description)
        self.assertNotIn("subject 00", "".join(help_screen.rows))

    def test_q_esc_and_question_mark_close_only_the_help(self) -> None:
        for name in ("q", "esc", "?"):
            with self.subTest(key=name):
                result, terminal = run_with(commits(3), Key("?"), Key(name), Key("j"), Key("q"))
                self.assertEqual(index_of_highlight(result), 1)
                terminal.seen[2].row_of("subject 00")

    def test_other_keys_keep_the_help_open(self) -> None:
        result, terminal = run_with(commits(3), Key("?"), Key("j"), Key("q"), Key("q"))
        self.assertEqual(index_of_highlight(result), 0)
        self.assertEqual(terminal.seen[2], terminal.seen[1])

    def test_short_window_says_how_many_entries_are_hidden(self) -> None:
        _, terminal = run_with(commits(3), Key("?"), Key("q"), Key("q"), height=6)
        help_screen = terminal.seen[1]
        self.assertIn(str(len(HELP) - 3), help_screen.rows[-1])
        help_screen.row_of(HELP[2][1])
        self.assertNotIn(HELP[3][1], "".join(help_screen.rows))


class DrawTest(UiTestCase):
    def test_newest_commit_is_at_the_top(self) -> None:
        state = State.from_todo(parse_todo("pick 1111111 older\npick 2222222 newer\n", "#"))
        _, terminal = run_with(state, Key("q"))
        shown = terminal.seen[0]
        self.assertLess(shown.row_of("newer"), shown.row_of("older"))

    def test_highlight_bar_spans_the_row(self) -> None:
        _, terminal = run_with(commits(5, at=3), Key("q"))
        shown = terminal.seen[0]
        row = shown.row_of("subject 03")
        self.assertTrue(shown.attributes_of("subject 03") & curses.A_REVERSE)
        self.assertTrue(shown.attributes[row][-1] & curses.A_REVERSE)
        for other in ("subject 00", "subject 04"):
            self.assertFalse(shown.attributes[shown.row_of(other)][-1] & curses.A_REVERSE)

    def test_selected_lines_have_a_gutter_mark_and_a_tint(self) -> None:
        _, terminal = run_with(commits(5, selection={1, 3}), Key("q"))
        shown = terminal.seen[0]
        plain = shown.attributes_of("subject 02")
        for subject in ("subject 01", "subject 03"):
            self.assertNotEqual(shown.rows[shown.row_of(subject)][0], " ")
            self.assertNotEqual(shown.attributes_of(subject), plain)
        for subject in ("subject 02", "subject 04"):
            self.assertEqual(shown.rows[shown.row_of(subject)][0], " ")

    def test_status_line_counts_the_selection_and_hints_at_help(self) -> None:
        _, terminal = run_with(commits(5, selection={1, 3}), Key("esc"), Key("q"))
        self.assertIn("2 selected", terminal.seen[0].rows[-1])
        self.assertNotIn("selected", terminal.seen[1].rows[-1])
        for shown in terminal.seen:
            self.assertIn("?", shown.rows[-1])

    def test_base_line_is_greyed_out_below_the_oldest_line(self) -> None:
        _, terminal = run_with(commits(3), Key("q"), base=BASE)
        shown = terminal.seen[0]
        row = shown.row_of("Base subject")
        self.assertEqual(row, shown.row_of("subject 02") + 1)
        self.assertIn("onto", shown.rows[row])
        self.assertIn("9876543 Base subject", shown.rows[row])
        self.assertNotIn("98765432", shown.rows[row])
        self.assertTrue(shown.attributes_of("Base subject") & curses.A_DIM)

    def test_without_a_base_nothing_follows_the_oldest_line(self) -> None:
        _, terminal = run_with(commits(3), Key("q"))
        shown = terminal.seen[0]
        self.assertEqual(shown.rows[shown.row_of("subject 02") + 1].strip(), "")

    def test_base_line_can_not_be_highlighted(self) -> None:
        result, terminal = run_with(commits(3), Key("end"), Key("down"), Key("q"), base=BASE)
        self.assertEqual(index_of_highlight(result), 2)
        self.assertFalse(terminal.seen[2].attributes_of("Base subject") & curses.A_REVERSE)

    def test_oldest_line_of_a_long_list_shows_the_base_below_it(self) -> None:
        _, terminal = run_with(commits(30), Key("end"), Key("q"), base=BASE, height=11)
        shown = terminal.seen[1]
        self.assertEqual(shown.row_of("Base subject"), 9)
        self.assertEqual(shown.row_of("subject 29"), 8)
        self.assertTrue(shown.attributes_of("subject 29") & curses.A_REVERSE)

    def test_view_stays_put_when_moving_up_from_the_oldest_line(self) -> None:
        _, terminal = run_with(commits(30), Key("end"), Key("k"), Key("q"), base=BASE, height=11)
        self.assertEqual(terminal.seen[2].rows, terminal.seen[1].rows)

    def test_highlight_stays_on_screen_while_moving(self) -> None:
        keys = ["pagedown"] * 3 + ["j"] * 5 + ["end", "k", "pageup", "home", "pagedown", "end"]
        _, terminal = run_with(commits(40), *[Key(name) for name in keys], Key("q"), base=BASE, height=8)
        for shown in terminal.seen:
            self.assertTrue(shown.has_highlight_bar(), "\n".join(shown.rows))

    def test_resize_redraws_at_the_new_size_with_the_highlight_visible(self) -> None:
        _, terminal = run_with(commits(30, at=20), Size(8, 50), Key("q"), height=30)
        shown = terminal.seen[1]
        self.assertEqual(len(shown.rows), 8)
        self.assertEqual(len(shown.rows[0]), 50)
        self.assertTrue(shown.attributes_of("subject 20") & curses.A_REVERSE)
        self.assertIn("?", shown.rows[-1])


class ClickTest(UiTestCase):
    def test_click_highlights_the_line_under_the_pointer(self) -> None:
        result, terminal = run_with(commits(30, at=20), press(2), release(2), Key("q"), height=8)
        self.assertIn("subject 16", terminal.seen[0].rows[2])
        self.assertEqual(index_of_highlight(result), 16)

    def test_click_in_the_gutter_toggles_the_selection_without_moving_the_highlight(self) -> None:
        clicks = [press(3, 0), release(3, 0), press(4, 1), release(4, 1), press(3, 0), release(3, 0)]
        result, _ = run_with(commits(6, at=1), *clicks, Key("q"))
        assert result is not None
        self.assertEqual(result.selection, {4})
        self.assertEqual(index_of_highlight(result), 1)

    def test_text_starts_right_after_the_gutter(self) -> None:
        result, _ = run_with(commits(6, at=1), press(3, GUTTER_WIDTH), release(3, GUTTER_WIDTH), Key("q"))
        assert result is not None
        self.assertEqual(index_of_highlight(result), 3)
        self.assertEqual(result.selection, set())

    def test_clicks_below_the_lines_change_nothing(self) -> None:
        start = commits(3, at=1)
        for row in (3, 5, 11):
            with self.subTest(row=row):
                result, _ = run_with(start, press(row), release(row), Key("q"), base=BASE)
                self.assertEqual(result, start)

    def test_click_on_the_status_line_of_a_long_list_changes_nothing(self) -> None:
        start = commits(30, at=1)
        result, _ = run_with(start, press(7), release(7), Key("q"), height=8)
        self.assertEqual(result, start)

    def test_clicks_do_nothing_in_a_small_window(self) -> None:
        start = commits(6, at=1)
        for column in (0, 10):
            with self.subTest(column=column):
                events = [press(3, column), release(3, column), Key("q")]
                result, _ = run_with(start, *events, width=MIN_WIDTH - 1)
                self.assertEqual(result, start)

    def test_middle_and_right_buttons_do_nothing(self) -> None:
        start = commits(6, at=1)
        for kind in (MouseKind.MIDDLE_PRESS, MouseKind.RIGHT_PRESS):
            with self.subTest(kind=kind):
                result, _ = run_with(start, Mouse(kind, 3, 10), Key("q"))
                self.assertEqual(result, start)

    def test_a_click_is_no_undo_step(self) -> None:
        start = commits(6)
        result, _ = run_with(start, Key("]"), press(4), release(4), Key("ctrl+z"), Key("q"))
        self.assertEqual(result, start)


class DoubleClickTest(UiTestCase):
    def test_double_click_toggles_the_line_in_the_selection(self) -> None:
        result, _ = run_with(commits(6), *click(3), *click(3), Key("q"))
        assert result is not None
        self.assertEqual(result.selection, {3})
        self.assertEqual(result.highlight, 3)
        result, _ = run_with(commits(6, selection={3}), *click(3), *click(3), Key("q"))
        assert result is not None
        self.assertEqual(result.selection, set())

    def test_each_double_click_toggles_once(self) -> None:
        result, _ = run_with(commits(6), *click(3), *click(3), *click(3), Key("q"))
        assert result is not None
        self.assertEqual(result.selection, {3})
        result, _ = run_with(commits(6), *click(3), *click(3), *click(3), *click(3), Key("q"))
        assert result is not None
        self.assertEqual(result.selection, set())

    def test_double_click_lasts_the_interval(self) -> None:
        for pause, selection in ((DOUBLE_CLICK_INTERVAL, {3}), (DOUBLE_CLICK_INTERVAL + 1, set())):
            with self.subTest(pause=pause):
                result, _ = run_with(commits(6), *click(3), Pause(pause), *click(3), Key("q"))
                assert result is not None
                self.assertEqual(result.selection, selection)
                self.assertEqual(result.highlight, 3)

    def test_presses_on_two_lines_are_no_double_click(self) -> None:
        result, _ = run_with(commits(6), *click(3), *click(4), Key("q"))
        assert result is not None
        self.assertEqual(result.selection, set())
        self.assertEqual(result.highlight, 4)

    def test_a_press_in_between_ends_the_double_click(self) -> None:
        # The gutter of another line, and an empty row
        for between, selection in ((click(2, 0), {2}), (click(8), set())):
            with self.subTest(between=between):
                result, _ = run_with(commits(6), *click(3), *between, *click(3), Key("q"))
                assert result is not None
                self.assertEqual(result.selection, selection)

    def test_second_press_starts_no_drag(self) -> None:
        start = commits(6)
        result, _ = run_with(start, *click(3), press(3), move(5), release(5), Key("q"))
        assert result is not None
        self.assertEqual(result.line_ids, start.line_ids)
        self.assertEqual(result.selection, {3})

    def test_a_drag_is_no_click(self) -> None:
        result, _ = run_with(commits(6), press(3), move(4), release(4), *click(4), Key("q"))
        assert result is not None
        self.assertEqual(result.line_ids, (0, 1, 2, 4, 3, 5))
        self.assertEqual(result.selection, set())

    def test_double_click_is_no_undo_step(self) -> None:
        start = commits(6)
        result, _ = run_with(start, Key("]"), *click(3), *click(3), Key("ctrl+z"), Key("q"))
        self.assertEqual(result, start)


class WheelTest(UiTestCase):
    def test_wheel_moves_the_highlight_one_line(self) -> None:
        start = commits(6, at=2)
        result, _ = run_with(start, WHEEL_DOWN, Key("q"))
        self.assertEqual(index_of_highlight(result), 3)
        result, _ = run_with(start, WHEEL_UP, WHEEL_UP, Key("q"))
        self.assertEqual(index_of_highlight(result), 0)

    def test_view_follows_the_wheel(self) -> None:
        events = [WHEEL_DOWN] * 12 + [WHEEL_UP] * 8
        result, terminal = run_with(commits(30), *events, Key("q"), base=BASE, height=8)
        self.assertEqual(index_of_highlight(result), 4)
        for shown in terminal.seen:
            self.assertTrue(shown.has_highlight_bar(), "\n".join(shown.rows))

    def test_wheel_works_in_a_small_window(self) -> None:
        result, _ = run_with(commits(6, at=2), WHEEL_DOWN, Key("q"), height=MIN_HEIGHT - 1)
        self.assertEqual(index_of_highlight(result), 3)

    def test_wheel_on_an_empty_list(self) -> None:
        result, _ = run_with(make_state([]), WHEEL_DOWN, WHEEL_UP, Key("a"), Key("y"))
        self.assertIsNone(result)

    def test_wheel_is_no_undo_step(self) -> None:
        start = commits(6)
        result, _ = run_with(start, Key("]"), WHEEL_DOWN, Key("ctrl+z"), Key("q"))
        self.assertEqual(result, start)


class DragAndDropTest(UiTestCase):
    def test_dragged_line_follows_the_pointer(self) -> None:
        result, _ = run_with(commits(6), press(0), move(1), move(3), release(3), Key("q"))
        assert result is not None
        self.assertEqual(result.line_ids, (1, 2, 3, 0, 4, 5))
        self.assertEqual(result.highlight, 0)

    def test_preview_shows_the_line_at_the_pointer_before_the_release(self) -> None:
        _, terminal = run_with(commits(6), press(0), move(3), release(3), Key("q"))
        shown = terminal.seen[2]
        self.assertEqual(shown.row_of("subject 00"), 3)
        self.assertTrue(shown.attributes_of("subject 00") & curses.A_REVERSE)

    def test_moves_within_the_row_of_the_press_change_nothing(self) -> None:
        start = commits(6, selection={1, 3})
        result, _ = run_with(start, press(3), move(3, 30), release(3, 30), Key("q"))
        assert result is not None
        self.assertEqual(result.line_ids, start.line_ids)

    def test_selected_line_takes_the_selection_along(self) -> None:
        result, _ = run_with(commits(6, selection={1, 3}), press(3), move(1), release(1), Key("q"))
        assert result is not None
        self.assertEqual(result.line_ids, (1, 3, 0, 2, 4, 5))
        self.assertEqual(result.selection, {1, 3})

    def test_unselected_line_moves_alone_and_the_selection_stays(self) -> None:
        result, _ = run_with(commits(6, selection={1, 3}), press(4), move(0), release(0), Key("q"))
        assert result is not None
        self.assertEqual(result.line_ids, (4, 0, 1, 2, 3, 5))
        self.assertEqual(result.selection, {1, 3})
        self.assertEqual(result.highlight, 4)

    def test_esc_cancels_the_drag_and_keeps_the_selection(self) -> None:
        start = commits(6, selection={1, 3})
        result, terminal = run_with(start, press(0), move(4), Key("esc"), release(4), Key("q"))
        assert result is not None
        self.assertEqual(result.line_ids, start.line_ids)
        self.assertEqual(result.selection, {1, 3})
        self.assertEqual(terminal.seen[3].row_of("subject 00"), 0)

    def test_drop_is_one_undo_step(self) -> None:
        start = commits(6)
        drag = [press(0), move(1), move(2), move(3), release(3)]
        result, _ = run_with(start, *drag, Key("ctrl+z"), Key("q"))
        self.assertEqual(result, start)
        result, _ = run_with(start, *drag, Key("ctrl+z"), Key("ctrl+y"), Key("q"))
        assert result is not None
        self.assertEqual(result.line_ids, (1, 2, 3, 0, 4, 5))

    def test_drop_on_its_own_place_is_no_undo_step(self) -> None:
        start = commits(6)
        drag = [press(1), move(3), move(1), release(1)]
        result, _ = run_with(start, Key("]"), *drag, Key("ctrl+z"), Key("q"))
        self.assertEqual(result, start)

    def test_press_in_the_gutter_starts_no_drag(self) -> None:
        start = commits(6)
        result, _ = run_with(start, press(0, 0), move(3, 0), release(3, 0), Key("q"))
        assert result is not None
        self.assertEqual(result.line_ids, start.line_ids)
        self.assertEqual(result.selection, {0})

    def test_other_input_waits_until_the_drag_ends(self) -> None:
        start = commits(6)
        waiting = [Key("d"), Key("q"), Key("x"), Key("v"), WHEEL_DOWN, Mouse(MouseKind.RIGHT_PRESS, 4, 10)]
        result, terminal = run_with(start, press(0), move(2), *waiting, release(2), Key("q"))
        self.assertEqual(result, model.drag_to(start, 0, 2))
        self.assertEqual(terminal.programs, [])

    def test_press_during_a_drag_drops_it(self) -> None:
        start = commits(6)
        result, _ = run_with(start, press(0), move(2), press(5), Key("q"))
        self.assertEqual(result, model.drag_to(start, 0, 2))

    def test_pointer_below_the_list_rows_keeps_the_line_on_the_last_one(self) -> None:
        start = commits(10)
        result, _ = run_with(start, press(0), move(5), release(5), Key("q"), height=6)
        self.assertEqual(result, model.drag_to(start, 0, 4))

    def test_middle_button_drags_nothing(self) -> None:
        start = commits(6)
        drag = [Mouse(MouseKind.MIDDLE_PRESS, 0, 10), move(3), Mouse(MouseKind.MIDDLE_RELEASE, 3, 10)]
        result, _ = run_with(start, *drag, Key("q"))
        self.assertEqual(result, start)

    def test_view_stays_still_when_the_preview_puts_the_line_last(self) -> None:
        # Seven lines fill the list rows, so the base line would show only if the view moved down
        _, terminal = run_with(commits(7), press(0), move(6), release(6), Key("q"), base=BASE, height=8)
        shown = terminal.seen[2]
        self.assertEqual(shown.row_of("subject 00"), 6)
        self.assertNotIn("Base subject", "".join(shown.rows))

    def test_moves_in_a_small_window_are_ignored(self) -> None:
        start = commits(10)
        events = [press(0), move(3), Size(MIN_HEIGHT - 1, 100), move(1), Size(12, 100), release(1)]
        result, terminal = run_with(start, *events, Key("q"))
        self.assertEqual(result, model.drag_to(start, 0, 3))
        self.assertIsNone(terminal.timeouts[3])


class AutoScrollTest(UiTestCase):
    def test_resting_on_the_last_row_scrolls_down_and_the_line_moves_along(self) -> None:
        start = commits(20)
        events = [press(2), move(4), Tick(), Tick(), Tick(), release(4)]
        result, terminal = run_with(start, *events, Key("q"), height=6)
        self.assertEqual(terminal.timeouts[2:6], [SCROLL_INTERVAL] * 4)
        shown = terminal.seen[5]
        self.assertIn("subject 04", shown.rows[0])
        self.assertEqual(shown.row_of("subject 02"), 4)
        self.assertEqual(result, model.drag_to(start, 2, 7))

    def test_resting_on_the_top_row_scrolls_up(self) -> None:
        start = commits(20, at=15)
        events = [press(4), move(0), Tick(), Tick(), release(0)]
        result, terminal = run_with(start, *events, Key("q"), height=6)
        self.assertEqual(terminal.timeouts[2:5], [SCROLL_INTERVAL] * 3)
        self.assertEqual(result, model.drag_to(start, 15, 9))

    def test_scrolling_stops_once_the_base_line_shows(self) -> None:
        start = commits(8)
        events = [press(0), move(5), Tick(), Tick(), Tick(), Tick(), release(5)]
        result, terminal = run_with(start, *events, Key("q"), base=BASE, height=6)
        self.assertEqual(terminal.timeouts[2:7], [SCROLL_INTERVAL] * 4 + [None])
        self.assertIn("Base subject", terminal.seen[6].rows[4])
        self.assertEqual(result, model.drag_to(start, 0, 7))

    def test_scrolling_stops_at_the_first_line(self) -> None:
        start = commits(20, at=15)
        events = [press(4), move(0), *[Tick()] * 11, release(0)]
        result, terminal = run_with(start, *events, Key("q"), height=6)
        self.assertEqual(terminal.timeouts[2:14], [SCROLL_INTERVAL] * 11 + [None])
        self.assertEqual(result, model.drag_to(start, 15, 0))

    def test_no_timeout_without_a_drag_on_an_edge(self) -> None:
        events = [press(4), release(4), press(2), move(3), release(3), WHEEL_DOWN]
        _, terminal = run_with(commits(20), *events, Key("q"), height=6)
        self.assertEqual(set(terminal.timeouts), {None})

    def test_esc_while_scrolling_leaves_the_list_as_it_was(self) -> None:
        start = commits(20)
        result, _ = run_with(start, press(2), move(4), Tick(), Tick(), Key("esc"), Key("q"), height=6)
        assert result is not None
        self.assertEqual(result.line_ids, start.line_ids)


KEEP = Action.FIXUP_KEEP_MESSAGE
EDIT = Action.FIXUP_EDIT_MESSAGE
PICK = Action.PICK
FIXUP = Action.FIXUP
# The start of the question that the status line asks in a message prompt
QUESTION = "Keep which message"


def actions_of(state: State | None) -> list[Action]:
    """The action of every commit in state, in screen order."""
    assert state is not None
    return [line.todo.action for line in state.lines if isinstance(line.todo, CommitLine)]


def highlight_row(shown: Shown) -> int:
    """The row drawn reversed across its last column."""
    return next(row for row, attributes in enumerate(shown.attributes) if attributes[-1] & curses.A_REVERSE)


class MessagePromptTest(UiTestCase):
    def test_prompt_dims_the_lines_outside_the_chain_and_highlights_its_root(self) -> None:
        # Lines 1 and 2 fold into line 3
        _, terminal = run_with(commits(6, selection={1, 2}), Key("C"), Key("esc"), Key("q"))
        shown = terminal.seen[1]
        self.assertIn(QUESTION, shown.rows[-1])
        self.assertNotIn(" of ", shown.rows[-1])
        for subject in ("subject 00", "subject 04", "subject 05"):
            self.assertTrue(shown.attributes_of(subject) & curses.A_DIM, subject)
        for subject in ("subject 01", "subject 02", "subject 03"):
            self.assertFalse(shown.attributes_of(subject) & curses.A_DIM, subject)
        self.assertEqual(highlight_row(shown), 3)
        self.assertIn("fixup", shown.rows[1])
        closed = terminal.seen[2]
        self.assertNotIn(QUESTION, closed.rows[-1])
        self.assertFalse(closed.attributes_of("subject 05") & curses.A_DIM)
        self.assertEqual(highlight_row(closed), 0)

    def test_arrows_and_k_j_move_only_among_the_chain_members(self) -> None:
        texts = ["pick 0000000 subject 00", "break", "pick 2222222 subject 02", "pick 3333333 subject 03"]
        keys = [Key(name) for name in ("up", "k", "k", "down", "j", "j", "up", "up")]
        result, terminal = run_with(
            make_state(texts, selection=[0, 2]), Key("C"), *keys, Key("enter"), Key("q")
        )
        self.assertEqual(
            [highlight_row(shown) for shown in terminal.seen[1:10]], [3, 2, 0, 0, 2, 3, 3, 2, 0]
        )
        self.assertTrue(terminal.seen[1].attributes_of("break") & curses.A_DIM)
        self.assertEqual(actions_of(result), [KEEP, FIXUP, PICK])

    def test_enter_keeps_the_message_of_the_highlighted_commit(self) -> None:
        for name, action in (("C", KEEP), ("c", EDIT)):
            with self.subTest(key=name):
                start = commits(6, at=4, selection={1, 2})
                result, _ = run_with(start, Key(name), Key("up"), Key("enter"), Key("q"))
                self.assertEqual(actions_of(result), [PICK, FIXUP, action, PICK, PICK, PICK])
                assert result is not None
                self.assertEqual(result.highlight, 4)
                self.assertEqual(result.selection, {1, 2})

    def test_each_chain_gets_its_own_prompt_from_top_to_bottom(self) -> None:
        # Line 0 folds into line 1, line 2 into line 3
        events = [Key("c"), Key("up"), Key("enter"), Key("enter"), Key("q")]
        result, terminal = run_with(commits(6, selection={0, 2}), *events)
        self.assertEqual(actions_of(result), [EDIT, PICK, FIXUP, PICK, PICK, PICK])
        first, second = terminal.seen[1], terminal.seen[3]
        self.assertIn("1 of 2", first.rows[-1])
        self.assertEqual(highlight_row(first), 1)
        self.assertTrue(first.attributes_of("subject 02") & curses.A_DIM)
        self.assertIn("2 of 2", second.rows[-1])
        self.assertEqual(highlight_row(second), 3)
        self.assertTrue(second.attributes_of("subject 00") & curses.A_DIM)
        self.assertIn("fixup -c", second.rows[0])

    def test_ctrl_z_steps_back_to_the_previous_chain_as_it_opened(self) -> None:
        events = [Key("C"), Key("up"), Key("enter"), Key("ctrl+z"), Key("enter"), Key("enter"), Key("q")]
        result, terminal = run_with(commits(6, selection={0, 2}), *events)
        self.assertEqual(terminal.seen[4], terminal.seen[1])
        self.assertEqual(actions_of(result), [FIXUP, PICK, FIXUP, PICK, PICK, PICK])

    def test_ctrl_z_in_the_first_prompt_cancels(self) -> None:
        start = commits(6, selection={0, 2})
        result, terminal = run_with(start, Key("C"), Key("ctrl+z"), Key("q"))
        self.assertEqual(result, start)
        self.assertNotIn(QUESTION, terminal.seen[2].rows[-1])

    def test_esc_cancels_the_whole_operation(self) -> None:
        start = commits(6, at=4, selection={0, 2})
        for answers in ([], [Key("up"), Key("enter")]):
            with self.subTest(answers=answers):
                result, _ = run_with(start, Key("C"), *answers, Key("esc"), Key("q"))
                self.assertEqual(result, start)

    def test_the_whole_operation_is_one_undo_step(self) -> None:
        start = commits(6, selection={0, 2})
        answers = [Key("C"), Key("up"), Key("enter"), Key("enter")]
        result, _ = run_with(start, *answers, Key("ctrl+z"), Key("q"))
        self.assertEqual(result, start)
        # No prompt reopens, so q quits right after the redo
        result, _ = run_with(start, *answers, Key("ctrl+z"), Key("ctrl+y"), Key("q"))
        self.assertEqual(actions_of(result), [KEEP, PICK, FIXUP, PICK, PICK, PICK])

    def test_targets_without_a_chain_to_ask_get_no_prompt(self) -> None:
        start = commits(3, selection={1, 2})
        result, terminal = run_with(start, Key("C"), Key("ctrl+z"), Key("q"))
        self.assertNotIn(QUESTION, terminal.seen[1].rows[-1])
        self.assertIn("fixup", terminal.seen[1].rows[2])
        self.assertEqual(result, start)

    def test_other_input_does_nothing_in_the_prompt(self) -> None:
        start = commits(6, selection={1, 2})
        ignored = [
            Key("d"),
            Key("q"),
            Key("]"),
            Key("C"),
            Key(" "),
            Key("pagedown"),
            Key("a"),
            Key("ctrl+y"),
            Key("x"),
            Key("v"),
        ]
        events = [Key("C"), *ignored, Unknown("\x1b[99~"), Size(10, 80), Key("enter"), Key("q")]
        result, terminal = run_with(start, *events)
        self.assertEqual(terminal.programs, [])
        assert result is not None
        self.assertEqual(result.line_ids, start.line_ids)
        self.assertEqual(result.selection, {1, 2})
        self.assertEqual(actions_of(result), [PICK, FIXUP, FIXUP, PICK, PICK, PICK])

    def test_view_follows_the_prompt_highlight_and_returns_afterwards(self) -> None:
        # Lines 2 to 18 fold into line 19 already
        texts = [
            f"{'pick' if i in (0, 1, 19) else 'fixup'} {i:07d}abcdef subject {i:02d}" for i in range(20)
        ]
        start = make_state(texts, selection=[0, 1])
        _, terminal = run_with(start, Key("C"), Key("up"), Key("esc"), Key("q"), base=BASE, height=8)
        opened = terminal.seen[1]
        self.assertTrue(opened.attributes_of("subject 19") & curses.A_REVERSE)
        opened.row_of("Base subject")
        self.assertTrue(terminal.seen[2].attributes_of("subject 18") & curses.A_REVERSE)
        self.assertIn("subject 00", terminal.seen[3].rows[0])

    def test_question_mark_shows_the_help_and_returns_to_the_prompt(self) -> None:
        start = commits(6, selection={1, 2})
        result, terminal = run_with(start, Key("C"), Key("?"), Key("q"), Key("enter"), Key("q"))
        terminal.seen[2].row_of("Key bindings")
        self.assertEqual(terminal.seen[3], terminal.seen[1])
        self.assertEqual(actions_of(result), [PICK, FIXUP, FIXUP, PICK, PICK, PICK])


class PromptMouseTest(UiTestCase):
    # Lines 1 and 2 fold into line 3 in the prompts that commits(6, selection={1, 2}) opens

    def test_click_highlights_a_chain_member_and_enter_keeps_its_message(self) -> None:
        result, terminal = run_with(
            commits(6, selection={1, 2}), Key("C"), *click(1), Key("enter"), Key("q")
        )
        self.assertEqual(highlight_row(terminal.seen[2]), 1)
        self.assertEqual(actions_of(result), [PICK, KEEP, FIXUP, PICK, PICK, PICK])
        assert result is not None
        self.assertEqual(result.selection, {1, 2})

    def test_click_in_the_gutter_highlights_without_selecting(self) -> None:
        result, _ = run_with(commits(6, selection={1, 2}), Key("C"), *click(2, 0), Key("enter"), Key("q"))
        self.assertEqual(actions_of(result), [PICK, FIXUP, KEEP, PICK, PICK, PICK])
        assert result is not None
        self.assertEqual(result.selection, {1, 2})

    def test_clicks_outside_the_chain_change_nothing(self) -> None:
        # Lines outside the chain, the gutter of one, the base line, an empty row and the status line
        clicks = [*click(0), *click(0), *click(4), *click(5, 0), *click(6), *click(8), *click(11)]
        events = [Key("C"), *clicks, Key("enter"), Key("q")]
        result, terminal = run_with(commits(6, selection={1, 2}), *events, base=BASE)
        for shown in terminal.seen[1:-1]:
            self.assertEqual(highlight_row(shown), 3)
        self.assertEqual(actions_of(result), [PICK, FIXUP, FIXUP, PICK, PICK, PICK])
        assert result is not None
        self.assertEqual(result.selection, {1, 2})

    def test_double_click_keeps_the_message(self) -> None:
        for pause in (0, DOUBLE_CLICK_INTERVAL):
            with self.subTest(pause=pause):
                events = [Key("C"), *click(1), Pause(pause), *click(1), Key("q")]
                result, _ = run_with(commits(6, selection={1, 2}), *events)
                self.assertEqual(actions_of(result), [PICK, KEEP, FIXUP, PICK, PICK, PICK])

    def test_slow_clicks_are_no_double_click(self) -> None:
        start = commits(6, selection={1, 2})
        events = [Key("C"), *click(1), Pause(DOUBLE_CLICK_INTERVAL + 1), *click(1), Key("esc"), Key("q")]
        result, terminal = run_with(start, *events)
        self.assertIn(QUESTION, terminal.seen[5].rows[-1])
        self.assertEqual(result, start)

    def test_presses_on_two_lines_are_no_double_click(self) -> None:
        start = commits(6, selection={1, 2})
        for clicks in ([*click(1), *click(2)], [*click(1), *click(0), *click(1)]):
            with self.subTest(clicks=clicks):
                result, terminal = run_with(start, Key("C"), *clicks, Key("esc"), Key("q"))
                self.assertIn(QUESTION, terminal.seen[-2].rows[-1])
                self.assertEqual(result, start)

    def test_double_click_moves_on_to_the_next_chain(self) -> None:
        # Line 0 folds into line 1, line 2 into line 3
        events = [Key("c"), *click(0), *click(0), *click(2), *click(2), Key("q")]
        result, terminal = run_with(commits(6, selection={0, 2}), *events)
        self.assertIn("2 of 2", terminal.seen[5].rows[-1])
        self.assertEqual(actions_of(result), [EDIT, PICK, EDIT, PICK, PICK, PICK])

    def test_a_choice_ends_the_double_click(self) -> None:
        # Back in the first prompt, the next press on the same line is a click of its own
        start = commits(6, selection={0, 2})
        events = [Key("C"), *click(0), Key("enter"), Key("ctrl+z"), *click(0), Key("esc"), Key("q")]
        result, terminal = run_with(start, *events)
        self.assertIn("1 of 2", terminal.seen[-2].rows[-1])
        self.assertEqual(result, start)

    def test_wheel_moves_the_highlight_among_the_chain_members(self) -> None:
        texts = ["pick 0000000 subject 00", "break", "pick 2222222 subject 02", "pick 3333333 subject 03"]
        events = [Key("C"), WHEEL_UP, WHEEL_UP, WHEEL_UP, WHEEL_DOWN, Key("enter"), Key("q")]
        result, terminal = run_with(make_state(texts, selection=[0, 2]), *events)
        self.assertEqual([highlight_row(shown) for shown in terminal.seen[1:6]], [3, 2, 0, 0, 2])
        self.assertEqual(actions_of(result), [FIXUP, KEEP, PICK])

    def test_press_and_move_drag_nothing(self) -> None:
        start = commits(6, selection={1, 2})
        result, _ = run_with(start, Key("C"), press(1), move(4), release(4), Key("enter"), Key("q"))
        assert result is not None
        self.assertEqual(result.line_ids, start.line_ids)
        self.assertEqual(actions_of(result), [PICK, KEEP, FIXUP, PICK, PICK, PICK])

    def test_clicks_do_nothing_in_a_small_window(self) -> None:
        events = [Key("C"), *click(1), *click(1), Key("enter"), Key("q")]
        result, _ = run_with(commits(6, selection={1, 2}), *events, width=MIN_WIDTH - 1)
        self.assertEqual(actions_of(result), [PICK, FIXUP, FIXUP, PICK, PICK, PICK])


class MinimumSizeTest(UiTestCase):
    def test_smaller_window_shows_only_a_message(self) -> None:
        for height, width in ((MIN_HEIGHT - 1, MIN_WIDTH), (MIN_HEIGHT, MIN_WIDTH - 1)):
            with self.subTest(height=height, width=width):
                _, terminal = run_with(commits(3), Key("q"), base=BASE, height=height, width=width)
                shown = terminal.seen[0]
                shown.row_of(TOO_SMALL)
                self.assertNotIn("subject", "".join(shown.rows))
                self.assertNotIn("?", shown.rows[-1])

    def test_smallest_window_shows_a_line_with_its_hash_and_the_base(self) -> None:
        state = commits(1, action="reword")
        _, terminal = run_with(state, Key("q"), base=BASE, height=MIN_HEIGHT, width=MIN_WIDTH)
        shown = terminal.seen[0]
        self.assertIn("reword", shown.rows[0])
        self.assertTrue(shown.rows[0].endswith("0000000"))
        self.assertTrue(shown.rows[1].endswith("9876543"))
        self.assertIn("?", shown.rows[2])

    def test_help_gives_way_to_the_message_too(self) -> None:
        _, terminal = run_with(commits(3), Key("?"), Key("q"), Key("q"), height=MIN_HEIGHT - 1)
        self.assertEqual(terminal.seen[1], terminal.seen[0])

    def test_keys_keep_working_in_a_small_window(self) -> None:
        start = commits(6, at=2)
        result, _ = run_with(start, Key("]"), Key("q"), height=MIN_HEIGHT - 1)
        self.assertEqual(result, model.move_down(start))

    def test_list_returns_when_the_window_grows_again(self) -> None:
        _, terminal = run_with(commits(3, at=1), Size(MIN_HEIGHT - 1, MIN_WIDTH), Size(12, 60), Key("q"))
        terminal.seen[1].row_of(TOO_SMALL)
        self.assertTrue(terminal.seen[2].attributes_of("subject 01") & curses.A_REVERSE)

    def test_any_size_is_drawn_without_errors(self) -> None:
        start = make_state(["pick 1111111 newer", "squash 2222222 older"], selection={0})
        events = [Key("?"), Key("q"), Key("q"), Key("a"), Key("n"), Key("end"), Key("a"), Key("y")]
        for height in range(1, MIN_HEIGHT + 3):
            for width in range(1, MIN_WIDTH + 3):
                with self.subTest(height=height, width=width):
                    result, _ = run_with(start, *events, base=BASE, height=height, width=width)
                    self.assertIsNone(result)

    def test_any_size_takes_mouse_input_without_errors(self) -> None:
        start = commits(6, at=2, selection={1})
        drop = [press(0), move(1), move(5), Tick(), release(5)]
        cancel = [press(2), move(0), Tick(), Key("esc"), release(0)]
        events = [*drop, *cancel, press(1, 0), *click(2), *click(2), WHEEL_DOWN, Key("a"), Key("y")]
        for height in range(1, MIN_HEIGHT + 3):
            for width in range(1, MIN_WIDTH + 3):
                with self.subTest(height=height, width=width):
                    result, _ = run_with(start, *events, base=BASE, height=height, width=width)
                    self.assertIsNone(result)

    def test_any_size_takes_prompt_input_without_errors(self) -> None:
        start = commits(6, at=2, selection={0, 2})
        answers = [Key("C"), Key("up"), Key("enter"), Key("ctrl+z"), Key("down"), Key("enter"), Key("enter")]
        mouse = [Key("C"), WHEEL_UP, WHEEL_DOWN, *click(0), *click(1), *click(1)]
        events = [*answers, *mouse, Key("C"), Key("?"), Key("q"), Key("esc"), Key("a"), Key("y")]
        for height in range(1, MIN_HEIGHT + 3):
            for width in range(1, MIN_WIDTH + 3):
                with self.subTest(height=height, width=width):
                    result, _ = run_with(start, *events, base=BASE, height=height, width=width)
                    self.assertIsNone(result)


if __name__ == "__main__":
    unittest.main()
