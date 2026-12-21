import curses
import io
import os
import signal
import subprocess
import unittest
from contextlib import redirect_stdout
from functools import partial
from types import FrameType
from typing import NoReturn, cast
from unittest.mock import Mock, patch

from volucra_rebase_tui.terminal import (
    EXIT_SIGNALS,
    MIDDLE_PRESS_BIT,
    MIDDLE_RELEASE_BIT,
    MOVE_BIT,
    PRESS_BIT,
    RELEASE_BIT,
    RIGHT_PRESS_BIT,
    RIGHT_RELEASE_BIT,
    WHEEL_DOWN_BIT,
    WHEEL_UP_BIT,
    XTERM_MOUSE_WITH_KEY_DISABLE,
    XTERM_MOUSE_WITH_KEY_ENABLE,
    Key,
    Mouse,
    MouseKind,
    Resize,
    Terminal,
    Tick,
    Unknown,
    attach_tty,
    key_from_char,
    key_from_name,
    mouse_from_state,
    mouse_supported,
)

# curses gives modified keys their codes at runtime, so these stand in for them
ALT_UP_CODE = 600
CTRL_UP_CODE = 601
KEY_NAMES = {curses.KEY_UP: b"KEY_UP", ALT_UP_CODE: b"kUP3", CTRL_UP_CODE: b"kUP5"}

# What tmux sent with TERM=screen-256color, where curses doesn't decode them
TMUX_SEQUENCES = {
    "\x1b[1;2A": "shift+up",
    "\x1b[1;2B": "shift+down",
    "\x1b[1;3A": "alt+up",
    "\x1b[1;3B": "alt+down",
    "\x1b[1;3H": "alt+home",
    "\x1b[1;3F": "alt+end",
}


class FakeScreen:
    """Stands in for the curses window and hands out queued input.

    Like curses, a negative delay waits for input, and a delay of 0 or more raises curses.error when no
    input is queued. It keeps the delay of each read.
    """

    def __init__(self, inputs: list[str | int]) -> None:
        self.inputs = inputs
        self.delay = -1
        self.read_delays: list[int] = []

    def nodelay(self, flag: bool) -> None:
        self.delay = 0 if flag else -1

    def timeout(self, delay: int) -> None:
        self.delay = delay

    def get_wch(self) -> str | int:
        self.read_delays.append(self.delay)
        if self.inputs:
            return self.inputs.pop(0)
        if self.delay >= 0:
            raise curses.error("no input")
        raise AssertionError("the read would wait for the next key press")


def terminal_with(*inputs: str | int) -> tuple[Terminal, FakeScreen]:
    """A terminal whose screen hands out inputs, with strings split into characters."""
    queue: list[str | int] = []
    for item in inputs:
        if isinstance(item, str):
            queue.extend(item)
        else:
            queue.append(item)
    screen = FakeScreen(queue)
    terminal = Terminal()
    terminal._screen = cast("curses.window", screen)
    return terminal, screen


class KeyFromCharTest(unittest.TestCase):
    def test_named_characters(self) -> None:
        cases = {
            "\x1b": "esc",
            "\n": "enter",
            "\r": "enter",
            "\x03": "ctrl+c",
            "\x19": "ctrl+y",
            "\x1a": "ctrl+z",
        }
        for char, name in cases.items():
            with self.subTest(char=char):
                self.assertEqual(key_from_char(char), Key(name))

    def test_printable_characters_are_their_own_key(self) -> None:
        for char in ["p", "C", "[", "}", " ", "?", "ä"]:
            with self.subTest(char=char):
                self.assertEqual(key_from_char(char), Key(char))

    def test_other_control_characters_have_no_key(self) -> None:
        for char in ["\x00", "\x01", "\t", "\x7f"]:
            with self.subTest(char=char):
                self.assertIsNone(key_from_char(char))


class KeyFromNameTest(unittest.TestCase):
    def test_plain_keys(self) -> None:
        cases = {
            "KEY_UP": "up",
            "KEY_DOWN": "down",
            "KEY_LEFT": "left",
            "KEY_RIGHT": "right",
            "KEY_HOME": "home",
            "KEY_END": "end",
            "KEY_PPAGE": "pageup",
            "KEY_NPAGE": "pagedown",
            "KEY_ENTER": "enter",
        }
        for name, key in cases.items():
            with self.subTest(name=name):
                self.assertEqual(key_from_name(name), Key(key))

    def test_shift_arrows_under_both_names(self) -> None:
        cases = {"KEY_SR": "shift+up", "kUP": "shift+up", "KEY_SF": "shift+down", "kDN": "shift+down"}
        for name, key in cases.items():
            with self.subTest(name=name):
                self.assertEqual(key_from_name(name), Key(key))

    def test_alt_keys(self) -> None:
        cases = {"kUP3": "alt+up", "kDN3": "alt+down", "kHOM3": "alt+home", "kEND3": "alt+end"}
        for name, key in cases.items():
            with self.subTest(name=name):
                self.assertEqual(key_from_name(name), Key(key))

    def test_keys_without_binding(self) -> None:
        for name in ["kUP5", "kRIT3", "KEY_F(1)", ""]:
            with self.subTest(name=name):
                self.assertIsNone(key_from_name(name))


class MouseFromStateTest(unittest.TestCase):
    def test_each_bit(self) -> None:
        cases = {
            PRESS_BIT: MouseKind.PRESS,
            RELEASE_BIT: MouseKind.RELEASE,
            MIDDLE_PRESS_BIT: MouseKind.MIDDLE_PRESS,
            MIDDLE_RELEASE_BIT: MouseKind.MIDDLE_RELEASE,
            RIGHT_PRESS_BIT: MouseKind.RIGHT_PRESS,
            RIGHT_RELEASE_BIT: MouseKind.RIGHT_RELEASE,
            MOVE_BIT: MouseKind.MOVE,
            WHEEL_UP_BIT: MouseKind.WHEEL_UP,
        }
        for bit, kind in cases.items():
            with self.subTest(kind=kind):
                self.assertEqual(mouse_from_state(bit, 5, 10), Mouse(kind, row=5, column=10))

    @unittest.skipUnless(mouse_supported(), "this curses has no wheel-down bit")
    def test_wheel_down(self) -> None:
        self.assertEqual(mouse_from_state(WHEEL_DOWN_BIT, 5, 10), Mouse(MouseKind.WHEEL_DOWN, 5, 10))

    def test_move_with_button_held_is_a_move(self) -> None:
        for bit in [PRESS_BIT, MIDDLE_PRESS_BIT, RIGHT_PRESS_BIT]:
            with self.subTest(bit=hex(bit)):
                self.assertEqual(mouse_from_state(bit | MOVE_BIT, 5, 10), Mouse(MouseKind.MOVE, 5, 10))

    def test_other_states_have_no_event(self) -> None:
        for state in [0, curses.BUTTON1_CLICKED, curses.BUTTON2_CLICKED, curses.BUTTON3_DOUBLE_CLICKED]:
            with self.subTest(state=hex(state)):
                self.assertIsNone(mouse_from_state(state, 5, 10))


class ReadEventTest(unittest.TestCase):
    def setUp(self) -> None:
        # keyname() needs a started curses, so a lookup in KEY_NAMES takes its place
        self.enterContext(patch.object(curses, "keyname", side_effect=KEY_NAMES.__getitem__))

    def test_character(self) -> None:
        terminal, _ = terminal_with("p")
        self.assertEqual(terminal.read_event(), Key("p"))

    def test_character_without_key(self) -> None:
        terminal, _ = terminal_with("\x01")
        self.assertEqual(terminal.read_event(), Unknown(repr("\x01")))

    def test_key_codes_are_matched_by_name(self) -> None:
        terminal, _ = terminal_with(curses.KEY_UP, ALT_UP_CODE)
        self.assertEqual(terminal.read_event(), Key("up"))
        self.assertEqual(terminal.read_event(), Key("alt+up"))

    def test_key_code_without_key_shows_its_name(self) -> None:
        terminal, _ = terminal_with(CTRL_UP_CODE)
        self.assertEqual(terminal.read_event(), Unknown("kUP5"))

    def test_resize(self) -> None:
        terminal, _ = terminal_with(curses.KEY_RESIZE)
        self.assertEqual(terminal.read_event(), Resize())


class ReadMouseTest(unittest.TestCase):
    def test_event_at_row_and_column(self) -> None:
        terminal, _ = terminal_with(curses.KEY_MOUSE)
        # getmouse() gives (id, x, y, z, button state), where x is the column
        with patch.object(curses, "getmouse", return_value=(0, 10, 5, 0, PRESS_BIT)):
            self.assertEqual(terminal.read_event(), Mouse(MouseKind.PRESS, row=5, column=10))

    def test_state_without_event(self) -> None:
        terminal, _ = terminal_with(curses.KEY_MOUSE)
        state = curses.BUTTON1_CLICKED
        with patch.object(curses, "getmouse", return_value=(0, 10, 5, 0, state)):
            self.assertEqual(terminal.read_event(), Unknown(hex(state)))

    def test_incomplete_mouse_input(self) -> None:
        terminal, _ = terminal_with(curses.KEY_MOUSE)
        with patch.object(curses, "getmouse", side_effect=curses.error):
            self.assertIsInstance(terminal.read_event(), Unknown)


class EscapeTest(unittest.TestCase):
    def test_esc_alone(self) -> None:
        terminal, _ = terminal_with("\x1b")
        self.assertEqual(terminal.read_event(), Key("esc"))

    def test_sequences_curses_leaves_undecoded(self) -> None:
        for sequence, name in TMUX_SEQUENCES.items():
            with self.subTest(key=name):
                terminal, _ = terminal_with(sequence)
                self.assertEqual(terminal.read_event(), Key(name))

    def test_unknown_sequence_is_swallowed_whole(self) -> None:
        # Ctrl+Up in tmux, none of its characters may act as a key
        terminal, _ = terminal_with("\x1b[1;5A", "q")
        self.assertEqual(terminal.read_event(), Unknown("\x1b[1;5A"))
        self.assertEqual(terminal.read_event(), Key("q"))

    def test_sequence_ends_at_its_final_character(self) -> None:
        for sequence in ["\x1b[3~", "\x1bOP", "\x1b[<0;10;5M"]:
            with self.subTest(sequence=sequence):
                terminal, _ = terminal_with(sequence, "[")
                self.assertEqual(terminal.read_event(), Unknown(sequence))
                self.assertEqual(terminal.read_event(), Key("["))

    def test_alt_and_a_letter_does_not_wait(self) -> None:
        terminal, _ = terminal_with("\x1bp")
        self.assertEqual(terminal.read_event(), Unknown("\x1bp"))

    def test_reads_wait_again_afterwards(self) -> None:
        for inputs in ["\x1b", "\x1b[1;5A", "\x1b[1;3A"]:
            with self.subTest(inputs=inputs):
                terminal, screen = terminal_with(inputs)
                terminal.read_event()
                self.assertEqual(screen.delay, -1)


class TimeoutTest(unittest.TestCase):
    def test_tick_when_nothing_arrives(self) -> None:
        terminal, screen = terminal_with()
        self.assertEqual(terminal.read_event(50), Tick())
        self.assertEqual(screen.read_delays, [50])

    def test_input_before_the_timeout(self) -> None:
        terminal, _ = terminal_with("p")
        self.assertEqual(terminal.read_event(50), Key("p"))

    def test_reads_wait_again_afterwards(self) -> None:
        for inputs in [(), ("p",), ("\x1b[1;3A",)]:
            with self.subTest(inputs=inputs):
                terminal, screen = terminal_with(*inputs)
                terminal.read_event(50)
                self.assertEqual(screen.delay, -1)

    def test_sequence_after_a_timed_read(self) -> None:
        terminal, _ = terminal_with("\x1b[1;3A")
        self.assertEqual(terminal.read_event(50), Key("alt+up"))

    def test_without_timeout_the_read_waits(self) -> None:
        terminal, screen = terminal_with("p")
        terminal.read_event()
        self.assertEqual(screen.read_delays, [-1])


class AttachTtyTest(unittest.TestCase):
    TTY = 7

    def attach(self, terminals: set[int]) -> tuple[Mock, Mock, Mock]:
        """Run attach_tty where only the descriptors in terminals are terminals; return open, dup2, close."""
        with (
            patch("os.isatty", side_effect=lambda fd: fd in terminals),
            patch("os.open", return_value=self.TTY) as open_,
            patch("os.dup2") as dup2,
            patch("os.close") as close,
        ):
            attach_tty()
        return open_, dup2, close

    def test_leaves_terminals_alone(self) -> None:
        open_, dup2, _ = self.attach({0, 1})
        open_.assert_not_called()
        dup2.assert_not_called()

    def test_connects_what_is_not_a_terminal(self) -> None:
        for terminals, fd in (({1}, 0), ({0}, 1), (set(), 0), (set(), 1)):
            with self.subTest(terminals=terminals, fd=fd):
                open_, dup2, close = self.attach(terminals)
                path, flags = open_.call_args.args
                self.assertEqual(path, "/dev/tty")
                self.assertEqual(flags & os.O_ACCMODE, os.O_RDWR)
                dup2.assert_any_call(self.TTY, fd)
                close.assert_called_once_with(self.TTY)

    def test_without_a_terminal_the_error_reaches_the_caller(self) -> None:
        with (
            patch("os.isatty", return_value=False),
            patch("os.open", side_effect=OSError(6, "Device not configured")),
            self.assertRaises(OSError),
        ):
            attach_tty()


class RecordingScreen(FakeScreen):
    """A fake screen that adds the calls that matter for running programs to calls."""

    def __init__(self, calls: list[str]) -> None:
        super().__init__([])
        self.calls = calls

    def clearok(self, flag: bool) -> None:
        self.calls.append(f"clearok {flag}")

    def keypad(self, flag: bool) -> None:
        self.calls.append(f"keypad {flag}")

    def refresh(self) -> None:
        self.calls.append("refresh")


class RecordingStream(io.StringIO):
    """A stdout that adds what is written to it to calls."""

    def __init__(self, calls: list[str]) -> None:
        super().__init__()
        self.calls = calls

    def write(self, text: str) -> int:
        if text:
            self.calls.append(f"write {text!r}")
        return len(text)


class RunProgramTest(unittest.TestCase):
    # The calls while a program runs
    PAUSED = ("def_prog_mode", "endwin", "run", "reset_prog_mode", "clearok True", "refresh")

    def setUp(self) -> None:
        self.calls: list[str] = []
        for name in ("def_prog_mode", "endwin", "reset_prog_mode"):
            self.enterContext(patch.object(curses, name, side_effect=partial(self.calls.append, name)))
        self.enterContext(redirect_stdout(RecordingStream(self.calls)))
        self.terminal = Terminal()
        self.terminal._screen = cast("curses.window", RecordingScreen(self.calls))

    def run_program(self, side_effect: object) -> tuple[int, Mock]:
        """What run_program returns while subprocess.run does side_effect, and the mock of subprocess.run."""
        with patch("subprocess.run", side_effect=side_effect) as run:
            return self.terminal.run_program(["git", "show", "abc"], {"LESS": "R"}), run

    def program(self, *_args: object, **_kwargs: object) -> subprocess.CompletedProcess[bytes]:
        """Stands in for subprocess.run: a program that exits with status 3."""
        self.calls.append("run")
        return subprocess.CompletedProcess(["git"], 3)

    def test_curses_pauses_while_the_program_runs(self) -> None:
        status, run = self.run_program(self.program)
        self.assertEqual(status, 3)
        self.assertEqual(self.calls, [*self.PAUSED])
        run.assert_called_once_with(["git", "show", "abc"], env={"LESS": "R"}, check=False)

    def test_mouse_reporting_pauses_too(self) -> None:
        self.terminal._mouse = True
        self.run_program(self.program)
        disable, enable = f"write {XTERM_MOUSE_WITH_KEY_DISABLE!r}", f"write {XTERM_MOUSE_WITH_KEY_ENABLE!r}"
        self.assertEqual(self.calls, [disable, *self.PAUSED, enable])

    def test_ctrl_c_in_the_program_leaves_the_tool_running(self) -> None:
        handler = signal.getsignal(signal.SIGINT)

        def interrupted(*_args: object, **_kwargs: object) -> subprocess.CompletedProcess[bytes]:
            signal.raise_signal(signal.SIGINT)
            return self.program()

        status, _ = self.run_program(interrupted)
        self.assertEqual(status, 3)
        self.assertEqual(signal.getsignal(signal.SIGINT), handler)

    def test_program_that_does_not_exist_exits_with_127(self) -> None:
        status, _ = self.run_program(FileNotFoundError(2, "No such file or directory"))
        self.assertEqual(status, 127)
        self.assertEqual(self.calls, [name for name in self.PAUSED if name != "run"])

    def test_curses_returns_after_an_error(self) -> None:
        handler = signal.getsignal(signal.SIGINT)
        with self.assertRaises(RuntimeError):
            self.run_program(RuntimeError("the program failed"))
        self.assertEqual(self.calls, [name for name in self.PAUSED if name != "run"])
        self.assertEqual(signal.getsignal(signal.SIGINT), handler)


class UnexpectedSignalError(Exception):
    """A signal reached the handler from before curses mode."""


def guard(signum: int, _frame: FrameType | None) -> NoReturn:
    """Stands in for the handler from before curses mode, so that a signal can't end the tests."""
    raise UnexpectedSignalError(signum)


class ExitSignalTest(unittest.TestCase):
    # The calls that restore the terminal
    RESTORED = ("keypad False", "echo", "endwin")

    def setUp(self) -> None:
        self.calls: list[str] = []
        for name in ("raw", "noecho", "set_escdelay", "curs_set", "echo", "endwin"):
            self.enterContext(patch.object(curses, name, side_effect=partial(self.record, name)))
        self.enterContext(patch.object(curses, "initscr", return_value=RecordingScreen(self.calls)))
        self.enterContext(patch("volucra_rebase_tui.terminal.mouse_supported", return_value=False))
        for exit_signal in EXIT_SIGNALS:
            self.addCleanup(signal.signal, exit_signal, signal.signal(exit_signal, guard))

    def record(self, name: str, *_args: object) -> None:
        """Stands in for a curses function and adds name to calls."""
        self.calls.append(name)

    def assert_handlers_restored(self) -> None:
        """Assert that each of EXIT_SIGNALS has its handler from before curses mode again."""
        for exit_signal in EXIT_SIGNALS:
            self.assertIs(signal.getsignal(exit_signal), guard, exit_signal.name)

    def test_signal_restores_the_terminal_and_exits_with_the_shell_status(self) -> None:
        for exit_signal in EXIT_SIGNALS:
            with self.subTest(signal=exit_signal.name):
                self.calls.clear()
                with self.assertRaises(SystemExit) as raised, Terminal():
                    signal.raise_signal(exit_signal)
                self.assertEqual(raised.exception.code, 128 + exit_signal)
                self.assertEqual(self.calls[-3:], [*self.RESTORED])
                self.assert_handlers_restored()

    def test_second_signal_does_not_cut_the_restore_short(self) -> None:
        def hang_up() -> None:
            signal.raise_signal(signal.SIGHUP)
            self.calls.append("echo")

        with (
            patch.object(curses, "echo", side_effect=hang_up),
            self.assertRaises(SystemExit) as raised,
            Terminal(),
        ):
            signal.raise_signal(signal.SIGTERM)
        self.assertEqual(raised.exception.code, 128 + signal.SIGTERM)
        self.assertEqual(self.calls[-3:], [*self.RESTORED])
        self.assert_handlers_restored()

    def test_handlers_come_back_after_a_normal_exit(self) -> None:
        with Terminal():
            self.assertIsNot(signal.getsignal(signal.SIGTERM), guard)
        self.assertEqual(self.calls[-3:], [*self.RESTORED])
        self.assert_handlers_restored()

    def test_handlers_come_back_when_curses_mode_fails(self) -> None:
        with (
            patch.object(curses, "raw", side_effect=curses.error("raw() returned ERR")),
            self.assertRaises(curses.error),
        ):
            Terminal().__enter__()
        self.assertEqual(self.calls[-1], "endwin")
        self.assert_handlers_restored()


if __name__ == "__main__":
    unittest.main()
