import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path
from unittest.mock import patch

from agent_charter.cli import main


class ModelTestCase(unittest.TestCase):
    def setUp(self):
        tmp = Path.home() / "tmp"
        tmp.mkdir(exist_ok=True)
        fixture = tempfile.TemporaryDirectory(dir=tmp)
        self.addCleanup(fixture.cleanup)
        self.home = Path(fixture.name)
        env = patch.dict(os.environ, HOME=fixture.name, TMPDIR=str(tmp), CHARTER_PLATFORM_ORIGIN="https://platform.invalid", clear=True)
        env.start()
        self.addCleanup(env.stop)
        self.secret = "opaque-" + "private" * 4
        self.email = "person" + "@example.org"
        self.cache = self.home / ".cache/agent-charter/models"

    def run_cli(self, *args, stdin="", code=0):
        out = io.StringIO()
        with patch("sys.stdin", io.StringIO(stdin)), redirect_stdout(out), redirect_stderr(out):
            result = main(["model", *args, "--json"])
        self.assertNotIn(self.secret, out.getvalue())
        self.assertNotIn(self.email, out.getvalue())
        self.assertEqual(result, code, out.getvalue())
        return json.loads(out.getvalue())
