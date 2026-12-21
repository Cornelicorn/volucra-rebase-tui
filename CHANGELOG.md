# Changelog

## [Unreleased](https://github.com/Cornelicorn/volucra-rebase-tui/compare/v0.1.0...HEAD)

## [0.1.0](https://github.com/Cornelicorn/volucra-rebase-tui/releases/tag/v0.1.0) - 2026-12-21

### Added

- A sequence editor for `git rebase -i` in the terminal, set with `git config --global sequence.editor
  volucra-rebase-tui`. It shows the newest commit at the top, with author, date and the base commit.
- Reordering with the keyboard and by dragging with the mouse, also several selected lines at once. The mouse works
  on Linux, also over SSH and in tmux.
- Setting pick, reword, edit, squash, fixup and drop, and `fixup -C` and `fixup -c` with a prompt for the kept
  message.
- Inserting and editing `break`, `exec`, `label`, `reset`, `merge` and `update-ref` lines, and editing the whole list
  as text, in git's editor.
- Undo and redo, `git show` for the highlighted commit, and a help screen.
- `volucra-rebase-tui.pyz` on the release page, a single file for servers without uv.
