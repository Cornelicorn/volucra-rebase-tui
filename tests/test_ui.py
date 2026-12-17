import curses
import dataclasses
import unittest
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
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
    UnknownLine,
    parse_todo,
)
from volucra_rebase_tui.terminal import Event, Key, Resize, Terminal, Unknown
from volucra_rebase_tui.ui import (
    HELP,
    MIN_HEIGHT,
    MIN_WIDTH,
    TOO_SMALL,
    Base,
    row_text,
    run,
    scroll_offset,
)

BASE = Base("onto", "9876543210fedcba", "Base subject")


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
    """What the screen showed: the text of every row and the attributes of every cell."""

    rows: tuple[str, ...]
    attributes: tuple[tuple[int, ...], ...]

    def row_of(self, text: str) -> int:
        """The first row that contains text."""
        for row, shown_text in enumerate(self.rows):
            if text in shown_text:
                return row
        raise AssertionError(f"{text!r} isn't on the screen:\n" + "\n".join(self.rows))

    def attributes_of(self, text: str) -> int:
        """The attributes of the first character of text on the screen."""
        row = self.row_of(text)
        return self.attributes[row][self.rows[row].index(text)]

    def has_highlight_bar(self) -> bool:
        """Whether a row is drawn reversed across its last column."""
        return any(attributes[-1] & curses.A_REVERSE for attributes in self.attributes)


class FakeScreen:
    """Stands in for the curses window and keeps what was drawn on it.

    Like curses, it refuses writes outside the window and into the bottom-right cell. It also refuses
    text that would wrap onto the next row, which curses allows, because wrapped text garbles the screen.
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
        end = column + len(written)
        if not (0 <= row < self.height and 0 <= column < self.width) or end > self.width:
            raise curses.error(f"addnstr() at row {row}, column {column} past the window")
        if row == self.height - 1 and end == self.width:
            raise curses.error("addnstr() into the bottom-right cell")
        for i, char in enumerate(written):
            self.chars[row][column + i] = char
            self.cell_attributes[row][column + i] = attributes

    def shown(self) -> Shown:
        return Shown(
            tuple("".join(chars) for chars in self.chars),
            tuple(tuple(attributes) for attributes in self.cell_attributes),
        )


@dataclass(frozen=True)
class Size:
    """A queued resize of the fake terminal to height and width."""

    height: int
    width: int


class FakeTerminal:
    """Stands in for the terminal: hands out queued events and keeps what the screen showed before each."""

    def __init__(self, events: Sequence[Event | Size], height: int, width: int) -> None:
        self.screen = FakeScreen(height, width)
        self.events = list(events)
        self.seen: list[Shown] = []

    def read_event(self) -> Event:
        self.seen.append(self.screen.shown())
        if not self.events:
            raise AssertionError("the tool waits for more input after the last queued event")
        event = self.events.pop(0)
        if isinstance(event, Size):
            self.screen.resize(event.height, event.width)
            return Resize()
        return event


def run_with(
    state: State, *events: Event | Size, base: Base | None = None, height: int = 12, width: int = 100
) -> tuple[State | None, FakeTerminal]:
    """What run returns for state after events, and the fake terminal it ran on."""
    terminal = FakeTerminal(events, height, width)
    return run(cast("Terminal", terminal), state, base), terminal


class UiTestCase(unittest.TestCase):
    def setUp(self) -> None:
        # Colours need a real terminal; without them, the tool falls back to plain attributes
        self.enterContext(patch("curses.has_colors", return_value=False))


class RowTextTest(unittest.TestCase):
    def test_commit_shows_action_short_hash_and_subject(self) -> None:
        text = row_text(CommitLine(Action.REWORD, CommitHash("0123456789abcdef"), "Fix the parser"))
        self.assertTrue(text.startswith("reword"))
        self.assertIn("0123456 Fix the parser", text)
        self.assertNotIn("01234567", text)

    def test_fixup_flags_show_as_their_own_actions(self) -> None:
        for action in (Action.FIXUP_KEEP_MESSAGE, Action.FIXUP_EDIT_MESSAGE):
            with self.subTest(action=action):
                text = row_text(CommitLine(action, CommitHash("0123456789"), "Subject"))
                self.assertTrue(text.startswith(action.value))

    def test_hashes_line_up_whatever_the_action(self) -> None:
        columns = {
            row_text(CommitLine(action, CommitHash("0123456789"), "Subject")).index("0123456")
            for action in Action
        }
        self.assertEqual(len(columns), 1)

    def test_command_text_starts_in_the_hash_column(self) -> None:
        hash_column = row_text(CommitLine(Action.PICK, CommitHash("0123456789"), "Subject")).index("0123456")
        for command in Command:
            with self.subTest(command=command):
                text = row_text(CommandLine(command, "argument"))
                self.assertTrue(text.startswith(command.value))
                self.assertEqual(text.index("argument"), hash_column)

    def test_comment_marker_before_the_subject_is_left_out(self) -> None:
        # git writes "pick <hash> # <subject>" with some rebase.instructionFormat settings
        text = row_text(CommitLine(Action.PICK, CommitHash("0123456789"), "# Fix the parser"))
        self.assertIn("0123456 Fix the parser", text)

    def test_break_and_unknown_lines_show_as_written(self) -> None:
        self.assertEqual(row_text(BreakLine()), "break")
        self.assertEqual(row_text(UnknownLine("frobnicate x y")), "frobnicate x y")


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


if __name__ == "__main__":
    unittest.main()
