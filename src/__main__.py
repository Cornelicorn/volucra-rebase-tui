"""Start the tool from volucra-rebase-tui.pyz, which zipapp builds with src as its root"""

import sys

# The tool's modules use syntax that older versions can't parse, so this check comes before importing them
if sys.version_info < (3, 13):  # noqa: UP036 -- the archive runs with whatever python3 a server has
    version = f"{sys.version_info[0]}.{sys.version_info[1]}"
    sys.exit(f"volucra-rebase-tui needs Python 3.13 or newer, not Python {version}")

from volucra_rebase_tui.cli import main

# The exit status tells git whether to go on with the rebase. The __main__.py from zipapp --main drops it.
sys.exit(main())
