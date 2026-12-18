# Agent Charter

Agent Charter keeps a local Markdown record of who owns a task, what changed,
and which commit an independent reviewer approved. You can inspect the record
in an editor or use the CLI to check it before integrating a branch.

The core runs on Python 3.11 or later with no third-party Python dependencies.
Start with one Git checkout. Runtime integrations and notifications are optional.

| Component | Interface | In the Python wheel |
| --- | --- | --- |
| Core CLI | `charter`, Markdown ledger and Git checks | Yes |
| Agent guidance | Skill, policy references and Git hooks | Yes |
| Work Switch | macOS and iOS clients, web app and gateway | No |

The [optional clients](app/README.md) consume `charter.status.v1` snapshots.
The gateway reads status. The Mac client also invokes separate model commands
for account management. You can run the CLI without any client or server.

## Install

From a trusted source checkout on macOS or Linux, run the launcher directly.

```sh
bin/charter --version
bin/charter --help
```

Set `CHARTER_PYTHON` to an absolute interpreter path to pin Python.
Git protection also needs Git and gitleaks on your path.

For persistent links, keep the checkout in a stable location. Inspect the
proposed installation first. A nonzero check can indicate missing links.

```sh
bin/charter install --check
bin/charter install
```

The installer links the launcher under `~/.local/bin` and sets up agent skills
and global instructions. Use `--no-global-rules` to leave global rules alone.
Use `--targets` to select hosts. Add `~/.local/bin` to your shell path.

## Quick start

Set `PROJECT` to the absolute path of a disposable Git checkout you own.
Initialization generates the entire `AGENTS.md` and backs up manual content.
Run these three commands from the Agent Charter source directory.

```sh
bin/charter init --root "$PROJECT"
bin/charter team add dev --name Dev --role builder --root "$PROJECT"
bin/charter next --root "$PROJECT"
```

The project now has a `.charter/` ledger. With the CLI on your path, change
to the project directory to record a first task and read the board.

```sh
charter start 42 --owner dev --title "Check the setup"
charter log 42 --bot dev "Verified the generated instructions"
charter board --json
```

Keep the primary checkout available while working in linked worktrees.
They share its ledger. Rendering targets the checkout you are editing.

## Command guide

| Goal | Command | What to look for |
| --- | --- | --- |
| Resume work | `charter next` | Suggested actions and required authority |
| Read context | `charter brief --item item42` | Decisions and missing evidence |
| Inspect tasks | `charter board --json` | Owners and blockers |
| Check instructions | `charter render --check` | Drift from repository policy |
| Inspect a review | `charter review --help` | Author, reviewer and fingerprints |
| Check staged work | `charter git check` | Path violations and secrets |
| Audit the ledger | `charter check --json` | Errors and historical warnings |
| Read cached usage | `charter status --only quota --cached-only --json` | Availability and warnings |

Use the [skill guide](skill/agent-charter/SKILL.md) for handoffs and reviews.
A reviewer records their own verdict. Bind delivery to the same full commit,
subrepository commits and artifact digests used in review.

## Configuration

- Start with the [user settings](examples/config.example.toml) in
  `~/.config/agent-charter/config.toml`. Set `CHARTER_CONFIG` to select another file.
- A tracked [project policy](examples/repo.example.toml) in `charter.repo.toml`
  controls generated instructions. Edit the policy and run `charter render`.
- For an upstream checkout use `charter init --exclude`. Local `.charter/repo.toml`
  can add checks. Set `managed = true` under `[render]` to manage instructions.
  Shared instructions take precedence.
- A trusted [hub configuration](examples/hub.example.toml) can share policy.
  Resolve includes relative to the file that declares them.

Read the [architecture notes](docs/architecture.md) for precedence, locking,
historical checks and recovery after an uncertain notification.

## Repository map

| Path | Responsibility |
| --- | --- |
| `src/agent_charter/foundation/` | Shared paths, redaction and public contracts |
| `src/agent_charter/workflow/` | Ledger operations and Git checks |
| `src/agent_charter/bootstrap/` | Initialization, rendering and installation |
| `src/agent_charter/governance/` | Policy checks and guidance |
| `src/agent_charter/integrations/` | Optional runtime and notification adapters |
| `src/agent_charter/ops/` | Status, quota and model management |
| `bin/` and `hooks/` | Source launchers and Git hooks |
| `skill/` and `examples/` | Agent instructions and configuration samples |
| `app/` | Optional clients and gateway |
| `tests/` | Offline tests and contract fixtures |

## Verify locally

Run from the source root. For fast checks, inspect packaging, links and imports.

```sh
export TMPDIR="$HOME/tmp" PYTHONPATH="$PWD/src" PYTHONDONTWRITEBYTECODE=1
mkdir -p "$TMPDIR"
export CHARTER_BIN="$PWD/bin/charter"
python3 -m unittest discover -s tests -p test_oss_hygiene.py
python3 -m unittest discover -s tests -p test_contracts.py
```

For the full CI checks, keep those exports and provide uv and gitleaks.
The wheel build needs a cached build backend for offline use.

```sh
unset CHARTER_PYTHON
uv build --wheel
python3 -m unittest discover -s tests
(cd app/gateway && python3 -m unittest discover -s tests)
gitleaks dir --redact .
if [ "$(uname)" = Darwin ]; then bash app/macos/scripts/test.sh; fi
```

## Security and contributions

Keep credentials out of the ledger. Review trusted configuration before
enabling commands, Orca, probes or notifications. Sending messages, publishing
and running paid operations require explicit authorization.

See the [security policy](SECURITY.md), [contribution guide](CONTRIBUTING.md)
and [MIT license](LICENSE).
