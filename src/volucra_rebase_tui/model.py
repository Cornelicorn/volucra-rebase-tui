import dataclasses
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Self

from .rebase_todo import Action, CommitLine, TodoLine

# The actions that pick the message of a chain
MESSAGE_ACTIONS = (Action.FIXUP_KEEP_MESSAGE, Action.FIXUP_EDIT_MESSAGE)


@dataclass(frozen=True)
class Line:
    """One todo line with an id that stays the same while the line moves."""

    id: int
    todo: TodoLine


@dataclass(frozen=True)
class State:
    """The lines in screen order, newest first, plus highlight and selection as line ids.

    Every id in highlight, selection, anchor and range_base exists in lines.
    """

    lines: tuple[Line, ...]
    highlight: int | None
    selection: frozenset[int] = frozenset()
    anchor: int | None = None
    range_base: frozenset[int] = frozenset()

    @property
    def next_id(self) -> int:
        """An id no line in this state has."""
        return max((line.id for line in self.lines), default=-1) + 1

    @property
    def targets(self) -> list[int]:
        """The ids a command acts on: the selection, or the highlighted line."""
        selected = [line.id for line in self.lines if line.id in self.selection]
        if not selected and self.highlight is not None:
            return [self.highlight]
        return selected

    @property
    def line_ids(self) -> tuple[int, ...]:
        """All line ids in screen order."""
        return tuple(line.id for line in self.lines)

    @classmethod
    def from_todo(cls, todo: Sequence[TodoLine]) -> Self:
        """Build a state from todo lines in file order."""
        lines = tuple(Line(i, todo_line) for i, todo_line in enumerate(reversed(todo)))
        highlight = 0 if lines else None
        return cls(lines, highlight, anchor=highlight)

    def to_todo(self) -> list[TodoLine]:
        """The todo lines in file order."""
        return [line.todo for line in reversed(self.lines)]

    def index_of(self, line_id: int) -> int:
        """The screen position of a line."""
        for i, line in enumerate(self.lines):
            if line.id == line_id:
                return i
        raise ValueError(f"No line with id {line_id} found")


def _with_action(line: Line, action: Action) -> Line:
    """Set action on line if it is a commit."""
    if isinstance(line.todo, CommitLine):
        return Line(line.id, dataclasses.replace(line.todo, action=action))
    return line


def delete_line(state: State, line_id: int) -> State:
    """Delete the line with line_id."""
    position = state.index_of(line_id)
    lines = tuple(line for line in state.lines if line.id != line_id)
    if state.highlight != line_id:
        highlight = state.highlight
    elif lines:
        # The line below moved up into the deleted line's position
        # at the end, take the line above.
        highlight = lines[min(position, len(lines) - 1)].id
    else:
        highlight = None
    # Like after a plain move, the anchor follows the highlight when its line is gone.
    anchor = state.anchor if state.anchor != line_id else highlight
    return dataclasses.replace(
        state,
        lines=lines,
        highlight=highlight,
        selection=state.selection - {line_id},
        anchor=anchor,
        range_base=state.range_base - {line_id},
    )


def delete_or_drop(state: State) -> State:
    """Delete the target lines that aren't commits and mark the target commits as drop."""
    target_ids = set(state.targets)
    lines = tuple(_with_action(line, Action.DROP) if line.id in target_ids else line for line in state.lines)
    state = dataclasses.replace(state, lines=lines)
    for line in lines:
        if line.id in target_ids and not isinstance(line.todo, CommitLine):
            state = delete_line(state, line.id)
    return state


def _place(lines: tuple[Line, ...], line_ids: Sequence[int], index: int) -> tuple[Line, ...]:
    """Move the lines with line_ids out of lines as one block to position index among the remaining lines."""
    ids = set(line_ids)
    block = tuple(line for line in lines if line.id in ids)
    rest = tuple(line for line in lines if line.id not in ids)
    index = max(0, min(index, len(rest)))
    return rest[:index] + block + rest[index:]


def _id_at(state: State, position: int) -> int:
    """The id of the line at position in state, limited to the list."""
    return state.lines[max(0, min(position, len(state.lines) - 1))].id


def highlight(state: State, line_id: int) -> State:
    """Highlight the line with line_id."""
    state.index_of(line_id)  # Raises ValueError for an unknown id.
    return dataclasses.replace(state, highlight=line_id, anchor=line_id, range_base=state.selection)


def move_highlight(state: State, delta: int) -> State:
    """Move the highlight by delta lines, negative for up."""
    # Handle no existing highlight
    if state.highlight is None:
        return state
    return highlight(state, _id_at(state, state.index_of(state.highlight) + delta))


def highlight_first(state: State) -> State:
    """Highlight the top line."""
    # Handle no lines
    if not state.lines:
        return state
    return highlight(state, state.lines[0].id)


def highlight_last(state: State) -> State:
    """Highlight the bottom line."""
    # Handle no lines
    if not state.lines:
        return state
    return highlight(state, state.lines[-1].id)


def extend_selection(state: State, delta: int) -> State:
    """Move the highlight by delta lines and extend the selection with it."""
    if state.highlight is None:
        return state
    new_highlight = _id_at(state, state.index_of(state.highlight) + delta)
    anchor = state.highlight if state.anchor is None else state.anchor
    start, end = sorted((state.index_of(anchor), state.index_of(new_highlight)))
    span = frozenset(line.id for line in state.lines[start : end + 1])
    return dataclasses.replace(
        state, highlight=new_highlight, anchor=anchor, selection=state.range_base | span
    )


def toggle_selection(state: State, line_id: int | None = None) -> State:
    """Select or deselect the line with line_id, or the highlighted line if line_id is None."""
    if line_id is None:
        line_id = state.highlight
    if line_id is None:
        return state
    state.index_of(line_id)  # Raises ValueError for an unknown id.
    selection = state.selection ^ {line_id}
    # Like a plain move, a toggle starts a new Shift range at the highlight.
    return dataclasses.replace(state, selection=selection, anchor=state.highlight, range_base=selection)


def clear_selection(state: State) -> State:
    """Deselect everything."""
    return dataclasses.replace(state, selection=frozenset(), anchor=state.highlight, range_base=frozenset())


def _is_contiguous(positions: Sequence[int]) -> bool:
    """Whether positions, sorted, form one unbroken block."""
    return positions[-1] - positions[0] + 1 == len(positions)


def move_up(state: State) -> State:
    """Move the targets one line up."""
    targets = state.targets
    if not targets:
        return state
    positions = [state.index_of(line_id) for line_id in targets]
    top = positions[0]
    if not _is_contiguous(positions):
        # Gather the block at the topmost target
        # the next press moves it.
        index = top
    elif top == 0:
        return state
    else:
        index = top - 1
    return dataclasses.replace(state, lines=_place(state.lines, targets, index))


def move_down(state: State) -> State:
    """Move the targets one line down."""
    targets = state.targets
    if not targets:
        return state
    positions = [state.index_of(line_id) for line_id in targets]
    bottom = positions[-1]
    # Among the remaining lines, a block that ends at bottom starts at this index.
    block_start = bottom - len(targets) + 1
    if not _is_contiguous(positions):
        # Gather the block so that it ends at the bottommost target
        # the next press moves it.
        index = block_start
    elif bottom == len(state.lines) - 1:
        return state
    else:
        index = block_start + 1
    return dataclasses.replace(state, lines=_place(state.lines, targets, index))


def move_to_top(state: State) -> State:
    """Move the targets to the top."""
    return dataclasses.replace(state, lines=_place(state.lines, state.targets, 0))


def move_to_bottom(state: State) -> State:
    """Move the targets to the bottom."""
    return dataclasses.replace(state, lines=_place(state.lines, state.targets, len(state.lines)))


def drag_to(state: State, line_id: int, index: int) -> State:
    """Move the line with line_id, or the selection it belongs to, so that line_id lands at index."""
    if line_id in state.selection:
        moving = state.targets
    else:
        moving = [line_id]
        state = highlight(state, line_id)
    # The moving lines above line_id go above index
    return dataclasses.replace(state, lines=_place(state.lines, moving, index - moving.index(line_id)))


def set_action(state: State, action: Action) -> State:
    """Set action on the target commits."""
    target_ids = set(state.targets)
    lines = tuple(_with_action(line, action) if line.id in target_ids else line for line in state.lines)
    return dataclasses.replace(state, lines=lines)


@dataclass(frozen=True)
class Chain:
    """A commit and the squash and fixup commits that fold into it"""

    # None when no older commit is left to fold into
    root: int | None
    # Every commit of the chain in screen order, the root last
    members: tuple[int, ...]


@dataclass(frozen=True)
class Prompt:
    """A C or c operation that asks each chain which message to keep"""

    action: Action
    # The chains to ask, from top to bottom; each has a root
    chains: tuple[Chain, ...]
    # The list as it was when each prompt so far opened
    states: tuple[State, ...]
    # The chain member highlighted in the prompt
    highlight: int

    @property
    def chain(self) -> Chain:
        """The chain the prompt asks"""
        return self.chains[len(self.states) - 1]

    @property
    def state(self) -> State:
        """The list as the prompt shows it"""
        return self.states[-1]


def _folds(action: Action) -> bool:
    """Whether a commit with action folds into the next older commit"""
    return action is Action.SQUASH or action.is_fixup


def _live_commits(state: State) -> list[tuple[int, Action]]:
    """The id and action of every commit that isn't dropped, in screen order"""
    return [
        (line.id, line.todo.action)
        for line in state.lines
        if isinstance(line.todo, CommitLine) and line.todo.action is not Action.DROP
    ]


def chain_of(state: State, line_id: int) -> Chain:
    """The chain that the commit with line_id belongs to"""
    commits = _live_commits(state)
    ids = [commit_id for commit_id, _ in commits]
    if line_id not in ids:
        raise ValueError(f"No commit that isn't dropped has id {line_id}")
    # Down to the root, which is older and so further down
    bottom = ids.index(line_id)
    while bottom < len(commits) and _folds(commits[bottom][1]):
        bottom += 1
    root = ids[bottom] if bottom < len(ids) else None
    # Up through everything that folds into it
    top = bottom
    while top > 0 and _folds(commits[top - 1][1]):
        top -= 1
    return Chain(root, tuple(ids[top : bottom + 1]))


def choose_message(state: State, line_id: int, action: Action) -> State:
    """Keep the message of the commit with line_id in its chain, marking it with action"""
    chain = chain_of(state, line_id)

    def marked(line: Line) -> Line:
        if line.id not in chain.members or line.id == chain.root:
            return line
        if line.id == line_id:
            return _with_action(line, action)
        # A chain keeps only one message
        if isinstance(line.todo, CommitLine) and line.todo.action in MESSAGE_ACTIONS:
            return _with_action(line, Action.FIXUP)
        return line

    return dataclasses.replace(state, lines=tuple(marked(line) for line in state.lines))


def _prompt(action: Action, chains: tuple[Chain, ...], states: tuple[State, ...]) -> Prompt:
    """The prompt for the chain after the choices made in states"""
    state = states[-1]
    chain = chains[len(states) - 1]
    actions = {line.id: line.todo.action for line in state.lines if isinstance(line.todo, CommitLine)}
    flagged = [member for member in chain.members if actions[member] in MESSAGE_ACTIONS]
    # The member whose message the chain keeps so far; the root comes last
    highlight = flagged[0] if len(flagged) == 1 else chain.members[-1]
    return Prompt(action, chains, states, highlight)


def start_message(state: State, action: Action) -> State | Prompt:
    """Mark the target commit with action, or ask each chain of several targets which message to keep"""
    targets = set(state.targets)
    commits = [line.id for line in state.lines if line.id in targets and isinstance(line.todo, CommitLine)]
    if not commits:
        return state
    if len(commits) == 1:
        return choose_message(set_action(state, action), commits[0], action)
    fixups = set_action(state, Action.FIXUP)
    chains: list[Chain] = []
    for commit in commits:
        chain = chain_of(fixups, commit)
        # Without a root, no message needs choosing
        if chain.root is not None and chain not in chains:
            chains.append(chain)
    if not chains:
        return fixups
    return _prompt(action, tuple(chains), (fixups,))


def move_prompt_highlight(prompt: Prompt, delta: int) -> Prompt:
    """Move the highlight in prompt by delta chain members, negative for up"""
    members = prompt.chain.members
    index = max(0, min(members.index(prompt.highlight) + delta, len(members) - 1))
    return dataclasses.replace(prompt, highlight=members[index])


def highlight_in_prompt(prompt: Prompt, line_id: int) -> Prompt:
    """Highlight the commit with line_id in prompt if it belongs to the chain"""
    if line_id not in prompt.chain.members:
        return prompt
    return dataclasses.replace(prompt, highlight=line_id)


def choose_in_prompt(prompt: Prompt) -> State | Prompt:
    """Keep the message of the highlighted commit, then ask the next chain if one is left"""
    state = choose_message(prompt.state, prompt.highlight, prompt.action)
    if len(prompt.states) == len(prompt.chains):
        return state
    return _prompt(prompt.action, prompt.chains, (*prompt.states, state))


def prompt_back(prompt: Prompt) -> Prompt | None:
    """The prompt for the previous chain, or None at the first one"""
    if len(prompt.states) == 1:
        return None
    return _prompt(prompt.action, prompt.chains, prompt.states[:-1])


def _new_lines(state: State, todo_lines: Sequence[TodoLine]) -> tuple[Line, ...]:
    """Lines with ids that are new in state for todo_lines in file order, returned in screen order."""
    first_id = state.next_id
    return tuple(Line(first_id + i, todo_line) for i, todo_line in enumerate(reversed(todo_lines)))


def insert_after(state: State, todo_lines: Sequence[TodoLine]) -> State:
    """Insert todo_lines, given in file order, after the highlighted line in file order."""
    if not todo_lines:
        return state
    new = _new_lines(state, todo_lines)
    # After the highlighted line in file order is just above it on screen.
    position = 0 if state.highlight is None else state.index_of(state.highlight)
    lines = state.lines[:position] + new + state.lines[position:]
    # The first line in file order is the last one on screen.
    return highlight(dataclasses.replace(state, lines=lines), new[-1].id)


def replace_line(state: State, line_id: int, todo_lines: Sequence[TodoLine]) -> State:
    """Replace the line with line_id with todo_lines, given in file order."""
    if not todo_lines:
        return state
    position = state.index_of(line_id)
    # handle original line separately so its id stays the same for all other state attributes
    replaced = Line(line_id, todo_lines[0])
    new = _new_lines(state, todo_lines[1:])
    lines = state.lines[:position] + new + (replaced,) + state.lines[position + 1 :]
    return dataclasses.replace(state, lines=lines)


def _same_line(old: TodoLine, new: TodoLine) -> bool:
    if isinstance(old, CommitLine) and isinstance(new, CommitLine):
        return old.commit == new.commit
    return old == new


def replace_all(state: State, todo: Sequence[TodoLine]) -> State:
    """Replace all lines with todo, given in file order."""
    new_state = State.from_todo(todo)
    if state.highlight is None or not new_state.lines:
        return new_state
    position = state.index_of(state.highlight)
    old_todo = state.lines[position].todo
    for line in new_state.lines:
        if _same_line(old_todo, line.todo):
            return highlight(new_state, line.id)
    return highlight(new_state, _id_at(new_state, position))


def validate(state: State) -> str | None:
    """Return a warning if git would refuse the todo, otherwise None."""
    if not state.lines:
        return "The list is empty, so git would stop with 'Nothing to do'"
    for line in reversed(state.lines):
        match line.todo:
            case CommitLine(action=Action.DROP):
                continue
            case CommitLine(action=action) if action is Action.SQUASH or action.is_fixup:
                return f"The oldest commit can't be {action.value}: there is no older commit to fold into"
            case _:
                return None
    return None


class History:
    """Historical state of the app"""

    def __init__(self, state: State) -> None:
        self._current = state
        self._undo: list[State] = []
        self._redo: list[State] = []

    @property
    def current(self) -> State:
        return self._current

    def apply(self, state: State) -> None:
        """Make state the current one"""
        if state.to_todo() != self._current.to_todo():
            self._undo.append(self._current)
            self._redo.clear()
        self._current = state

    def undo(self) -> None:
        """Undo last non-visual change"""
        if self._undo:
            self._redo.append(self._current)
            self._current = self._undo.pop()

    def redo(self) -> None:
        """Redo last undone change"""
        if self._redo:
            self._undo.append(self._current)
            self._current = self._redo.pop()
