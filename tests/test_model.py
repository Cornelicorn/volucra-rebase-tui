import dataclasses
import unittest
from collections.abc import Callable, Iterable

from volucra_rebase_tui import model
from volucra_rebase_tui.model import State
from volucra_rebase_tui.rebase_todo import (
    Action,
    BreakLine,
    Command,
    CommandLine,
    TodoLine,
    format_todo,
    parse_line,
)

ABCDE = ("pick a", "pick b", "pick c", "pick d", "pick e")
ABCDEF = (*ABCDE, "pick f")
NOT_COMMITS = (
    "break",
    "exec make",
    "label onto",
    "reset onto",
    "merge -C abc123 topic",
    "update-ref refs/heads/topic",
    "frobnicate x",
    "noop",
)


def parse(*texts: str) -> list[TodoLine]:
    """Parse texts, keeping their order."""
    parsed: list[TodoLine] = []
    for text in texts:
        todo_line = parse_line(text, "#")
        assert todo_line is not None
        parsed.append(todo_line)
    return parsed


def make_state(*specs: str, at: int = 0, selection: Iterable[int] = ()) -> State:
    """A state with specs as lines in screen order, whose ids are their positions.

    The line at position `at` is highlighted, as if the highlight had just moved there.
    """
    state = State.from_todo(parse(*reversed(specs)))
    if not specs:
        return state
    ids = frozenset(selection)
    assert at in state.line_ids, f"No line at position {at}"
    assert ids <= set(state.line_ids), f"No lines at positions {sorted(ids - set(state.line_ids))}"
    return dataclasses.replace(state, highlight=at, anchor=at, selection=ids, range_base=ids)


def lines_of(state: State) -> list[str]:
    """The lines of state as todo text in screen order."""
    return [format_todo([line.todo], abbreviate=False).rstrip() for line in state.lines]


def highlighted(state: State) -> str:
    """The todo text of the highlighted line in state."""
    assert state.highlight is not None
    return lines_of(state)[state.index_of(state.highlight)]


def selected(state: State) -> list[str]:
    """The todo text of the lines selected in state, in screen order."""
    return [
        text for line, text in zip(state.lines, lines_of(state), strict=True) if line.id in state.selection
    ]


class StateTest(unittest.TestCase):
    def test_from_todo_shows_newest_first(self) -> None:
        state = State.from_todo(parse("pick a", "pick b", "pick c"))
        self.assertEqual(lines_of(state), ["pick c", "pick b", "pick a"])

    def test_new_state_numbers_ids_from_the_top(self) -> None:
        # make_state relies on this to refer to lines by position
        self.assertEqual(State.from_todo(parse("pick a", "pick b", "pick c")).line_ids, (0, 1, 2))

    def test_from_todo_highlights_top_line(self) -> None:
        state = State.from_todo(parse("pick a", "pick b", "pick c"))
        self.assertEqual(highlighted(state), "pick c")
        self.assertEqual(state.selection, frozenset())
        self.assertEqual(selected(model.extend_selection(state, 1)), ["pick c", "pick b"])

    def test_to_todo_returns_file_order(self) -> None:
        todo = parse("pick a", "break", "exec make", "pick b")
        self.assertEqual(State.from_todo(todo).to_todo(), todo)

    def test_empty(self) -> None:
        state = State.from_todo([])
        self.assertIsNone(state.highlight)
        self.assertEqual(state.targets, [])
        self.assertEqual(state.next_id, 0)

    def test_targets_without_selection(self) -> None:
        self.assertEqual(make_state(*ABCDE, at=2).targets, [2])

    def test_targets_are_the_selection(self) -> None:
        self.assertEqual(make_state(*ABCDE, selection=[3, 1, 4]).targets, [1, 3, 4])

    def test_targets_follow_moved_lines(self) -> None:
        state = model.move_to_top(make_state(*ABCDE, at=3))
        self.assertEqual(model.highlight(state, 0).targets, [0])
        self.assertEqual(dataclasses.replace(state, selection=frozenset({0, 3})).targets, [3, 0])

    def test_next_id(self) -> None:
        state = make_state("break", "pick a", "exec make")
        self.assertEqual(state.next_id, 3)
        self.assertEqual(model.delete_line(state, 0).next_id, 3)
        self.assertEqual(model.delete_line(state, 2).next_id, 2)

    def test_index_of_unknown_id(self) -> None:
        with self.assertRaises(ValueError):
            make_state(*ABCDE).index_of(9)


class HighlightTest(unittest.TestCase):
    def test_shift_range_starts_at_clicked_line(self) -> None:
        state = model.highlight(make_state(*ABCDE, selection=[1]), 3)
        self.assertEqual(highlighted(state), "pick d")
        self.assertEqual(selected(model.extend_selection(state, 1)), ["pick b", "pick d", "pick e"])

    def test_highlight_keeps_selection(self) -> None:
        self.assertEqual(
            model.highlight(make_state(*ABCDE, selection=[1, 4]), 2).selection, frozenset({1, 4})
        )

    def test_highlight_unknown_id(self) -> None:
        with self.assertRaises(ValueError):
            model.highlight(make_state(*ABCDE), 9)

    def test_move_highlight(self) -> None:
        state = make_state(*ABCDE, at=2)
        self.assertEqual(model.move_highlight(state, 1).highlight, 3)
        self.assertEqual(model.move_highlight(state, -1).highlight, 1)

    def test_move_highlight_stops_at_ends(self) -> None:
        state = make_state(*ABCDE, at=2)
        self.assertEqual(model.move_highlight(state, -10).highlight, 0)
        self.assertEqual(model.move_highlight(state, 10).highlight, 4)

    def test_move_highlight_uses_positions_not_ids(self) -> None:
        state = model.move_down(make_state("pick a", "pick b", "pick c"))
        self.assertEqual(lines_of(state), ["pick b", "pick a", "pick c"])
        self.assertEqual(highlighted(model.move_highlight(state, 1)), "pick c")
        self.assertEqual(highlighted(model.move_highlight(state, -1)), "pick b")

    def test_shift_range_starts_where_the_highlight_moved(self) -> None:
        state = model.move_highlight(make_state(*ABCDE), 2)
        self.assertEqual(selected(model.extend_selection(state, 1)), ["pick c", "pick d"])

    def test_first_and_last(self) -> None:
        state = make_state(*ABCDE, at=2)
        self.assertEqual(highlighted(model.highlight_first(state)), "pick a")
        self.assertEqual(highlighted(model.highlight_last(state)), "pick e")

    def test_empty_list(self) -> None:
        state = make_state()
        self.assertEqual(model.move_highlight(state, 1), state)
        self.assertEqual(model.highlight_first(state), state)
        self.assertEqual(model.highlight_last(state), state)


class SelectionTest(unittest.TestCase):
    def test_toggle_selects_and_deselects(self) -> None:
        state = model.toggle_selection(make_state(*ABCDE, at=2))
        self.assertEqual(state.selection, frozenset({2}))
        self.assertEqual(model.toggle_selection(state).selection, frozenset())

    def test_toggle_keeps_other_lines(self) -> None:
        state = model.toggle_selection(make_state(*ABCDE, at=2, selection=[0, 4]))
        self.assertEqual(state.selection, frozenset({0, 2, 4}))

    def test_space_starts_new_range_at_highlight(self) -> None:
        # The anchor starts at a, after toggle_selection it is c
        state = model.extend_selection(make_state(*ABCDE), 2)
        state = model.toggle_selection(state)
        self.assertEqual(selected(state), ["pick a", "pick b"])
        self.assertEqual(selected(model.extend_selection(state, -1)), ["pick a", "pick b", "pick c"])
        self.assertEqual(
            selected(model.extend_selection(state, 1)), ["pick a", "pick b", "pick c", "pick d"]
        )

    def test_toggle_on_empty_list(self) -> None:
        self.assertEqual(model.toggle_selection(make_state()).selection, frozenset())

    def test_gutter_click_toggles_without_moving_highlight(self) -> None:
        state = model.toggle_selection(make_state(*ABCDE, at=1), 3)
        self.assertEqual(selected(state), ["pick d"])
        self.assertEqual(highlighted(state), "pick b")
        self.assertEqual(selected(model.toggle_selection(state, 3)), [])

    def test_gutter_click_keeps_other_lines(self) -> None:
        state = model.toggle_selection(make_state(*ABCDE, selection=[0, 4]), 2)
        self.assertEqual(selected(state), ["pick a", "pick c", "pick e"])

    def test_shift_range_after_gutter_click_starts_at_highlight(self) -> None:
        #  The anchor starts at a, after toggle_selection it is c
        state = model.extend_selection(make_state(*ABCDE), 2)
        state = model.toggle_selection(state, 0)
        self.assertEqual(selected(state), ["pick b", "pick c"])
        self.assertEqual(selected(model.extend_selection(state, 1)), ["pick b", "pick c", "pick d"])
        self.assertEqual(selected(model.extend_selection(state, -1)), ["pick b", "pick c"])

    def test_gutter_click_on_unknown_line(self) -> None:
        with self.assertRaises(ValueError):
            model.toggle_selection(make_state(*ABCDE), 9)

    def test_extend_selects_from_anchor(self) -> None:
        state = model.extend_selection(make_state(*ABCDE), 2)
        self.assertEqual(state.highlight, 2)
        self.assertEqual(state.selection, frozenset({0, 1, 2}))

    def test_extend_upwards(self) -> None:
        state = model.extend_selection(make_state(*ABCDE, at=3), -2)
        self.assertEqual(state.selection, frozenset({1, 2, 3}))

    def test_range_adds_to_earlier_selection(self) -> None:
        state = model.toggle_selection(make_state(*ABCDEF, at=1))
        state = model.move_highlight(state, 2)
        state = model.extend_selection(model.extend_selection(state, 1), 1)
        self.assertEqual(state.selection, frozenset({1, 3, 4, 5}))

    def test_moving_back_shrinks_only_the_range(self) -> None:
        state = model.toggle_selection(make_state(*ABCDEF, at=1))
        state = model.move_highlight(state, 2)
        state = model.extend_selection(model.extend_selection(state, 1), 1)
        self.assertEqual(model.extend_selection(state, -1).selection, frozenset({1, 3, 4}))

    def test_range_can_cross_the_anchor(self) -> None:
        state = model.toggle_selection(make_state(*ABCDEF, at=1))
        state = model.move_highlight(state, 2)
        state = model.extend_selection(state, 2)
        self.assertEqual(model.extend_selection(state, -4).selection, frozenset({1, 2, 3}))

    def test_earlier_pick_inside_shrunk_range_stays(self) -> None:
        state = model.toggle_selection(make_state(*ABCDEF, at=4))
        state = model.move_highlight(state, -2)
        state = model.extend_selection(state, 3)
        self.assertEqual(state.selection, frozenset({2, 3, 4, 5}))
        self.assertEqual(model.extend_selection(state, -3).selection, frozenset({2, 4}))

    def test_plain_move_ends_the_range(self) -> None:
        state = model.extend_selection(make_state(*ABCDEF), 1)
        state = model.move_highlight(state, 2)
        state = model.extend_selection(state, 1)
        self.assertEqual(state.selection, frozenset({0, 1, 3, 4}))

    def test_extend_stops_at_ends(self) -> None:
        state = model.extend_selection(make_state(*ABCDE, at=3), 10)
        self.assertEqual((state.highlight, state.selection), (4, frozenset({3, 4})))

    def test_extend_at_the_ends_selects_the_highlighted_line(self) -> None:
        for at, delta in ((0, -1), (4, 1)):
            with self.subTest(at=at, delta=delta):
                state = model.extend_selection(make_state(*ABCDE, at=at), delta)
                self.assertEqual((state.highlight, state.selection), (at, frozenset({at})))

    def test_extend_on_empty_list(self) -> None:
        state = make_state()
        self.assertEqual(model.extend_selection(state, 1), state)

    def test_clear(self) -> None:
        state = model.clear_selection(make_state(*ABCDE, at=2, selection=[1, 3]))
        self.assertEqual(selected(state), [])
        self.assertEqual(selected(model.extend_selection(state, 1)), ["pick c", "pick d"])

    def test_extend_after_clear_does_not_restore(self) -> None:
        state = model.extend_selection(make_state(*ABCDE), 2)
        state = model.extend_selection(model.clear_selection(state), 1)
        self.assertEqual(state.selection, frozenset({2, 3}))


class MoveTest(unittest.TestCase):
    def test_up_and_down_without_selection(self) -> None:
        state = make_state(*ABCDE, at=2)
        self.assertEqual(lines_of(model.move_up(state)), ["pick a", "pick c", "pick b", "pick d", "pick e"])
        self.assertEqual(
            lines_of(model.move_down(state)), ["pick a", "pick b", "pick d", "pick c", "pick e"]
        )

    def test_adjacent_block(self) -> None:
        state = make_state(*ABCDE, selection=[1, 2])
        self.assertEqual(lines_of(model.move_up(state)), ["pick b", "pick c", "pick a", "pick d", "pick e"])
        self.assertEqual(
            lines_of(model.move_down(state)), ["pick a", "pick d", "pick b", "pick c", "pick e"]
        )

    def test_up_gathers_at_topmost_then_moves(self) -> None:
        state = model.move_up(make_state(*ABCDE, selection=[1, 3]))
        self.assertEqual(lines_of(state), ["pick a", "pick b", "pick d", "pick c", "pick e"])
        self.assertEqual(lines_of(model.move_up(state)), ["pick b", "pick d", "pick a", "pick c", "pick e"])

    def test_down_gathers_at_bottommost_then_moves(self) -> None:
        state = model.move_down(make_state(*ABCDE, selection=[1, 3]))
        self.assertEqual(lines_of(state), ["pick a", "pick c", "pick b", "pick d", "pick e"])
        self.assertEqual(
            lines_of(model.move_down(state)), ["pick a", "pick c", "pick e", "pick b", "pick d"]
        )

    def test_gathering_three_lines(self) -> None:
        state = make_state(*ABCDE, selection=[0, 2, 4])
        self.assertEqual(lines_of(model.move_up(state)), ["pick a", "pick c", "pick e", "pick b", "pick d"])
        self.assertEqual(
            lines_of(model.move_down(state)), ["pick b", "pick d", "pick a", "pick c", "pick e"]
        )

    def test_top_and_bottom_gather_and_move(self) -> None:
        state = make_state(*ABCDE, selection=[1, 3])
        self.assertEqual(
            lines_of(model.move_to_top(state)), ["pick b", "pick d", "pick a", "pick c", "pick e"]
        )
        self.assertEqual(
            lines_of(model.move_to_bottom(state)), ["pick a", "pick c", "pick e", "pick b", "pick d"]
        )

    def test_no_change_at_the_ends(self) -> None:
        top = make_state(*ABCDE, selection=[0, 1])
        bottom = make_state(*ABCDE, selection=[3, 4])
        self.assertEqual(model.move_up(top), top)
        self.assertEqual(model.move_to_top(top), top)
        self.assertEqual(model.move_down(bottom), bottom)
        self.assertEqual(model.move_to_bottom(bottom), bottom)

    def test_highlight_and_selection_move_with_the_lines(self) -> None:
        state = model.move_down(make_state(*ABCDE, at=1, selection=[1, 2]))
        self.assertEqual(lines_of(state), ["pick a", "pick d", "pick b", "pick c", "pick e"])
        self.assertEqual(highlighted(state), "pick b")
        self.assertEqual(selected(state), ["pick b", "pick c"])

    def test_lines_that_are_not_commits_move_like_commits(self) -> None:
        state = make_state("pick a", "break", "exec make", "pick b", at=2)
        self.assertEqual(lines_of(model.move_up(state)), ["pick a", "exec make", "break", "pick b"])
        self.assertEqual(lines_of(model.move_to_bottom(state)), ["pick a", "break", "pick b", "exec make"])

    def test_empty_list(self) -> None:
        state = make_state()
        for move in (model.move_up, model.move_down, model.move_to_top, model.move_to_bottom):
            with self.subTest(move=move.__name__):
                self.assertEqual(move(state), state)


class DragTest(unittest.TestCase):
    def test_unselected_line_moves_alone(self) -> None:
        state = model.drag_to(make_state(*ABCDE, selection=[1, 3]), 4, 0)
        self.assertEqual(lines_of(state), ["pick e", "pick a", "pick b", "pick c", "pick d"])

    def test_unselected_line_gets_highlight_and_selection_stays(self) -> None:
        state = model.drag_to(make_state(*ABCDE, selection=[1, 3]), 4, 0)
        self.assertEqual(state.highlight, 4)
        self.assertEqual(state.selection, frozenset({1, 3}))

    def test_selected_line_takes_the_selection(self) -> None:
        state = make_state(*ABCDE, selection=[1, 3])
        self.assertEqual(
            lines_of(model.drag_to(state, 1, 3)), ["pick a", "pick c", "pick e", "pick b", "pick d"]
        )

    def test_selected_line_keeps_highlight(self) -> None:
        state = model.drag_to(make_state(*ABCDE, at=0, selection=[1, 3]), 3, 5)
        self.assertEqual(state.highlight, 0)

    def test_line_lands_at_index(self) -> None:
        state = make_state(*ABCDE)
        cases = {
            (0, 2): ["pick b", "pick c", "pick a", "pick d", "pick e"],
            (0, 4): ["pick b", "pick c", "pick d", "pick e", "pick a"],
            (3, 1): ["pick a", "pick d", "pick b", "pick c", "pick e"],
        }
        for (line_id, index), expected in cases.items():
            with self.subTest(line_id=line_id, index=index):
                self.assertEqual(lines_of(model.drag_to(state, line_id, index)), expected)

    def test_grabbed_line_of_a_selection_lands_at_index(self) -> None:
        cases = {
            ((1, 3), 3, 3): ["pick a", "pick c", "pick b", "pick d", "pick e"],
            ((1, 3), 3, 1): ["pick b", "pick d", "pick a", "pick c", "pick e"],
            ((0, 2, 4), 2, 2): ["pick b", "pick a", "pick c", "pick e", "pick d"],
        }
        for (selection, line_id, index), expected in cases.items():
            with self.subTest(selection=selection, line_id=line_id, index=index):
                state = make_state(*ABCDE, selection=selection)
                self.assertEqual(lines_of(model.drag_to(state, line_id, index)), expected)

    def test_drop_past_the_ends_stays_in_the_list(self) -> None:
        state = make_state(*ABCDE, at=2)
        self.assertEqual(
            lines_of(model.drag_to(state, 1, 99)), ["pick a", "pick c", "pick d", "pick e", "pick b"]
        )
        d_on_top = ["pick d", "pick a", "pick b", "pick c", "pick e"]
        for index in (-5, -99):
            with self.subTest(index=index):
                self.assertEqual(lines_of(model.drag_to(state, 3, index)), d_on_top)

    def test_selection_stays_whole_past_the_ends(self) -> None:
        state = make_state(*ABCDE, selection=[1, 3])
        self.assertEqual(
            lines_of(model.drag_to(state, 3, 0)), ["pick b", "pick d", "pick a", "pick c", "pick e"]
        )
        self.assertEqual(
            lines_of(model.drag_to(state, 1, 99)), ["pick a", "pick c", "pick e", "pick b", "pick d"]
        )

    def test_drop_on_own_place(self) -> None:
        self.assertEqual(lines_of(model.drag_to(make_state(*ABCDE, at=2), 2, 2)), list(ABCDE))
        selected = make_state(*ABCDE, selection=[1, 2])
        for line_id, index in ((1, 1), (2, 2)):
            with self.subTest(line_id=line_id):
                self.assertEqual(lines_of(model.drag_to(selected, line_id, index)), list(ABCDE))


class ActionTest(unittest.TestCase):
    def test_set_action_on_highlight(self) -> None:
        state = model.set_action(make_state(*ABCDE, at=1), Action.REWORD)
        self.assertEqual(lines_of(state), ["pick a", "reword b", "pick c", "pick d", "pick e"])

    def test_set_action_on_selection_skips_other_lines(self) -> None:
        state = make_state("pick a", "break", "exec make", "pick b", selection=[0, 1, 3])
        self.assertEqual(
            lines_of(model.set_action(state, Action.SQUASH)), ["squash a", "break", "exec make", "squash b"]
        )

    def test_set_action_replaces_fixup_flag(self) -> None:
        state = model.set_action(make_state("fixup -C a", "pick b"), Action.FIXUP)
        self.assertEqual(lines_of(state), ["fixup a", "pick b"])

    def test_set_action_leaves_highlight_outside_selection(self) -> None:
        state = model.set_action(make_state(*ABCDE, at=2, selection=[1, 3]), Action.EDIT)
        self.assertEqual(lines_of(state), ["pick a", "edit b", "pick c", "edit d", "pick e"])

    def test_set_action_keeps_highlight_and_selection(self) -> None:
        state = model.set_action(make_state(*ABCDE, at=2, selection=[1, 3]), Action.EDIT)
        self.assertEqual(highlighted(state), "pick c")
        self.assertEqual(selected(state), ["edit b", "edit d"])
        self.assertEqual(selected(model.extend_selection(state, 1)), ["edit b", "pick c", "edit d"])

    def test_actions_do_nothing_on_lines_that_are_not_commits(self) -> None:
        state = make_state(*NOT_COMMITS, "pick a", selection=range(len(NOT_COMMITS)))
        for action in Action:
            if action is Action.DROP:
                continue  # d deletes non-commit lines
            with self.subTest(action=action.value):
                self.assertEqual(lines_of(model.set_action(state, action)), [*NOT_COMMITS, "pick a"])

    def test_d_drops_commits(self) -> None:
        self.assertEqual(
            lines_of(model.delete_or_drop(make_state("pick a", "pick b"))), ["drop a", "pick b"]
        )

    def test_d_deletes_every_line_that_is_not_a_commit(self) -> None:
        for text in NOT_COMMITS:
            with self.subTest(line=text):
                self.assertEqual(lines_of(model.delete_or_drop(make_state(text, "pick a"))), ["pick a"])

    def test_d_on_mixed_selection(self) -> None:
        state = model.delete_or_drop(
            make_state("break", "pick a", "exec make", "pick b", at=1, selection=[0, 1, 2])
        )
        self.assertEqual(lines_of(state), ["drop a", "pick b"])
        self.assertEqual(highlighted(state), "drop a")

    def test_d_does_not_drop_the_line_that_takes_the_highlight(self) -> None:
        self.assertEqual(lines_of(model.delete_or_drop(make_state("break", "pick a"))), ["pick a"])

    def test_d_leaves_highlight_outside_selection(self) -> None:
        state = model.delete_or_drop(make_state(*ABCDE, at=2, selection=[1, 3]))
        self.assertEqual(lines_of(state), ["pick a", "drop b", "pick c", "drop d", "pick e"])
        state = model.delete_or_drop(make_state("pick a", "break", "pick b", at=1, selection=[0]))
        self.assertEqual(lines_of(state), ["drop a", "break", "pick b"])

    def test_highlight_moves_to_line_below(self) -> None:
        state = model.delete_or_drop(make_state("pick a", "break", "pick b", at=1))
        self.assertEqual(highlighted(state), "pick b")
        self.assertEqual(selected(model.extend_selection(state, -1)), ["pick a", "pick b"])

    def test_highlight_moves_up_from_last_line(self) -> None:
        self.assertEqual(highlighted(model.delete_or_drop(make_state("pick a", "break", at=1))), "pick a")

    def test_highlight_skips_lines_deleted_with_it(self) -> None:
        state = make_state("pick a", "break", "exec make", "pick b", at=1, selection=[1, 2])
        self.assertEqual(highlighted(model.delete_or_drop(state)), "pick b")

    def test_deleting_only_line(self) -> None:
        state = model.delete_or_drop(make_state("break"))
        self.assertEqual(state.lines, ())
        self.assertIsNone(state.highlight)

    def test_deleted_lines_leave_the_selection(self) -> None:
        # The status line shows the selection count, so it must not count deleted lines
        state = model.delete_or_drop(make_state("break", "pick a", "exec make", selection=[0, 2]))
        self.assertEqual(lines_of(state), ["pick a"])
        self.assertEqual(highlighted(state), "pick a")
        self.assertEqual(state.selection, frozenset())
        self.assertEqual(model.extend_selection(state, 1).selection, frozenset(state.line_ids))

    def test_delete_line_keeps_the_rest_of_the_selection(self) -> None:
        state = model.delete_line(make_state(*ABCDE, at=4, selection=[1, 2, 3]), 2)
        self.assertEqual(selected(state), ["pick b", "pick d"])
        self.assertEqual(highlighted(state), "pick e")
        self.assertEqual(selected(model.extend_selection(state, -1)), ["pick b", "pick d", "pick e"])

    def test_d_on_empty_list(self) -> None:
        self.assertEqual(model.delete_or_drop(make_state()).lines, ())


class ChainTest(unittest.TestCase):
    def test_commit_without_folding_commits_is_its_own_chain(self) -> None:
        state = make_state("pick a", "pick b")
        self.assertEqual(model.chain_of(state, 1), model.Chain(1, (1,)))

    def test_fixups_and_squashes_fold_into_the_next_older_commit(self) -> None:
        state = make_state("pick a", "fixup b", "squash c", "fixup -C d", "fixup -c e", "pick f", "pick g")
        chain = model.Chain(5, (1, 2, 3, 4, 5))
        for line_id in chain.members:
            with self.subTest(line_id=line_id):
                self.assertEqual(model.chain_of(state, line_id), chain)
        self.assertEqual(model.chain_of(state, 0), model.Chain(0, (0,)))
        self.assertEqual(model.chain_of(state, 6), model.Chain(6, (6,)))

    def test_every_other_action_can_be_a_root(self) -> None:
        for action in ("pick", "reword", "edit"):
            with self.subTest(action=action):
                state = make_state("fixup a", f"{action} b")
                self.assertEqual(model.chain_of(state, 0), model.Chain(1, (0, 1)))

    def test_chain_ends_below_the_next_newer_commit_that_does_not_fold(self) -> None:
        state = make_state("fixup a", "pick b", "fixup c", "pick d")
        self.assertEqual(model.chain_of(state, 3), model.Chain(3, (2, 3)))
        self.assertEqual(model.chain_of(state, 0), model.Chain(1, (0, 1)))

    def test_lines_that_are_not_commits_and_dropped_commits_are_skipped(self) -> None:
        state = make_state("fixup a", "break", "drop b", "exec make", "fixup c", "pick d")
        for line_id in (0, 4, 5):
            with self.subTest(line_id=line_id):
                self.assertEqual(model.chain_of(state, line_id), model.Chain(5, (0, 4, 5)))

    def test_dropped_commit_does_not_end_a_chain_above_it(self) -> None:
        state = make_state("pick a", "drop b", "fixup c", "pick d")
        self.assertEqual(model.chain_of(state, 3), model.Chain(3, (2, 3)))

    def test_chain_without_an_older_commit_has_no_root(self) -> None:
        state = make_state("pick a", "fixup b", "squash c")
        self.assertEqual(model.chain_of(state, 1), model.Chain(None, (1, 2)))
        self.assertEqual(model.chain_of(make_state("fixup a", "drop b"), 0), model.Chain(None, (0,)))

    def test_lines_that_are_not_commits_and_dropped_commits_have_no_chain(self) -> None:
        state = make_state("break", "drop a", "pick b")
        for line_id in (0, 1):
            with self.subTest(line_id=line_id), self.assertRaises(ValueError):
                model.chain_of(state, line_id)


KEEP = Action.FIXUP_KEEP_MESSAGE
EDIT = Action.FIXUP_EDIT_MESSAGE


class ChooseMessageTest(unittest.TestCase):
    def test_chosen_member_gets_the_action(self) -> None:
        state = make_state("pick a", "fixup b", "fixup c", "pick d")
        self.assertEqual(
            lines_of(model.choose_message(state, 1, KEEP)), ["pick a", "fixup -C b", "fixup c", "pick d"]
        )
        self.assertEqual(
            lines_of(model.choose_message(state, 2, EDIT)), ["pick a", "fixup b", "fixup -c c", "pick d"]
        )

    def test_other_flags_in_the_chain_turn_into_fixup(self) -> None:
        state = make_state("fixup -c a", "fixup b", "fixup -C c", "pick d")
        self.assertEqual(
            lines_of(model.choose_message(state, 1, KEEP)), ["fixup a", "fixup -C b", "fixup c", "pick d"]
        )

    def test_choosing_the_root_clears_the_chain(self) -> None:
        state = make_state("fixup -C a", "fixup b", "fixup -c c", "pick d")
        self.assertEqual(
            lines_of(model.choose_message(state, 3, KEEP)), ["fixup a", "fixup b", "fixup c", "pick d"]
        )

    def test_other_chains_keep_their_flags(self) -> None:
        state = make_state("fixup -C a", "pick b", "fixup c", "pick d")
        self.assertEqual(
            lines_of(model.choose_message(state, 2, KEEP)), ["fixup -C a", "pick b", "fixup -C c", "pick d"]
        )

    def test_squashes_stay_unless_chosen(self) -> None:
        state = make_state("squash a", "fixup -C b", "pick c")
        self.assertEqual(lines_of(model.choose_message(state, 2, KEEP)), ["squash a", "fixup b", "pick c"])
        self.assertEqual(lines_of(model.choose_message(state, 0, KEEP)), ["fixup -C a", "fixup b", "pick c"])

    def test_highlight_and_selection_stay(self) -> None:
        state = model.choose_message(
            make_state("fixup a", "fixup b", "pick c", at=2, selection=[0]), 1, KEEP
        )
        self.assertEqual(state.highlight, 2)
        self.assertEqual(state.selection, {0})


def marked(state: State, action: Action = KEEP) -> State:
    """What C, or c for EDIT, does to state when it opens no prompt."""
    result = model.start_message(state, action)
    assert isinstance(result, State), result
    return result


def prompted(state: State, action: Action = KEEP) -> model.Prompt:
    """The prompt that C, or c for EDIT, opens for state."""
    result = model.start_message(state, action)
    assert isinstance(result, model.Prompt), result
    return result


def chosen(prompt: model.Prompt) -> model.Prompt:
    """The prompt for the next chain after choosing in prompt."""
    result = model.choose_in_prompt(prompt)
    assert isinstance(result, model.Prompt), result
    return result


def finished(prompt: model.Prompt) -> State:
    """The list after choosing in the last prompt."""
    result = model.choose_in_prompt(prompt)
    assert isinstance(result, State), result
    return result


class StartMessageTest(unittest.TestCase):
    def test_single_target_is_marked_directly(self) -> None:
        for action, text in ((KEEP, "fixup -C a"), (EDIT, "fixup -c a")):
            with self.subTest(action=action):
                self.assertEqual(lines_of(marked(make_state("pick a", "pick b"), action)), [text, "pick b"])

    def test_other_flag_in_the_new_chain_turns_into_fixup(self) -> None:
        state = make_state("pick a", "fixup -C b", "pick c")
        self.assertEqual(lines_of(marked(state)), ["fixup -C a", "fixup b", "pick c"])

    def test_selected_commit_is_the_target(self) -> None:
        state = make_state("pick a", "pick b", "pick c", at=0, selection=[1])
        self.assertEqual(lines_of(marked(state)), ["pick a", "fixup -C b", "pick c"])

    def test_dropped_commit_and_commit_without_an_older_one_are_marked_too(self) -> None:
        self.assertEqual(lines_of(marked(make_state("drop a", "pick b"))), ["fixup -C a", "pick b"])
        self.assertEqual(lines_of(marked(make_state("pick a"))), ["fixup -C a"])

    def test_lines_that_are_not_commits_are_left_alone(self) -> None:
        state = make_state("break", "pick a", "pick b")
        self.assertEqual(marked(state), state)
        selected = make_state("break", "pick a", "pick b", selection=[0, 1])
        self.assertEqual(lines_of(marked(selected)), ["break", "fixup -C a", "pick b"])

    def test_empty_list(self) -> None:
        self.assertEqual(marked(make_state()), make_state())


class PromptTest(unittest.TestCase):
    def test_several_targets_become_fixup_and_their_chain_is_asked(self) -> None:
        prompt = prompted(make_state("pick a", "drop b", "pick c", selection=[0, 1]))
        self.assertEqual(lines_of(prompt.state), ["fixup a", "fixup b", "pick c"])
        self.assertEqual(prompt.chain, model.Chain(2, (0, 1, 2)))
        self.assertEqual(prompt.action, KEEP)

    def test_flags_on_targets_turn_into_fixup(self) -> None:
        prompt = prompted(make_state("fixup -C a", "pick b", "pick c", selection=[0, 1]))
        self.assertEqual(lines_of(prompt.state), ["fixup a", "fixup b", "pick c"])

    def test_highlight_starts_on_the_member_whose_message_the_chain_keeps(self) -> None:
        prompt = prompted(make_state("pick a", "pick b", "fixup -c c", "pick d", selection=[0, 1]))
        self.assertEqual(prompt.highlight, 2)

    def test_highlight_starts_on_the_root_without_a_flag_or_with_several(self) -> None:
        for flags in (("fixup c", "fixup d"), ("fixup -C c", "fixup -c d")):
            with self.subTest(flags=flags):
                prompt = prompted(make_state("pick a", "pick b", *flags, "pick e", selection=[0, 1]))
                self.assertEqual(prompt.highlight, 4)

    def test_one_prompt_per_chain_from_top_to_bottom(self) -> None:
        prompt = prompted(make_state("pick a", "pick b", "pick c", "pick d", selection=[2, 0]))
        self.assertEqual(prompt.chains, (model.Chain(1, (0, 1)), model.Chain(3, (2, 3))))

    def test_groups_in_the_same_chain_share_a_prompt(self) -> None:
        prompt = prompted(make_state("pick a", "fixup b", "pick c", "pick d", selection=[0, 2]))
        self.assertEqual(prompt.chains, (model.Chain(3, (0, 1, 2, 3)),))

    def test_targets_without_an_older_commit_get_no_prompt(self) -> None:
        self.assertEqual(
            lines_of(marked(make_state("pick a", "pick b", selection=[0, 1]))), ["fixup a", "fixup b"]
        )
        prompt = prompted(make_state("pick a", "pick b", "pick c", selection=[0, 2]))
        self.assertEqual(prompt.chains, (model.Chain(1, (0, 1)),))
        self.assertEqual(lines_of(prompt.state), ["fixup a", "pick b", "fixup c"])

    def test_highlight_moves_only_among_the_chain_members(self) -> None:
        prompt = prompted(make_state("pick a", "break", "pick b", "pick c", selection=[0, 2]))
        self.assertEqual(prompt.highlight, 3)
        expected = {-1: 2, -2: 0, -9: 0, 1: 3}
        for delta, line_id in expected.items():
            with self.subTest(delta=delta):
                self.assertEqual(model.move_prompt_highlight(prompt, delta).highlight, line_id)

    def test_highlight_goes_only_to_chain_members(self) -> None:
        prompt = prompted(make_state("pick a", "pick b", "pick c", "pick d", selection=[0, 2]))
        self.assertEqual(model.highlight_in_prompt(prompt, 0).highlight, 0)
        for line_id in (2, 3, 99):
            with self.subTest(line_id=line_id):
                self.assertEqual(model.highlight_in_prompt(prompt, line_id), prompt)

    def test_choice_in_the_last_chain_finishes_the_operation(self) -> None:
        prompt = model.highlight_in_prompt(
            prompted(make_state("pick a", "pick b", "pick c", selection=[0, 1])), 1
        )
        self.assertEqual(lines_of(finished(prompt)), ["fixup a", "fixup -C b", "pick c"])

    def test_choosing_the_root_keeps_its_message(self) -> None:
        prompt = prompted(make_state("pick a", "pick b", "fixup -C c", "pick d", selection=[0, 1]))
        self.assertEqual(
            lines_of(finished(model.highlight_in_prompt(prompt, 3))),
            ["fixup a", "fixup b", "fixup c", "pick d"],
        )

    def test_choice_moves_on_to_the_next_chain(self) -> None:
        first = model.highlight_in_prompt(prompted(make_state(*ABCDE, selection=[0, 2]), EDIT), 0)
        second = chosen(first)
        self.assertEqual(second.chain, model.Chain(3, (2, 3)))
        self.assertEqual(second.highlight, 3)
        self.assertEqual(lines_of(second.state), ["fixup -c a", "pick b", "fixup c", "pick d", "pick e"])
        last = finished(model.highlight_in_prompt(second, 2))
        self.assertEqual(lines_of(last), ["fixup -c a", "pick b", "fixup -c c", "pick d", "pick e"])

    def test_back_returns_to_the_previous_chain_as_it_opened(self) -> None:
        first = prompted(make_state(*ABCDE, selection=[0, 2]))
        second = chosen(model.highlight_in_prompt(first, 0))
        self.assertEqual(model.prompt_back(second), first)

    def test_back_at_the_first_chain_cancels(self) -> None:
        self.assertIsNone(model.prompt_back(prompted(make_state(*ABCDE, selection=[0, 2]))))

    def test_highlight_and_selection_of_the_list_stay(self) -> None:
        state = finished(chosen(prompted(make_state(*ABCDE, at=4, selection=[0, 2]))))
        self.assertEqual(state.highlight, 4)
        self.assertEqual(state.selection, {0, 2})


class InsertTest(unittest.TestCase):
    def test_goes_just_above_highlight(self) -> None:
        state = model.insert_after(make_state("pick a", "pick b", at=1), [BreakLine()])
        self.assertEqual(lines_of(state), ["pick a", "break", "pick b"])

    def test_above_top_line(self) -> None:
        state = model.insert_after(make_state("pick a", "pick b"), [BreakLine()])
        self.assertEqual(lines_of(state), ["break", "pick a", "pick b"])

    def test_new_line_gets_highlight(self) -> None:
        state = model.insert_after(make_state("pick a", "pick b", at=1), [BreakLine()])
        self.assertEqual(highlighted(state), "break")
        self.assertEqual(selected(model.extend_selection(state, 1)), ["break", "pick b"])

    def test_new_lines_get_unused_ids(self) -> None:
        state = model.delete_line(make_state("pick a", "pick b", "break", at=2), 0)
        exec_lines = [CommandLine(Command.EXEC, "one"), CommandLine(Command.EXEC, "two")]
        for line_ids in (
            model.insert_after(state, exec_lines).line_ids,
            model.replace_line(state, 1, exec_lines).line_ids,
        ):
            self.assertEqual(len(set(line_ids)), len(line_ids))

    def test_several_lines_keep_file_order(self) -> None:
        exec_lines = [CommandLine(Command.EXEC, "one"), CommandLine(Command.EXEC, "two")]
        state = model.insert_after(make_state("pick a", "pick b", at=1), exec_lines)
        self.assertEqual(lines_of(state), ["pick a", "exec two", "exec one", "pick b"])
        self.assertEqual(state.to_todo()[1:3], exec_lines)
        self.assertEqual(highlighted(state), "exec one")

    def test_keeps_selection(self) -> None:
        state = model.insert_after(make_state("pick a", "pick b", at=1, selection=[0]), [BreakLine()])
        self.assertEqual(state.selection, frozenset({0}))

    def test_into_empty_list(self) -> None:
        state = model.insert_after(make_state(), [BreakLine()])
        self.assertEqual(lines_of(state), ["break"])
        self.assertEqual(highlighted(state), "break")

    def test_nothing_to_insert(self) -> None:
        state = make_state("pick a", "pick b")
        self.assertEqual(model.insert_after(state, []), state)


class ReplaceLineTest(unittest.TestCase):
    def test_replace_keeps_id_and_position(self) -> None:
        state = model.replace_line(
            make_state("pick a", "exec old", "pick b"), 1, [CommandLine(Command.EXEC, "new")]
        )
        self.assertEqual(lines_of(state), ["pick a", "exec new", "pick b"])
        self.assertEqual(state.line_ids, (0, 1, 2))

    def test_further_lines_go_after_it_in_file_order(self) -> None:
        new_lines = [CommandLine(Command.EXEC, "new"), CommandLine(Command.EXEC, "more")]
        state = model.replace_line(make_state("exec old", "pick a"), 0, new_lines)
        self.assertEqual(lines_of(state), ["exec more", "exec new", "pick a"])

    def test_replaced_line_stays_selected(self) -> None:
        state = model.replace_line(
            make_state("pick a", "exec old", "pick b", selection=[1]), 1, [CommandLine(Command.EXEC, "new")]
        )
        self.assertEqual(selected(state), ["exec new"])

    def test_highlight_stays_on_replaced_line(self) -> None:
        new_lines = [CommandLine(Command.EXEC, "new"), CommandLine(Command.EXEC, "more")]
        state = model.replace_line(make_state("exec old", "pick a"), 0, new_lines)
        self.assertEqual(highlighted(state), "exec new")

    def test_empty_keeps_old_line(self) -> None:
        state = make_state("exec old", "pick a")
        self.assertEqual(model.replace_line(state, 0, []), state)


class ReplaceAllTest(unittest.TestCase):
    def test_lines_come_from_file_order(self) -> None:
        state = model.replace_all(make_state("pick a"), parse("pick b", "break", "pick c"))
        self.assertEqual(lines_of(state), ["pick c", "break", "pick b"])

    def test_highlight_stays_on_same_commit(self) -> None:
        state = model.replace_all(
            make_state("pick a", "pick b", "pick c", at=1), parse("squash b", "pick c", "pick a")
        )
        self.assertEqual(lines_of(state), ["pick a", "pick c", "squash b"])
        self.assertEqual(highlighted(state), "squash b")

    def test_selection_is_cleared(self) -> None:
        state = model.replace_all(make_state(*ABCDE, selection=[1, 2]), parse("pick e", "pick d"))
        self.assertEqual(state.selection, frozenset())

    def test_removed_commit_keeps_screen_position(self) -> None:
        state = model.replace_all(make_state("pick a", "pick b", "pick c", at=1), parse("pick c", "pick a"))
        self.assertEqual(highlighted(state), "pick c")

    def test_line_that_is_not_a_commit_is_matched_by_text(self) -> None:
        state = model.replace_all(make_state("exec make", "pick a"), parse("exec make", "pick a"))
        self.assertEqual(lines_of(state), ["pick a", "exec make"])
        self.assertEqual(highlighted(state), "exec make")

    def test_everything_removed(self) -> None:
        state = model.replace_all(make_state(*ABCDE), [])
        self.assertEqual(state.lines, ())
        self.assertIsNone(state.highlight)

    def test_from_empty_list(self) -> None:
        self.assertEqual(highlighted(model.replace_all(make_state(), parse("pick a"))), "pick a")


class ValidateTest(unittest.TestCase):
    def test_valid_todo(self) -> None:
        self.assertIsNone(model.validate(make_state("squash b", "pick a")))

    def test_oldest_line_squash_or_fixup(self) -> None:
        for text in ["squash a", "fixup a", "fixup -C a", "fixup -c a"]:
            with self.subTest(line=text):
                self.assertIsNotNone(model.validate(make_state("pick b", text)))

    def test_warning_names_the_action(self) -> None:
        warning = model.validate(make_state("pick b", "fixup -C a"))
        assert warning is not None
        self.assertIn("fixup -C", warning)

    def test_dropped_lines_are_skipped(self) -> None:
        self.assertIsNotNone(model.validate(make_state("fixup b", "drop a")))
        self.assertIsNotNone(model.validate(make_state("fixup c", "drop b", "drop a")))

    def test_lines_that_are_not_commits_count_as_before(self) -> None:
        for text in NOT_COMMITS:
            with self.subTest(line=text):
                self.assertIsNone(model.validate(make_state("fixup b", text)))

    def test_empty_list(self) -> None:
        self.assertIsNotNone(model.validate(make_state()))

    def test_everything_dropped(self) -> None:
        self.assertIsNone(model.validate(make_state("drop b", "drop a")))


class HistoryTest(unittest.TestCase):
    def test_starts_at_given_state(self) -> None:
        state = make_state(*ABCDE)
        self.assertIs(model.History(state).current, state)

    def test_every_change_to_the_lines_is_a_step(self) -> None:
        before = make_state(*ABCDE, at=2)
        changes = {
            "set_action": model.set_action(before, Action.REWORD),
            "move_up": model.move_up(before),
            "drag_to": model.drag_to(before, 0, 5),
            "delete_or_drop": model.delete_or_drop(before),
            "insert_after": model.insert_after(before, [BreakLine()]),
            "replace_all": model.replace_all(before, parse("pick a", "pick b")),
        }
        for name, after in changes.items():
            with self.subTest(command=name):
                history = model.History(before)
                history.apply(after)
                self.assertIs(history.current, after)
                history.undo()
                self.assertIs(history.current, before)
                history.redo()
                self.assertIs(history.current, after)

    def test_highlight_and_selection_alone_are_shown_but_not_steps(self) -> None:
        history = model.History(make_state(*ABCDE))
        commands: list[Callable[[State], State]] = [
            lambda state: model.move_highlight(state, 2),
            model.toggle_selection,
            lambda state: model.extend_selection(state, 1),
            model.clear_selection,
        ]
        for command in commands:
            state = command(history.current)
            history.apply(state)
            self.assertIs(history.current, state)
        last = history.current
        history.undo()
        self.assertIs(history.current, last)

    def test_commands_that_change_nothing_are_not_steps(self) -> None:
        top = make_state(*ABCDE)
        on_break = make_state("break", "pick a")
        dropped = make_state("drop a", "pick b")
        # After a move the ids are out of order, and v numbers them again.
        moved = model.move_down(top)
        cases = {
            "p on a break": (on_break, model.set_action(on_break, Action.PICK)),
            "{ on the top line": (top, model.move_to_top(top)),
            "drag onto its own place": (top, model.drag_to(top, 0, 0)),
            "d on a dropped commit": (dropped, model.delete_or_drop(dropped)),
            "v without edits": (moved, model.replace_all(moved, moved.to_todo())),
        }
        for name, (before, after) in cases.items():
            with self.subTest(command=name):
                history = model.History(before)
                history.apply(after)
                history.undo()
                self.assertIs(history.current, after)

    def test_undo_returns_highlight_to_where_the_change_was_made(self) -> None:
        history = model.History(make_state(*ABCDE))
        at_c = model.move_highlight(history.current, 2)
        history.apply(at_c)
        history.apply(model.set_action(at_c, Action.REWORD))
        history.apply(model.highlight_last(history.current))
        history.undo()
        self.assertIs(history.current, at_c)

    def test_steps_undo_and_redo_in_order(self) -> None:
        states = [make_state(*ABCDE)]
        for command in (model.move_down, model.move_down, model.delete_or_drop):
            states.append(command(states[-1]))
        history = model.History(states[0])
        for state in states[1:]:
            history.apply(state)
        for state in reversed(states[:-1]):
            history.undo()
            self.assertIs(history.current, state)
        for state in states[1:]:
            history.redo()
            self.assertIs(history.current, state)

    def test_new_change_clears_redo(self) -> None:
        before = make_state(*ABCDE)
        history = model.History(before)
        history.apply(model.move_down(before))
        history.undo()
        changed = model.set_action(before, Action.EDIT)
        history.apply(changed)
        history.redo()
        self.assertIs(history.current, changed)

    def test_highlight_move_after_undo_keeps_redo(self) -> None:
        before = make_state(*ABCDE)
        after = model.move_down(before)
        history = model.History(before)
        history.apply(after)
        history.undo()
        moved = model.move_highlight(history.current, 3)
        history.apply(moved)
        history.redo()
        self.assertIs(history.current, after)
        history.undo()
        self.assertIs(history.current, moved)

    def test_undo_and_redo_with_nothing_to_do(self) -> None:
        before = make_state(*ABCDE)
        history = model.History(before)
        history.undo()
        self.assertIs(history.current, before)
        after = model.move_down(before)
        history.apply(after)
        history.redo()
        self.assertIs(history.current, after)


if __name__ == "__main__":
    unittest.main()
