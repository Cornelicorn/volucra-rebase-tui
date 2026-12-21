import runpy
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SOURCE = Path(__file__).resolve().parent.parent / "src"
MAIN = SOURCE / "__main__.py"


class ArchiveTest(unittest.TestCase):
    def test_runs_without_the_installed_package(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            archive = Path(directory) / "volucra-rebase-tui.pyz"
            build = [sys.executable, "-m", "zipapp", SOURCE, "--output", archive]
            subprocess.run(build, check=True, capture_output=True)
            # -I ignores PYTHONPATH and -S site-packages: only the standard library and the archive are left
            result = subprocess.run(
                [sys.executable, "-I", "-S", archive, "--help"], capture_output=True, text=True, check=False
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(result.stdout.startswith("usage: volucra-rebase-tui"), result.stdout)


class EntryPointTest(unittest.TestCase):
    def test_passes_the_exit_status_on(self) -> None:
        with (
            patch("volucra_rebase_tui.cli.main", return_value=1) as main,
            self.assertRaises(SystemExit) as raised,
        ):
            runpy.run_path(str(MAIN))
        main.assert_called_once_with()
        self.assertEqual(raised.exception.code, 1)

    def test_older_python_gets_a_message_instead_of_a_syntax_error(self) -> None:
        with (
            patch.object(sys, "version_info", (3, 12, 9, "final", 0)),
            patch("volucra_rebase_tui.cli.main") as main,
            self.assertRaises(SystemExit) as raised,
        ):
            runpy.run_path(str(MAIN))
        main.assert_not_called()
        self.assertEqual(
            raised.exception.code, "volucra-rebase-tui needs Python 3.13 or newer, not Python 3.12"
        )


if __name__ == "__main__":
    unittest.main()
