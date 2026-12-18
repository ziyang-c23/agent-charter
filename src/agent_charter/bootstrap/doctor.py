import json
from agent_charter.foundation.config import load
from agent_charter.foundation.paths import resource
from agent_charter.workflow.git.doctor import inspect_repo, tools_status
from agent_charter.workflow.git.install import hooks_dir
from .install import plan, HOSTS, matches


def doctor(root, as_json):
    _, origins = load(root)
    missing = [str(dst) for dst, src in plan(HOSTS, True) if not matches(dst, src)]
    skill = resource("skill/agent-charter/SKILL.md")
    budget = len(skill.read_bytes()) <= 3500 and len(skill.read_text().splitlines()) <= 55
    repo = inspect_repo(root, hooks_dir()) if (root / ".git").exists() else {}
    tools = tools_status(set(repo.get("hosts", [])))
    ok = not missing and budget and all(t["ok"] for t in tools.values()) and repo.get("status", "OK") == "OK"
    print(
        json.dumps(
            dict(ok=ok, drift=missing, skillBudget=budget, origins=origins, git=repo, tools=tools),
            ensure_ascii=False,
            indent=None if as_json else 2,
        )
    )
    return int(not ok)
