"""Guard the package graph, including nested imports and package re-exports."""
import ast
from graphlib import TopologicalSorter
from importlib.util import resolve_name
import re
import subprocess
import sys
import unittest

from test_oss_hygiene import SOURCE, violations

ALLOWED = {
    "core": {"core"},
    "store": {"core", "store"},
    "engine": {"core", "store", "engine"},
    "adapters": {"core", "store", "engine", "adapters"},
    "cli": {"core", "store", "engine", "adapters", "cli"},
}
IO = {"os", "sys", "pathlib", "io", "socket", "subprocess", "shutil", "tempfile",
      "sqlite3", "requests", "http", "fcntl", "importlib", "ctypes", "builtins"}
WRITES = {"write_text", "write_bytes", "unlink", "mkdir", "symlink_to", "rename",
          "touch", "chmod", "rmdir", "write", "writelines", "copyfile", "copy2"}
FORBIDDEN = {"open", "print", "input", "system", "popen", "stat", "read_text",
             "read_bytes", "exists", "glob", "rglob", "iterdir", "exec", "eval", "__import__"}


def imports(node, package):
    if isinstance(node, ast.Import):
        yield from (entry.name for entry in node.names)
    if isinstance(node, ast.ImportFrom):
        base = resolve_name("." * node.level + (node.module or ""), package)
        yield from (base + "." + entry.name for entry in node.names)


def issues(layer, package, tree):
    for node in ast.walk(tree):
        for name in imports(node, package):
            if name.startswith("agent_charter."):
                target = name.split(".")[1]
                if target not in ALLOWED[layer] and target != "__version__":
                    yield node.lineno, name
                if package.startswith("agent_charter.engine.audit") and target == "engine" and ".bootstrap" in name:
                    yield node.lineno, name
            elif layer == "core" and name.split(".")[0] in IO:
                yield node.lineno, name
        if isinstance(node, ast.Call):
            call = node.func
            method = getattr(call, "attr", getattr(call, "id", ""))
            if layer == "core" and method in IO | FORBIDDEN | WRITES:
                yield node.lineno, method
            if layer == "engine" and (method in {"open", "exec", "__import__"}
                                      or isinstance(call, ast.Attribute) and method in WRITES):
                yield node.lineno, method
        if layer in {"core", "store", "engine"} and isinstance(node, ast.Constant) and isinstance(node.value, str):
            if (re.search(r"[\u3400-\u9fff]", node.value) or list(violations(node.value))
                    or "skill/agent-charter/references/" in node.value):
                yield node.lineno, "private identifier or UI text"


class Architecture(unittest.TestCase):
    def test_layers(self):
        graph = TopologicalSorter()
        modules = {str(path.relative_to(SOURCE.parent).with_suffix("")).replace("/", ".").removesuffix(".__init__"): path
                   for path in SOURCE.rglob("*.py") if path.parent != SOURCE}
        self.assertEqual(set(ALLOWED), {name.split(".")[1] for name in modules})
        for name, file in modules.items():
            layer = name.split(".")[1]
            package = name if file.name == "__init__.py" else name.rpartition(".")[0]
            tree = ast.parse(file.read_text())
            if name == "agent_charter.cli.inspect":
                self.assertNotIn("agent_charter.ops", ast.unparse(tree))
            errors = list(issues(layer, package, tree))
            self.assertEqual(errors, [], file)
            if layer in {"core", "store", "engine", "adapters"}:
                for node in ast.walk(tree):
                    for target in imports(node, package):
                        while target and target not in modules:
                            target = target.rpartition(".")[0]
                        if target and target != name:
                            graph.add(name, target)
        graph.prepare()

    def test_negative_controls(self):
        for layer, source in (("core", "from subprocess import run as r"),
                              ("core", "import os as x\nx.system('pwd')"),
                              ("core", "p.read_bytes()"),
                              ("core", "from .. import store"),
                              ("store", "from agent_charter import engine"),
                              ("engine", "def f():\n from ..ops import model"),
                              ("engine", "p.write_text('data')"),
                              ("adapters", "import agent_charter.cli as c"),
                              ("store", "title = '标题'")):
            self.assertTrue(list(issues(layer, "agent_charter." + layer, ast.parse(source))), source)

    def test_plain_cli_does_not_load_optional_drivers(self):
        subprocess.run([sys.executable, "-c", """
import sys
from agent_charter.cli import parser
parser().parse_args(["next", "--board", "--json"])
assert not any(m.startswith(("agent_charter.ops.", "agent_charter.adapters.orca",
                             "agent_charter.adapters.notify")) for m in sys.modules)
"""], check=True)
