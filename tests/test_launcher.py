from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from agent_charter import __version__
from agent_charter.core.timestamps import parse_timestamp as timestamp

BIN = Path(__file__).resolve().parents[1] / "bin"


class Launcher(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=Path.home() / "tmp")
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.env = dict(HOME=str(self.home), PATH="/usr/bin:/bin", TMPDIR=str(self.home),
                        CHARTER_PYTHON=sys.executable)

    def invoke(self, entry, *args):
        return subprocess.run([entry, *args], env=self.env, cwd=self.home,
                              capture_output=True, text=True, timeout=10)

    def test_install_and_launch(self):
        for _ in range(2):
            result = self.invoke(BIN / "install.sh")
            self.assertEqual(result.returncode, 0, result.stderr)
        link = self.home / ".local/bin/charter"
        self.assertEqual(link.resolve(), BIN / "charter")
        result = self.invoke(link, "--version")
        self.assertEqual(result.stdout.strip(), __version__)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_existing_installation_is_preserved(self):
        link = self.home / ".local/bin/charter"
        link.parent.mkdir(parents=True)
        link.write_text("old")
        self.assertEqual(self.invoke(BIN / "install.sh").returncode, 0)
        self.assertEqual(link.with_suffix(".bak").read_text(), "old")

    def test_default_homebrew_with_minimal_path(self):
        stable = Path("/opt/homebrew/opt/python@3.12/bin/python3.12")
        if not stable.exists():
            self.skipTest("Homebrew Python 3.12 not installed")
        del self.env["CHARTER_PYTHON"]
        result = self.invoke(BIN / "charter-python", "-I", "-c", "import sys; print(sys.executable)")
        self.assertEqual(Path(result.stdout.strip()).resolve(), stable.resolve())
        self.assertEqual(self.invoke(BIN / "charter", "--version").stdout.strip(), __version__)

    def test_explicit_interpreter_rejected_without_fallback(self):
        old = self.home / "old python"
        old.write_text("#!/bin/sh\necho False\n")
        old.chmod(0o700)
        for invalid in (str(old), "python3", str(self.home / "missing")):
            self.env["CHARTER_PYTHON"] = invalid
            result = self.invoke(BIN / "charter", "--version")
            self.assertEqual(result.returncode, 78)
            self.assertIn("Python 3.11+", result.stderr)
            self.assertEqual(result.stdout, "")

    def test_override_and_stdin(self):
        interpreter = self.home / "custom python"
        interpreter.write_text('#!/bin/sh\nexport CUSTOM_PYTHON="$0"\nexec "$REAL_PYTHON" "$@"\n')
        interpreter.chmod(0o700)
        self.env["REAL_PYTHON"] = sys.executable
        self.env["CHARTER_PYTHON"] = str(interpreter)
        result = subprocess.run([BIN / "charter-python", "-I", "-c",
                                 "import os; print(os.environ['CUSTOM_PYTHON']); print(input())"],
                                env=self.env, input="fixture\n", text=True, capture_output=True, timeout=10)
        self.assertEqual(result.stdout.splitlines(), [str(interpreter), "fixture"])

    def test_utc(self):
        self.assertEqual(timestamp("2026-01-01T00:00:00Z"), timestamp("2026-01-01T08:00:00+08:00"))
