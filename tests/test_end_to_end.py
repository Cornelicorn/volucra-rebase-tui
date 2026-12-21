import fcntl
import os
import pty
import select
import shlex
import signal
import struct
import subprocess
import sys
import tempfile
import termios
import unittest
from contextlib import suppress
from pathlib import Path
from time import monotonic

from volucra_rebase_tui.terminal import MouseKind, mouse_supported

# Oldest first. Each commit adds its own file, so any order rebases without conflicts.
SUBJECTS = ("First", "Second", "Third", "Fourth", "Fifth")
ROWS = 24
COLUMNS = 100
TERM = "xterm-256color"
# Long enough for a slow machine, short enough that a hanging tool fails the test soon
TIMEOUT = 10
# The status line comes last in the first drawing, and by then the tool reads keys
STATUS_HINT = b"? help"
# Through the interpreter of the tests, so the tool comes from the package the tests import
TOOL = shlex.join(
    [sys.executable, "-c", "import sys; from volucra_rebase_tui.cli import main; sys.exit(main())"]
)
# An editor that adds a command to the file it gets
EDITOR = shlex.join(
    [
        sys.executable,
        "-c",
        "import sys; from pathlib import Path; path = Path(sys.argv[1]); "
        "path.write_text(path.read_text() + 'touch exec-ran\\n')",
    ]
)
SGR_MOUSE = b"\x1b[<"
X10_MOUSE = b"\x1b[M"


def setUpModule() -> None:
    try:
        master, slave = os.openpty()
    except OSError as error:
        raise unittest.SkipTest(f"No pseudo-terminal: {error}") from error
    os.close(master)
    os.close(slave)


def environment() -> dict[str, str]:
    """The environment for git and the tool, without the user's git config and with a known terminal."""
    # A pre-commit hook passes variables like GIT_INDEX_FILE, which mustn't reach the test repository
    inherited = {
        name: value
        for name, value in os.environ.items()
        if not name.startswith("GIT_") and name not in ("LINES", "COLUMNS")
    }
    return {
        **inherited,
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_NAME": "Author",
        "GIT_AUTHOR_EMAIL": "author@example.com",
        "GIT_COMMITTER_NAME": "Committer",
        "GIT_COMMITTER_EMAIL": "committer@example.com",
        "GIT_SEQUENCE_EDITOR": TOOL,
        "GIT_EDITOR": EDITOR,
        "TERM": TERM,
    }


def git(repository: Path, *args: str) -> str:
    """The output of git with args in repository."""
    return subprocess.run(
        ["git", *args], cwd=repository, env=environment(), check=True, capture_output=True, text=True
    ).stdout


def mouse_prefix() -> bytes:
    """How mouse events start in the format that curses expects from TERM."""
    code = (
        f"import curses, sys; curses.setupterm({TERM!r}, 1); "
        "sys.stdout.buffer.write(curses.tigetstr('kmous') or b'')"
    )
    return subprocess.run([sys.executable, "-c", code], check=True, capture_output=True).stdout


def mouse(prefix: bytes, kind: MouseKind, row: int) -> bytes:
    """What a terminal sends for a left-button press, move with the button held or release at row."""
    column = 20
    if prefix == SGR_MOUSE:
        button, final = {MouseKind.PRESS: (0, "M"), MouseKind.MOVE: (32, "M"), MouseKind.RELEASE: (0, "m")}[
            kind
        ]
        return f"\x1b[<{button};{column + 1};{row + 1}{final}".encode()
    button = {MouseKind.PRESS: 0, MouseKind.MOVE: 32, MouseKind.RELEASE: 3}[kind]
    return X10_MOUSE + bytes([32 + button, 33 + column, 33 + row])


class Rebase:
    """git rebase --interactive in a pseudo-terminal, with the tool as its sequence editor."""

    def __init__(self, repository: Path) -> None:
        self.output = b""
        # Where the next wait_for starts looking
        self.position = 0
        self.status: int | None = None
        self.pid, self.fd = pty.fork()
        if self.pid == 0:
            # The child has the pseudo-terminal as its terminal, and must never return into the tests
            try:
                fcntl.ioctl(0, termios.TIOCSWINSZ, struct.pack("HHHH", ROWS, COLUMNS, 0, 0))
                os.chdir(repository)
                os.execvpe("git", ["git", "rebase", "--interactive", f"HEAD~{len(SUBJECTS)}"], environment())
            finally:
                os._exit(127)

    def read(self, timeout: float) -> bool:
        """Add what the terminal shows within timeout seconds to output, and whether it is still open."""
        ready, _, _ = select.select([self.fd], [], [], max(0, timeout))
        if not ready:
            return True
        try:
            chunk = os.read(self.fd, 4096)
        except OSError:
            # Linux reports a pseudo-terminal that nothing has open anymore as an I/O error
            return False
        self.output += chunk
        return bool(chunk)

    def wait_for(self, text: bytes) -> None:
        """Read until text shows up after what earlier calls waited for."""
        deadline = monotonic() + TIMEOUT
        while (found := self.output.find(text, self.position)) < 0:
            if monotonic() > deadline or not self.read(deadline - monotonic()):
                raise AssertionError(f"{text!r} didn't show up in {self.output[-2000:]!r}")
        self.position = found + len(text)

    def send(self, data: bytes) -> None:
        """Type data into the terminal."""
        os.write(self.fd, data)

    def finish(self) -> int:
        """Read until git exits, and return its exit status."""
        deadline = monotonic() + TIMEOUT
        while self.read(deadline - monotonic()):
            if monotonic() > deadline:
                raise AssertionError(f"git didn't exit: {self.output[-2000:]!r}")
        _, status = os.waitpid(self.pid, 0)
        self.status = os.waitstatus_to_exitcode(status)
        return self.status

    def close(self) -> None:
        """Stop git and the tool if they still run, and close the terminal."""
        if self.status is None:
            # git leads its own session, so this reaches the tool too
            with suppress(ProcessLookupError):
                os.killpg(self.pid, signal.SIGKILL)
            os.waitpid(self.pid, 0)
        os.close(self.fd)


class EndToEndTest(unittest.TestCase):
    def setUp(self) -> None:
        self.repository = Path(self.enterContext(tempfile.TemporaryDirectory()))
        git(self.repository, "init", "--quiet")
        for subject in ("Base", *SUBJECTS):
            (self.repository / f"{subject.lower()}.txt").write_text(f"{subject}\n")
            git(self.repository, "add", "--all")
            git(self.repository, "commit", "--quiet", "--message", subject)

    def rebase(self) -> Rebase:
        """Start the rebase and wait until the tool shows the list."""
        rebase = Rebase(self.repository)
        self.addCleanup(rebase.close)
        rebase.wait_for(STATUS_HINT)
        return rebase

    def subjects(self) -> list[str]:
        """The subjects of the history, newest first."""
        return git(self.repository, "log", "--format=%s").splitlines()

    def test_keys_reorder_and_drop(self) -> None:
        rebase = self.rebase()
        # Fifth one step down, then the highlight onto Third, which gets dropped
        rebase.send(b"]jdq")
        self.assertEqual(rebase.finish(), 0, rebase.output[-2000:])
        self.assertEqual(self.subjects(), ["Fourth", "Fifth", "Second", "First", "Base"])
        self.assertFalse((self.repository / "third.txt").exists())

    def test_abort_leaves_the_history_alone(self) -> None:
        rebase = self.rebase()
        rebase.send(b"ay")
        self.assertNotEqual(rebase.finish(), 0)
        self.assertEqual(self.subjects(), ["Fifth", "Fourth", "Third", "Second", "First", "Base"])
        self.assertFalse((self.repository / ".git" / "rebase-merge").exists())

    def test_exec_line_from_the_editor_runs_in_the_rebase(self) -> None:
        rebase = self.rebase()
        rebase.send(b"x")
        # Back from the editor, the list shows the new line
        rebase.wait_for(b"touch exec-ran")
        rebase.send(b"q")
        self.assertEqual(rebase.finish(), 0, rebase.output[-2000:])
        self.assertTrue((self.repository / "exec-ran").exists())

    @unittest.skipUnless(mouse_supported(), "curses lacks the mouse support the tool needs")
    def test_drag_moves_a_line(self) -> None:
        prefix = mouse_prefix()
        if prefix not in (SGR_MOUSE, X10_MOUSE):
            self.skipTest(f"Unknown mouse format {prefix!r} for {TERM}")
        rebase = self.rebase()
        # curses gathers mouse events that arrive together into one gesture and reports only the last one.
        # So the press comes on its own, as from a hand on a real mouse, and the highlight moving onto
        # Fourth shows that the tool has read it.
        rebase.send(mouse(prefix, MouseKind.PRESS, 1))
        rebase.wait_for(b"Fourth")
        # A move or a release ends such a gesture, so the rest can come at once: Fourth one row down
        rebase.send(mouse(prefix, MouseKind.MOVE, 2) + mouse(prefix, MouseKind.RELEASE, 2) + b"q")
        self.assertEqual(rebase.finish(), 0, rebase.output[-2000:])
        self.assertEqual(self.subjects(), ["Fifth", "Third", "Fourth", "Second", "First", "Base"])


if __name__ == "__main__":
    unittest.main()
