# volucra-rebase-tui

A terminal sequence editor for `git rebase -i`.

## Requirements

- Python 3.13 or newer
- Linux or macOS. On macOS, Python uses macOS's own ncurses, which lacks parts of the mouse support, so the
  tool runs without the mouse there.

## Installation

Install the tool from PyPI, for example with uv, and make it git's sequence editor:

```bash
uv tool install volucra-rebase-tui
```

```bash
git config --global sequence.editor volucra-rebase-tui
```

## Development

This repo houses custom hooks, enable them with

```bash
git config core.hooksPath hooks
```
