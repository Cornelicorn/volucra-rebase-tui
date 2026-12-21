import curses
import os
import signal
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass
from enum import StrEnum
from types import FrameType, TracebackType
from typing import NoReturn, Self

# How long curses waits after Esc for the rest of an escape sequence, in milliseconds
ESCAPE_DELAY = 25
# Escape sequence to allow mouse tracking when a key is held down
XTERM_MOUSE_WITH_KEY_ENABLE = "\033[?1002h"
XTERM_MOUSE_WITH_KEY_DISABLE = "\033[?1002l"
# Signals that end the tool once it has restored the terminal. Without a handler, they end it at once.
EXIT_SIGNALS = (signal.SIGTERM, signal.SIGHUP)

# What signal.signal takes and returns
type SignalHandler = Callable[[int, FrameType | None], object] | int | signal.Handlers | None

# bitmasks for mouse events in curses
PRESS_BIT = curses.BUTTON1_PRESSED
RELEASE_BIT = curses.BUTTON1_RELEASED
# The middle and right buttons, so that their drags don't look like moves without a press
MIDDLE_PRESS_BIT = curses.BUTTON2_PRESSED
MIDDLE_RELEASE_BIT = curses.BUTTON2_RELEASED
RIGHT_PRESS_BIT = curses.BUTTON3_PRESSED
RIGHT_RELEASE_BIT = curses.BUTTON3_RELEASED
MOVE_BIT = curses.REPORT_MOUSE_POSITION
WHEEL_UP_BIT = curses.BUTTON4_PRESSED
# old curses (e.g. on Mac) has no wheel-down bit, go for 0 which matches nothing
WHEEL_DOWN_BIT: int = getattr(curses, "BUTTON5_PRESSED", 0)
MOUSE_MASK = (
    PRESS_BIT
    | RELEASE_BIT
    | MIDDLE_PRESS_BIT
    | MIDDLE_RELEASE_BIT
    | RIGHT_PRESS_BIT
    | RIGHT_RELEASE_BIT
    | MOVE_BIT
    | WHEEL_UP_BIT
    | WHEEL_DOWN_BIT
)


@dataclass(frozen=True)
class Key:
    """A key press, named like "up", "shift+up", "ctrl+z", "esc" or the typed character"""

    name: str


class MouseKind(StrEnum):
    """What the mouse did"""

    PRESS = "press"
    RELEASE = "release"
    MIDDLE_PRESS = "middle press"
    MIDDLE_RELEASE = "middle release"
    RIGHT_PRESS = "right press"
    RIGHT_RELEASE = "right release"
    MOVE = "move"  # Moved while a button is held
    WHEEL_UP = "wheel up"
    WHEEL_DOWN = "wheel down"


@dataclass(frozen=True)
class Mouse:
    """A mouse event at row and column, counted from 0 in the upper left corner"""

    kind: MouseKind
    row: int
    column: int


@dataclass(frozen=True)
class Resize:
    """The terminal changed its size"""


@dataclass(frozen=True)
class Unknown:
    """Input that maps to no event, kept for the debug output"""

    text: str


@dataclass(frozen=True)
class Tick:
    """No input arrived within the timeout"""


type Event = Key | Mouse | Resize | Unknown | Tick

# Key names for the characters that aren't printable but have a binding
_CHAR_KEYS: dict[str, str] = {
    "\x1b": "esc",
    "\n": "enter",
    "\r": "enter",
    "\x03": "ctrl+c",
    "\x19": "ctrl+y",
    "\x1a": "ctrl+z",
}

# Key names for the key codes curses decodes, by the names keyname() gives them
_NAME_KEYS: dict[str, str] = {
    "KEY_UP": "up",
    "KEY_DOWN": "down",
    "KEY_LEFT": "left",
    "KEY_RIGHT": "right",
    "KEY_HOME": "home",
    "KEY_END": "end",
    "KEY_PPAGE": "pageup",
    "KEY_NPAGE": "pagedown",
    "KEY_ENTER": "enter",
    # Depending on the terminfo entry, curses names Shift+up/down either way.
    "KEY_SR": "shift+up",
    "kUP": "shift+up",
    "KEY_SF": "shift+down",
    "kDN": "shift+down",
    # The 3 stands for Alt.
    "kUP3": "alt+up",
    "kDN3": "alt+down",
    "kHOM3": "alt+home",
    "kEND3": "alt+end",
}

# If tmux is in screen-256color mode, the following escape sequences may be encountered
_SEQUENCE_KEYS: dict[str, str] = {
    "\x1b[1;2A": "shift+up",
    "\x1b[1;2B": "shift+down",
    "\x1b[1;3A": "alt+up",
    "\x1b[1;3B": "alt+down",
    "\x1b[1;3H": "alt+home",
    "\x1b[1;3F": "alt+end",
}


def key_from_char(char: str) -> Key | None:
    """The key for char, a character as get_wch() returns it"""
    if (key := _CHAR_KEYS.get(char)) is not None:
        return Key(key)
    return Key(char) if char.isprintable() else None


def key_from_name(name: str) -> Key | None:
    """The key for name, a key code's name as keyname() gives it, such as 'KEY_UP' or 'kUP3'"""
    if (key := _NAME_KEYS.get(name)) is not None:
        return Key(key)
    return None


def mouse_supported() -> bool:
    """Whether this curses reports every mouse event the tool uses"""
    return hasattr(curses, "BUTTON5_PRESSED")


def mouse_from_state(button_state: int, row: int, column: int) -> Mouse | None:
    """The mouse event for button_state at row and column, as getmouse() reports them"""
    if button_state & MOVE_BIT:
        return Mouse(MouseKind.MOVE, row, column)
    if button_state & PRESS_BIT:
        return Mouse(MouseKind.PRESS, row, column)
    if button_state & RELEASE_BIT:
        return Mouse(MouseKind.RELEASE, row, column)
    if button_state & MIDDLE_PRESS_BIT:
        return Mouse(MouseKind.MIDDLE_PRESS, row, column)
    if button_state & MIDDLE_RELEASE_BIT:
        return Mouse(MouseKind.MIDDLE_RELEASE, row, column)
    if button_state & RIGHT_PRESS_BIT:
        return Mouse(MouseKind.RIGHT_PRESS, row, column)
    if button_state & RIGHT_RELEASE_BIT:
        return Mouse(MouseKind.RIGHT_RELEASE, row, column)
    if button_state & WHEEL_UP_BIT:
        return Mouse(MouseKind.WHEEL_UP, row, column)
    if button_state & WHEEL_DOWN_BIT:
        return Mouse(MouseKind.WHEEL_DOWN, row, column)
    return None


def attach_tty() -> None:
    """Connect stdin and stdout to the terminal if they aren't connected to one"""
    if os.isatty(0) and os.isatty(1):
        return
    tty = os.open("/dev/tty", os.O_RDWR)
    os.dup2(tty, 0)
    os.dup2(tty, 1)
    os.close(tty)


def _ignore_signal(_signal: int, _frame: FrameType | None) -> None:
    """Handle a signal by doing nothing"""


def _exit_on_signal(signum: int, _frame: FrameType | None) -> NoReturn:
    """Exit with status 128 + signum, as shells report a process that signum ended"""
    # A second signal, like SIGHUP from both the kernel and the shell, mustn't cut the restore short
    for exit_signal in EXIT_SIGNALS:
        signal.signal(exit_signal, signal.SIG_IGN)
    sys.exit(128 + signum)


class Terminal:
    """The terminal in curses mode, for use in a with statement"""

    def __init__(self) -> None:
        """Prepare a terminal that isn't in curses mode yet"""
        self._screen: curses.window | None = None
        self._mouse = False
        self._signal_handlers: dict[signal.Signals, SignalHandler] = {}

    def __enter__(self) -> Self:
        """Switch the terminal to curses mode, with the mouse where curses supports it"""
        self._screen = curses.initscr()
        try:
            # These signals would otherwise end the tool without restoring the terminal
            for exit_signal in EXIT_SIGNALS:
                self._signal_handlers[exit_signal] = signal.signal(exit_signal, _exit_on_signal)
            curses.raw()
            curses.noecho()
            self._screen.keypad(True)
            curses.set_escdelay(ESCAPE_DELAY)
            # Some terminals can't hide the cursor, so ignore errors here
            with suppress(curses.error):
                curses.curs_set(0)
            if mouse_supported():
                curses.mousemask(MOUSE_MASK)
                curses.mouseinterval(0)
                self._screen.refresh()
                print(XTERM_MOUSE_WITH_KEY_ENABLE, end="", flush=True)
                self._mouse = True
        except:
            curses.endwin()
            self._restore_signal_handlers()
            raise
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        """Restore the terminal, also after an exception or one of EXIT_SIGNALS"""
        if self._mouse:
            print(XTERM_MOUSE_WITH_KEY_DISABLE, end="", flush=True)
            curses.mousemask(0)
        self.screen.keypad(False)
        curses.echo()
        curses.endwin()
        self._restore_signal_handlers()

    def _restore_signal_handlers(self) -> None:
        """Give EXIT_SIGNALS back the handlers they had before the terminal switched to curses mode"""
        for exit_signal, handler in self._signal_handlers.items():
            signal.signal(exit_signal, handler)

    @property
    def screen(self) -> curses.window:
        """The curses window that covers the terminal"""
        if self._screen is None:
            raise RuntimeError("No screen initialized")
        return self._screen

    def run_program(self, args: Sequence[str], env: Mapping[str, str] | None = None) -> int:
        """Run a program that uses the terminal while curses is paused, and return its exit status"""
        if self._mouse:
            print(XTERM_MOUSE_WITH_KEY_DISABLE, end="", flush=True)
        curses.def_prog_mode()
        curses.endwin()
        # Ctrl+C in the program reaches the tool too, which should keep running. Unlike SIG_IGN,
        # a handler isn't passed on to the program.
        handler = signal.signal(signal.SIGINT, _ignore_signal)
        try:
            return subprocess.run(args, env=env, check=False).returncode
        except OSError:
            # Like a shell when it can't find the command
            return 127
        finally:
            signal.signal(signal.SIGINT, handler)
            curses.reset_prog_mode()
            # The program may have drawn over the screen
            self.screen.clearok(True)
            self.screen.refresh()
            if self._mouse:
                print(XTERM_MOUSE_WITH_KEY_ENABLE, end="", flush=True)

    def read_event(self, timeout: int | None = None) -> Event:
        """Wait for the next event, or for timeout milliseconds if given"""
        if timeout is not None:
            self.screen.timeout(timeout)
        try:
            value = self.screen.get_wch()
        except curses.error:
            if timeout is None:
                raise
            return Tick()
        finally:
            self.screen.timeout(-1)
        if value == "\x1b":
            return self._read_after_escape()

        if isinstance(value, str):
            return key_from_char(value) or Unknown(repr(value))
        if value == curses.KEY_RESIZE:
            return Resize()
        if value == curses.KEY_MOUSE:
            return self._read_mouse()
        name = curses.keyname(value).decode()
        return key_from_name(name) or Unknown(name)

    def _read_after_escape(self) -> Event:
        """The event for input that starts with an Esc that curses returned on its own"""
        chars: list[str] = []
        self.screen.nodelay(True)
        try:
            while True:
                value = self.screen.get_wch()
                chars.append(str(value))
                if len(chars) > 1 and isinstance(value, str) and "@" <= value <= "~":
                    break
        except curses.error:
            # Nothing is waiting
            if not chars:
                return Key("esc")
        finally:
            self.screen.nodelay(False)

        sequence = "\x1b" + "".join(chars)
        if (name := _SEQUENCE_KEYS.get(sequence)) is not None:
            return Key(name)
        return Unknown(sequence)

    def _read_mouse(self) -> Event:
        """The event for the mouse input that curses has waiting"""
        try:
            _id, x, y, _z, bstate = curses.getmouse()
        except curses.error:
            return Unknown("Unknown mouse event")
        if (mouse_event := mouse_from_state(button_state=bstate, row=y, column=x)) is not None:
            return mouse_event
        return Unknown(hex(bstate))


def show_events(terminal: Terminal) -> None:
    """Show every event read from terminal until Ctrl+C"""
    terminal.screen.scrollok(True)
    terminal.screen.addstr("Showing events, to cancel press Ctrl+C\n")
    while True:
        event = terminal.read_event()
        terminal.screen.addstr(f"{event!r}\n")
        terminal.screen.refresh()
        if event == Key("ctrl+c"):
            break
