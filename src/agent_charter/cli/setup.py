"""Install, inspect, render, and watch."""

import json
from pathlib import Path
from agent_charter.engine.router import discover, single_root
from agent_charter.store.config import load
from agent_charter.store.ledger import checkout_at
from agent_charter.adapters.protocols import Offline


def utility(a, roots):
    from agent_charter.engine.bootstrap import render

    if a.cmd == "docs":
        from agent_charter.engine.audit.docs import show

        return show(a)
    if a.cmd == "install":
        from agent_charter.engine.bootstrap.install import install

        return install(a)
    if a.cmd == "doctor":
        from agent_charter.engine.bootstrap.doctor import doctor

        return doctor(single_root(roots), a.json)
    if a.scan_dir and roots:
        raise ValueError("choose --root or --scan-dir")
    if a.cmd == "watch":
        from agent_charter.engine.audit.watch import watch

        config, _ = load(single_root(roots[:1]))
        if not roots and not a.scan_dir:
            roots = [Path(p).expanduser() for p in config["repositories"]]

        def fail(path, exc):
            raise ValueError(str(exc))

        source = Offline()
        if config["runtime"]["provider"] == "orca":
            from agent_charter.adapters import sync as source
        if a.minutes is None:
            a.minutes = config["runtime"].get("monitoring", {}).get("watch_minutes", 30)
        result = watch(list(discover(roots, a.scan_dir, fail)), a.minutes, config, source)
        print(json.dumps(result, ensure_ascii=False))
        return int(result["reason"] == "noop")
    if a.cmd == "render" and not a.scan_dir:
        if len(roots) > 1:
            raise ValueError("render requires a single root")
        targets = [checkout_at(roots[0] if roots else None)]
    else:
        targets = [single_root(roots)]
    if a.scan_dir:
        targets = [
            p
            for p in [a.scan_dir, *sorted(a.scan_dir.iterdir())]
            if p.is_dir()
            and not p.is_symlink()
            and render.config_path(p).exists()
        ]
        if not targets:
            raise ValueError("no matching repositories")
    clean = True
    for root in targets:
        clean &= render.render(root, a.check, a.claude_md)
    return int(not clean)
