import ast
import unittest
from pathlib import Path

from agent_charter.workflow.ledger import gates
from agent_charter.workflow.ledger import rules
from agent_charter.workflow.ledger import runs


class DependencyTest(unittest.TestCase):
    def test_rule_ownership_and_import_direction(self):
        for name in ("model_family", "validate", "subrepos", "resources", "review_problem",
                     "last_activity", "notification", "cross_family", "assignee"):
            self.assertTrue(hasattr(rules, name))
            self.assertFalse(hasattr(runs, name))
        order = ["store", "members", "rules", "gates", "runs"]
        for i, module in enumerate(order):
            tree = ast.parse(Path(gates.__file__).with_name(module + ".py").read_text())
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom):
                    deps = [node.module] if node.module else [a.name for a in node.names]
                    self.assertFalse(set(order[i:]).intersection(deps))

    def test_observation_boundary(self):
        root = Path(gates.__file__).parents[2]/'ops/status'
        for path in [*(root.parent / "quota").glob("*.py"), root/"status.py", root/"runtime.py", root/"view.py"]:
            source = path.read_text()
            for forbidden in ("credentials", "models.vault", "from .models", "CHARTER_BILLING_KEYS_FILE"):
                self.assertNotIn(forbidden, source)
