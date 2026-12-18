import json
from agent_charter.foundation.paths import resource
from .rules import RULES


def show(args):
    skill = resource("skill/agent-charter")
    files = {
        str(path.relative_to(skill).with_suffix("")): path.read_text() for path in sorted(skill.rglob("*.md"))
    }
    if args.action == "show":
        matches = [text for name, text in files.items() if args.topic in name.split("/")]
        if not matches:
            raise ValueError("unknown topic")
        print("\n".join(matches))
    elif args.action == "export":
        print(json.dumps(dict(rules=RULES, documents=files), ensure_ascii=False))
    else:
        print(json.dumps(RULES) if args.json else "\n".join(k + " " + v for k, v in RULES.items()))
    return 0
