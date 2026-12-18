import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
if sys.argv[1:] == ["--version"]:
    from agent_charter import __version__
    print(__version__)
else:
    from agent_charter.cli import main
    raise SystemExit(main())
