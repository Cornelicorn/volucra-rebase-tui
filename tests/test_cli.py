import contextlib
import io
import tempfile
import unittest
from collections.abc import Callable
from pathlib import Path
from typing import Self
from unittest.mock import patch

from volucra_rebase_tui import model
from volucra_rebase_tui.cli import get_abbreviation, get_base, get_comment_string, get_editor, git_log, main
from volucra_rebase_tui.model import State
from volucra_rebase_tui.rebase_todo import Action
from volucra_rebase_tui.terminal import Terminal
from volucra_rebase_tui.ui import Base, Settings

FULL_HASH = "0123456789abcdef0123456789abcdef01234567"


class FakeGit:
    """Stands in for call_git: answers git config from config, git log from commits and git var from
    variables."""

    def __init__(
        self,
        config: dict[str, str] | None = None,
        commits: dict[str, str] | None = None,
        variables: dict[str, str] | None = None,
    ) -> None:
        self.config = config or {}
        self.commits = commits or {}
        self.variables = variables or {}
        self.calls: list[tuple[str, ...]] = []

    def __call__(self, *args: str) -> str | None:
        self.calls.append(args)
        if args[0] == "config":
            return self.config.get(args[-1])
        if args[0] == "log":
            return self.commits.get(args[-1])
        if args[0] == "var":
            return self.variables.get(args[-1])
        raise AssertionError(f"Unexpected git call: {args}")


class FakeTerminal:
    """Stands in for Terminal in a with statement, without starting curses."""

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc_info: object) -> None:
        pass


class CliTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.todo_file = self.directory / "git-rebase-todo"

    def use_git(self, git: FakeGit) -> FakeGit:
        """Let git answer every git call."""
        self.enterContext(patch("volucra_rebase_tui.cli.call_git", git))
        return git

    def touch(self, name: str, content: str = "") -> None:
        """Create the file name next to the todo file."""
        (self.directory / name).write_text(content)


class GetBaseTest(CliTestCase):
    def test_onto_file_gives_the_base(self) -> None:
        self.touch("onto", "0123456\n")
        self.use_git(FakeGit(commits={"0123456": f"{FULL_HASH} Base subject"}))
        self.assertEqual(get_base(self.todo_file), Base("onto", FULL_HASH, "Base subject"))

    def test_edit_todo_shows_head(self) -> None:
        self.touch("onto", "0123456\n")
        self.touch("done")
        self.use_git(FakeGit(commits={"HEAD": f"{FULL_HASH} Stopped here"}))
        self.assertEqual(get_base(self.todo_file), Base("HEAD", FULL_HASH, "Stopped here"))

    def test_edit_todo_of_a_root_rebase_shows_head(self) -> None:
        self.touch("onto", "0123456\n")
        self.touch("squash-onto", "0123456\n")
        self.touch("done")
        self.use_git(FakeGit(commits={"HEAD": f"{FULL_HASH} Stopped here"}))
        self.assertEqual(get_base(self.todo_file), Base("HEAD", FULL_HASH, "Stopped here"))

    def test_root_rebase_has_no_base(self) -> None:
        self.touch("onto", "0123456\n")
        self.touch("squash-onto", "0123456\n")
        self.use_git(FakeGit(commits={"0123456": f"{FULL_HASH} Helper commit"}))
        self.assertIsNone(get_base(self.todo_file))

    def test_todo_file_outside_a_rebase_has_no_base(self) -> None:
        git = self.use_git(FakeGit())
        self.assertIsNone(get_base(self.todo_file))
        self.assertEqual(git.calls, [])

    def test_unknown_commit_gives_no_base(self) -> None:
        self.touch("onto", "0123456\n")
        self.use_git(FakeGit())
        self.assertIsNone(get_base(self.todo_file))


class GitLogTest(CliTestCase):
    def test_subject_keeps_its_spaces(self) -> None:
        self.use_git(FakeGit(commits={"HEAD": f"{FULL_HASH} Fix the parser, again"}))
        self.assertEqual(git_log("HEAD"), (FULL_HASH, "Fix the parser, again"))

    def test_empty_subject(self) -> None:
        self.use_git(FakeGit(commits={"HEAD": f"{FULL_HASH} "}))
        self.assertEqual(git_log("HEAD"), (FULL_HASH, ""))

    def test_unknown_commit(self) -> None:
        self.use_git(FakeGit())
        self.assertIsNone(git_log("HEAD"))


class GitConfigTest(CliTestCase):
    def test_comment_string(self) -> None:
        cases = [
            ({}, "#"),
            ({"core.commentChar": ";"}, ";"),
            ({"core.commentString": "//", "core.commentChar": ";"}, "//"),
            ({"core.commentChar": "auto"}, "#"),
        ]
        for config, expected in cases:
            with self.subTest(config=config), patch("volucra_rebase_tui.cli.call_git", FakeGit(config)):
                self.assertEqual(get_comment_string(), expected)

    def test_abbreviation(self) -> None:
        cases = [
            ({}, False),
            ({"rebase.abbreviateCommands": "false"}, False),
            ({"rebase.abbreviateCommands": "true"}, True),
        ]
        for config, expected in cases:
            with self.subTest(config=config), patch("volucra_rebase_tui.cli.call_git", FakeGit(config)):
                self.assertEqual(get_abbreviation(), expected)

    def test_editor_comes_from_git_var(self) -> None:
        self.use_git(FakeGit(variables={"GIT_EDITOR": "code --wait"}))
        self.assertEqual(get_editor(), "code --wait")

    def test_editor_falls_back_to_vi_where_git_has_none(self) -> None:
        self.use_git(FakeGit())
        self.assertEqual(get_editor(), "vi")


class MainTest(CliTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.todo_file.write_text("pick 1111111 older\npick 2222222 newer\n")
        self.enterContext(patch("sys.argv", ["volucra-rebase-tui", str(self.todo_file)]))
        self.attach_tty = self.enterContext(patch("volucra_rebase_tui.cli.attach_tty"))
        self.enterContext(patch("volucra_rebase_tui.cli.Terminal", FakeTerminal))
        self.received: list[tuple[State, Base | None, Settings]] = []

    def run_returning(self, edit: Callable[[State], State | None]) -> None:
        """Let the UI answer with edit applied to the state it gets."""

        def fake_run(
            terminal: Terminal, state: State, base: Base | None, settings: Settings
        ) -> State | None:
            self.assertIsInstance(terminal, FakeTerminal)
            self.received.append((state, base, settings))
            return edit(state)

        self.enterContext(patch("volucra_rebase_tui.cli.run", fake_run))

    def test_writes_the_edited_list_in_file_order(self) -> None:
        self.use_git(FakeGit())
        self.run_returning(lambda state: model.set_action(state, Action.DROP))
        self.assertEqual(main(), 0)
        self.assertEqual(self.todo_file.read_text(), "pick 1111111 older\ndrop 2222222 newer\n")

    def test_writes_short_commands_when_git_asks_for_them(self) -> None:
        self.use_git(FakeGit({"rebase.abbreviateCommands": "true"}))
        self.run_returning(lambda state: model.set_action(state, Action.DROP))
        self.assertEqual(main(), 0)
        self.assertEqual(self.todo_file.read_text(), "p 1111111 older\nd 2222222 newer\n")

    def test_abort_leaves_the_file_alone_and_fails(self) -> None:
        self.use_git(FakeGit())
        self.run_returning(lambda _: None)
        self.assertEqual(main(), 1)
        self.assertEqual(self.todo_file.read_text(), "pick 1111111 older\npick 2222222 newer\n")

    def test_passes_the_base_to_the_ui(self) -> None:
        self.touch("onto", "0000000\n")
        self.use_git(FakeGit(commits={"0000000": f"{FULL_HASH} Base subject"}))
        self.run_returning(lambda state: state)
        main()
        self.assertEqual(self.received[0][1], Base("onto", FULL_HASH, "Base subject"))

    def test_passes_the_comment_string_the_abbreviation_and_the_editor_to_the_ui(self) -> None:
        self.todo_file.write_text("; a comment\npick 1111111 older\n")
        self.run_returning(lambda state: state)
        for abbreviate in (False, True):
            with self.subTest(abbreviate=abbreviate):
                config = {"core.commentChar": ";", "rebase.abbreviateCommands": str(abbreviate).lower()}
                self.use_git(FakeGit(config, variables={"GIT_EDITOR": "nano"}))
                self.received.clear()
                main()
                state, _, settings = self.received[0]
                self.assertEqual(len(state.lines), 1)
                self.assertEqual(settings, Settings(";", abbreviate, "nano", todo_help=""))

    def test_passes_the_help_from_the_todo_file_to_the_ui(self) -> None:
        todo_help = "; Rebase 1111111 onto 0000000 (1 command)\n;\n; Commands:\n"
        self.todo_file.write_text(f"pick 1111111 older\n\n{todo_help}")
        self.use_git(FakeGit({"core.commentChar": ";"}))
        self.run_returning(lambda state: state)
        main()
        self.assertEqual(self.received[0][2].todo_help, todo_help)

    def test_connects_the_terminal_before_starting_the_ui(self) -> None:
        self.use_git(FakeGit())
        self.run_returning(lambda state: state)
        main()
        self.attach_tty.assert_called_once_with()

    def test_without_a_terminal_fails_with_a_message(self) -> None:
        self.use_git(FakeGit())
        self.run_returning(lambda state: state)
        self.attach_tty.side_effect = OSError(6, "Device not configured")
        errors = io.StringIO()
        with contextlib.redirect_stderr(errors), self.assertRaises(SystemExit) as raised:
            main()
        self.assertEqual(raised.exception.code, 1)
        self.assertIn("terminal", errors.getvalue())
        self.assertEqual(self.received, [])
        self.assertEqual(self.todo_file.read_text(), "pick 1111111 older\npick 2222222 newer\n")


if __name__ == "__main__":
    unittest.main()
