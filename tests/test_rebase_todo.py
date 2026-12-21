import unittest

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
    parse_help,
    parse_line,
    parse_todo,
)

# Sample rebase todo file
GIT_TODO = """\
pick b7a3f37 # Commit 1
pick d831ae3 # Commit 2
pick c47bf4f # Commit 3
pick 46cef12 # Empty one # empty

# Rebase 46cef12 onto f212809 (4 commands)
#
# Commands:
# p, pick <commit> = use commit
# r, reword <commit> = use commit, but edit the commit message
# e, edit <commit> = use commit, but stop for amending
# s, squash <commit> = use commit, but meld into previous commit
# f, fixup [-C | -c] <commit> = like "squash" but keep only the previous
#                    commit's log message, unless -C is used, in which case
#                    keep only this commit's message; -c is same as -C but
#                    opens the editor
# x, exec <command> = run command (the rest of the line) using shell
# b, break = stop here (continue rebase later with 'git rebase --continue')
# d, drop <commit> = remove commit
# l, label <label> = label current HEAD with a name
# t, reset <label> = reset HEAD to a label
# m, merge [-C <commit> | -c <commit>] <label> [# <oneline>]
#         create a merge commit using the original merge commit's
#         message (or the oneline, if no original merge commit was
#         specified); use -c <commit> to reword the commit message
# u, update-ref <ref> = track a placeholder for the <ref> to be updated
#                       to this position in the new commits. The <ref> is
#                       updated at the end of the rebase
#
# These lines can be re-ordered; they are executed from top to bottom.
#
# If you remove a line here THAT COMMIT WILL BE LOST.
#
# However, if you remove everything, the rebase will be aborted.
#
"""

# Sample rebase file with --rebase-merges --update-refs
GIT_TODO_REBASE_MERGES = """\
label onto

reset onto
pick c47bf4f # Commit 3
label branch-point
pick 66e715f # Feature work
update-ref refs/heads/topic

update-ref refs/heads/feature

label topic

reset branch-point # Commit 3
pick 46cef12 # Empty one # empty
merge -C c368f35 topic # Merge branch 'feature'
"""


def _round_trip(line: str, abbreviate: bool) -> str:
    parsed = parse_line(line, "#")
    assert parsed is not None
    return format_todo([parsed], abbreviate=abbreviate)


class ParseLineTest(unittest.TestCase):
    def test_pick(self) -> None:
        self.assertEqual(
            parse_line("pick abc123 Add parser", "#"),
            CommitLine(Action.PICK, CommitHash("abc123"), "Add parser"),
        )

    def test_pick_short(self) -> None:
        self.assertEqual(
            parse_line("p abc123 Add parser", "#"),
            CommitLine(Action.PICK, CommitHash("abc123"), "Add parser"),
        )

    def test_pick_git_format_keeps_hash_sign(self) -> None:
        self.assertEqual(
            parse_line("pick b7a3f37 # Commit 1", "#"),
            CommitLine(Action.PICK, CommitHash("b7a3f37"), "# Commit 1"),
        )

    def test_empty_marker_stays_in_text(self) -> None:
        self.assertEqual(
            parse_line("pick 46cef12 # Empty one # empty", "#"),
            CommitLine(Action.PICK, CommitHash("46cef12"), "# Empty one # empty"),
        )

    def test_all_actions(self) -> None:
        cases = [
            ("pick", Action.PICK),
            ("p", Action.PICK),
            ("reword", Action.REWORD),
            ("r", Action.REWORD),
            ("edit", Action.EDIT),
            ("e", Action.EDIT),
            ("squash", Action.SQUASH),
            ("s", Action.SQUASH),
            ("fixup", Action.FIXUP),
            ("f", Action.FIXUP),
            ("drop", Action.DROP),
            ("d", Action.DROP),
        ]
        for word, action in cases:
            with self.subTest(word=word):
                self.assertEqual(
                    parse_line(f"{word} abc123 # Subject", "#"),
                    CommitLine(action, CommitHash("abc123"), "# Subject"),
                )

    def test_plain_fixup(self) -> None:
        self.assertEqual(
            parse_line("fixup abc123 Fix typo", "#"),
            CommitLine(Action.FIXUP, CommitHash("abc123"), "Fix typo"),
        )

    def test_plain_fixup_short(self) -> None:
        self.assertEqual(
            parse_line("f abc123 Fix typo", "#"),
            CommitLine(Action.FIXUP, CommitHash("abc123"), "Fix typo"),
        )

    def test_editmessage_fixup(self) -> None:
        self.assertEqual(
            parse_line("fixup -c abc123 fixup! Add parser", "#"),
            CommitLine(Action.FIXUP_EDIT_MESSAGE, CommitHash("abc123"), "fixup! Add parser"),
        )

    def test_editmessage_fixup_short(self) -> None:
        self.assertEqual(
            parse_line("f -c abc123 fixup! Add parser", "#"),
            CommitLine(Action.FIXUP_EDIT_MESSAGE, CommitHash("abc123"), "fixup! Add parser"),
        )

    def test_keepmessage_fixup(self) -> None:
        self.assertEqual(
            parse_line("fixup -C abc123 Rewrite parser", "#"),
            CommitLine(Action.FIXUP_KEEP_MESSAGE, CommitHash("abc123"), "Rewrite parser"),
        )

    def test_keepmessage_fixup_short(self) -> None:
        self.assertEqual(
            parse_line("f -C abc123 Rewrite parser", "#"),
            CommitLine(Action.FIXUP_KEEP_MESSAGE, CommitHash("abc123"), "Rewrite parser"),
        )

    def test_fixup_flag_only_on_fixup(self) -> None:
        self.assertEqual(
            parse_line("pick -C abc123", "#"),
            CommitLine(Action.PICK, CommitHash("-C"), "abc123"),
        )

    def test_pick_no_subject(self) -> None:
        self.assertEqual(parse_line("pick abc123", "#"), CommitLine(Action.PICK, CommitHash("abc123"), ""))

    def test_commit_line_without_hash_is_unknown(self) -> None:
        for line in ["pick", "  p  ", "fixup -C", "f -c"]:
            with self.subTest(line=line):
                self.assertEqual(parse_line(line, "#"), UnknownLine(line))

    def test_whitespace_around_words(self) -> None:
        self.assertEqual(
            parse_line("  pick\tabc123   # Subject", "#"),
            CommitLine(Action.PICK, CommitHash("abc123"), "# Subject"),
        )

    def test_revision_name_instead_of_hash(self) -> None:
        self.assertEqual(
            parse_line("pick main~2", "#"),
            CommitLine(Action.PICK, CommitHash("main~2"), ""),
        )

    def test_exec_keeps_hash_sign(self) -> None:
        self.assertEqual(
            parse_line("exec make test # slow", "#"),
            CommandLine(Command.EXEC, "make test # slow"),
        )

    def test_all_commands(self) -> None:
        cases = [
            ("exec make test", CommandLine(Command.EXEC, "make test")),
            ("x make test", CommandLine(Command.EXEC, "make test")),
            ("label onto", CommandLine(Command.LABEL, "onto")),
            ("l onto", CommandLine(Command.LABEL, "onto")),
            ("reset onto", CommandLine(Command.RESET, "onto")),
            ("t onto", CommandLine(Command.RESET, "onto")),
            ("reset branch-point # Commit 3", CommandLine(Command.RESET, "branch-point # Commit 3")),
            (
                "merge -C c368f35 topic # Merge branch 'feature'",
                CommandLine(Command.MERGE, "-C c368f35 topic # Merge branch 'feature'"),
            ),
            ("m -c c368f35 topic", CommandLine(Command.MERGE, "-c c368f35 topic")),
            ("update-ref refs/heads/topic", CommandLine(Command.UPDATE_REF, "refs/heads/topic")),
            ("u refs/heads/topic", CommandLine(Command.UPDATE_REF, "refs/heads/topic")),
        ]
        for line, expected in cases:
            with self.subTest(line=line):
                self.assertEqual(parse_line(line, "#"), expected)

    def test_break(self) -> None:
        for line in ["break", "b", "  break  "]:
            with self.subTest(line=line):
                self.assertEqual(parse_line(line, "#"), BreakLine())

    def test_unknown_command_kept_verbatim(self) -> None:
        self.assertEqual(parse_line("  frobnicate x", "#"), UnknownLine("  frobnicate x"))

    def test_noop_is_unknown(self) -> None:
        self.assertEqual(parse_line("noop", "#"), UnknownLine("noop"))

    def test_commands_are_case_sensitive(self) -> None:
        # git only knows the lower-case spellings.
        self.assertEqual(parse_line("Pick abc123", "#"), UnknownLine("Pick abc123"))

    def test_comments_and_blank_lines(self) -> None:
        for line in ["", "   ", "# comment", "  # indented comment", "#"]:
            with self.subTest(line=line):
                self.assertIsNone(parse_line(line, "#"))

    def test_other_comment_char(self) -> None:
        self.assertIsNone(parse_line("; comment", ";"))
        self.assertEqual(parse_line("# not a comment", ";"), UnknownLine("# not a comment"))
        self.assertEqual(
            parse_line("pick abc123 # Subject", ";"),
            CommitLine(Action.PICK, CommitHash("abc123"), "# Subject"),
        )

    def test_comment_string_of_several_characters(self) -> None:
        self.assertIsNone(parse_line("// comment", "//"))
        self.assertEqual(parse_line("/ not a comment", "//"), UnknownLine("/ not a comment"))


class RoundTripTest(unittest.TestCase):
    """Parsing and formatting a line gives the same text back."""

    def test_long_forms(self) -> None:
        lines = [
            "pick abc123 # Add parser",
            "reword abc123 # Add parser",
            "edit abc123 # Add parser",
            "squash abc123 # Add parser",
            "fixup abc123 # Add parser",
            "fixup -C abc123 # Better message",
            "fixup -c abc123 # Better message",
            "drop abc123 # Add parser",
            "pick 46cef12 # Empty one # empty",
            "exec make test # slow",
            "break",
            "label onto",
            "reset branch-point # Commit 3",
            "merge -C c368f35 topic # Merge branch 'feature'",
            "update-ref refs/heads/topic",
            "frobnicate x",
            "noop",
        ]
        for line in lines:
            with self.subTest(line=line):
                self.assertEqual(_round_trip(line, abbreviate=False), line + "\n")

    def test_short_forms(self) -> None:
        lines = [
            "p abc123 # Add parser",
            "r abc123 # Add parser",
            "e abc123 # Add parser",
            "s abc123 # Add parser",
            "f abc123 # Add parser",
            "f -C abc123 # Better message",
            "f -c abc123 # Better message",
            "d abc123 # Add parser",
            "x make test",
            "b",
            "l onto",
            "t onto",
            "m -C c368f35 topic # Merge branch 'feature'",
            "u refs/heads/topic",
        ]
        for line in lines:
            with self.subTest(line=line):
                self.assertEqual(_round_trip(line, abbreviate=True), line + "\n")

    def test_long_to_short(self) -> None:
        cases = [
            ("pick abc123 # Subject", "p abc123 # Subject"),
            ("fixup -C abc123 # Subject", "f -C abc123 # Subject"),
            ("exec make", "x make"),
            ("break", "b"),
            ("update-ref refs/heads/topic", "u refs/heads/topic"),
        ]
        for line, expected in cases:
            with self.subTest(line=line):
                self.assertEqual(_round_trip(line, abbreviate=True), expected + "\n")

    def test_short_to_long(self) -> None:
        cases = [
            ("p abc123 # Subject", "pick abc123 # Subject"),
            ("f -c abc123 # Subject", "fixup -c abc123 # Subject"),
            ("x make", "exec make"),
            ("b", "break"),
            ("u refs/heads/topic", "update-ref refs/heads/topic"),
        ]
        for line, expected in cases:
            with self.subTest(line=line):
                self.assertEqual(_round_trip(line, abbreviate=False), expected + "\n")

    def test_unknown_line_keeps_indentation(self) -> None:
        self.assertEqual(_round_trip("  frobnicate x", abbreviate=False), "  frobnicate x\n")


class TodoFileTest(unittest.TestCase):
    """Whole files: order, comments and the trailing newline."""

    def test_git_todo(self) -> None:
        text = (
            "pick abc123 First\n"
            "fixup def456 Second\n"
            "\n"
            "# Rebase 1111111..def456 onto 1111111 (2 commands)\n"
            "#\n"
            "# Commands:\n"
        )
        expected = "pick abc123 First\nfixup def456 Second\n"
        self.assertEqual(format_todo(parse_todo(text, "#"), abbreviate=False), expected)

    def test_real_git_todo(self) -> None:
        expected = (
            "pick b7a3f37 # Commit 1\n"
            "pick d831ae3 # Commit 2\n"
            "pick c47bf4f # Commit 3\n"
            "pick 46cef12 # Empty one # empty\n"
        )
        self.assertEqual(format_todo(parse_todo(GIT_TODO, "#"), abbreviate=False), expected)

    def test_real_git_todo_keeps_order(self) -> None:
        commits = [line.commit for line in parse_todo(GIT_TODO, "#") if isinstance(line, CommitLine)]
        self.assertEqual(commits, ["b7a3f37", "d831ae3", "c47bf4f", "46cef12"])

    def test_rebase_merges_todo(self) -> None:
        expected = "".join(line + "\n" for line in GIT_TODO_REBASE_MERGES.splitlines() if line)
        self.assertEqual(format_todo(parse_todo(GIT_TODO_REBASE_MERGES, "#"), abbreviate=False), expected)

    def test_rebase_merges_todo_line_types(self) -> None:
        parsed = parse_todo(GIT_TODO_REBASE_MERGES, "#")
        expected: list[TodoLine] = [
            CommandLine(Command.LABEL, "onto"),
            CommandLine(Command.RESET, "onto"),
            CommitLine(Action.PICK, CommitHash("c47bf4f"), "# Commit 3"),
            CommandLine(Command.LABEL, "branch-point"),
            CommitLine(Action.PICK, CommitHash("66e715f"), "# Feature work"),
            CommandLine(Command.UPDATE_REF, "refs/heads/topic"),
            CommandLine(Command.UPDATE_REF, "refs/heads/feature"),
            CommandLine(Command.LABEL, "topic"),
            CommandLine(Command.RESET, "branch-point # Commit 3"),
            CommitLine(Action.PICK, CommitHash("46cef12"), "# Empty one # empty"),
            CommandLine(Command.MERGE, "-C c368f35 topic # Merge branch 'feature'"),
        ]
        self.assertEqual(parsed, expected)

    def test_only_comments(self) -> None:
        self.assertEqual(parse_todo("# nothing\n\n#\n", "#"), [])

    def test_windows_line_endings(self) -> None:
        self.assertEqual(
            parse_todo("pick abc123 # One\r\npick def456 # Two\r\n", "#"),
            [
                CommitLine(Action.PICK, CommitHash("abc123"), "# One"),
                CommitLine(Action.PICK, CommitHash("def456"), "# Two"),
            ],
        )


class ParseHelpTest(unittest.TestCase):
    def test_git_help_after_the_list(self) -> None:
        _, _, git_help = GIT_TODO.partition("\n\n")
        self.assertTrue(git_help.startswith("# Rebase 46cef12 onto f212809"))
        self.assertEqual(parse_help(GIT_TODO, "#"), git_help)

    def test_comments_in_the_list_are_not_help(self) -> None:
        text = (
            "# pick abc123 Commented out\npick def456 Kept\n# pick 789abc Also commented out\n\n# Help\n#\n"
        )
        self.assertEqual(parse_help(text, "#"), "# Help\n#\n")

    def test_comments_before_the_end_are_not_help(self) -> None:
        self.assertEqual(parse_help("# Help\n\npick abc123 First\n", "#"), "")

    def test_no_help(self) -> None:
        self.assertEqual(parse_help(GIT_TODO_REBASE_MERGES, "#"), "")
        self.assertEqual(parse_help("", "#"), "")

    def test_blank_lines_at_the_end_are_left_out(self) -> None:
        self.assertEqual(parse_help("pick abc123 First\n\n# Help\n\n\n", "#"), "# Help\n")

    def test_indented_comments_are_comments_too(self) -> None:
        self.assertEqual(parse_help("pick abc123 First\n\n  # Help\n#\n", "#"), "  # Help\n#\n")

    def test_comments_start_with_the_comment_string(self) -> None:
        text = "pick abc123 First\n\n; Help\n;\n"
        self.assertEqual(parse_help(text, ";"), "; Help\n;\n")
        self.assertEqual(parse_help(text, "#"), "")

    def test_windows_line_endings(self) -> None:
        self.assertEqual(parse_help("pick abc123 First\r\n\r\n# Help\r\n#\r\n", "#"), "# Help\n#\n")


if __name__ == "__main__":
    unittest.main()
