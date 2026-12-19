import ast
import unittest
from pathlib import Path

from agent_charter.engine import gates
from agent_charter.core import rules
from agent_charter.engine import task as runs


class DependencyTest(unittest.TestCase):
    def test_rule_ownership_and_import_direction(self):
        for name in ("model_family", "validate", "subrepos", "resources", "review_problem",
                     "last_activity", "notification", "cross_family", "assignee"):
            self.assertTrue(hasattr(rules, name))
            self.assertFalse(hasattr(runs, name))
        order = ["core/rules", "store/ledger", "store/members", "engine/gates", "engine/task"]
        for i, module in enumerate(order):
            tree = ast.parse((Path(gates.__file__).parents[1] / (module + ".py")).read_text())
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom):
                    deps = [node.module] if node.module else [a.name for a in node.names]
                    self.assertFalse({Path(n).name for n in order[i:]}.intersection(deps))
