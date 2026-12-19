import json
import subprocess
from pathlib import Path


def send(config, item, summary):
    argv = config["command"]
    if not isinstance(argv, list) or not argv:
        raise ValueError("command array required")
    return subprocess.run(
        [str(Path(a).expanduser()) for a in argv],
        input=json.dumps(dict(item=item, summary=summary)),
        capture_output=True,
        check=True,
        timeout=30,
        text=True,
    ).stdout.strip()
