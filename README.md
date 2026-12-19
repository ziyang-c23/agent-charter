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

Read-only consumers use `charter next --export --json`. Select
`--only ledger` or `--only runtime` and pass `--no-orca` for local observations.
The `charter.export.v1` envelope carries scopes, per-scope status, warnings,
alerts, timing and a summary. Missing measurements remain unavailable.

For existing ledgers run `python3 scripts/upgrade_ledger.py ROOT` offline.
Supply one or more roots. Back up each ledger before adding `--apply`.
The tool preserves mismatched historical evidence for investigation. By default,
R10 and the upgrade require notification evidence for all closed runs. If a
workspace adopted notification tracking later, set `notify_since` in its
`[check]` table to the first tracked day (a quoted YYYY-MM-DD). Closures
strictly before that day may lack evidence. Existing evidence is still checked.
New closes always require evidence. The upgrade never creates receipts or
exemptions. A failed check stops the upgrade without sending notifications.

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
bin/charter setup install --check
bin/charter setup install
```

The installer links the launcher under `~/.local/bin` and sets up agent skills
and global instructions. Use `--no-global-rules` to leave global rules alone.
Use `--targets` to select hosts. Add `~/.local/bin` to your shell path.

## Quick start

Set `PROJECT` to the absolute path of a disposable Git checkout you own.
Initialization generates the entire `AGENTS.md` and backs up manual content.
Run these three commands from the Agent Charter source directory.

```sh
bin/charter setup init --root "$PROJECT"
bin/charter team add dev --name Dev --role builder --root "$PROJECT"
bin/charter next --root "$PROJECT"
```

The project now has a `.charter/` ledger. With the CLI on your path, change
to the project directory to record a first task and read the board.

```sh
charter task start 42 --owner dev --title "Check the setup"
charter task log 42 --bot dev "Verified the generated instructions"
charter next --board --json
```

Keep the primary checkout available while working in linked worktrees.
They share its ledger. Rendering targets the checkout you are editing.

## Command guide

| Entry | Actions |
| --- | --- |
| `charter next` | Choose an action or read context with `--brief`, `--board` or `--stale` |
| `charter task` | Start, sync, show, hand off, log, verify, review, schedule and close |
| `charter decide` | Add, search, list and harvest decisions |
| `charter git` | Check, commit, merge, install hooks and diagnose repositories |
| `charter check` | Audit rules, run the watchdog or check hygiene |
| `charter team` | Maintain members, roles and runtime mappings |
| `charter setup` | Initialize, install, render, diagnose and read docs |


Use the seven command groups above. For a new code task use
`charter task start 43 --kind code --owner dev --title "Check imports"`.
Inspect committed verification commands before running `charter task verify 43`
in a clean feature checkout. An independent reviewer records the verdict
against the full commit, subrepository and artifact fingerprints.
Use `charter next --brief --item 43` for path-related decisions and
`charter check --hygiene` for local policy violations.
See the [skill guide](skill/agent-charter/SKILL.md) for handoffs.

## Configuration

- Start with the [user settings](examples/config.example.toml) in
  `~/.config/agent-charter/config.toml`. Set `CHARTER_CONFIG` to select another file.
- A tracked [project policy](examples/repo.example.toml) in `charter.repo.toml`
  controls generated instructions. Edit the policy and run `charter setup render`.
- For an upstream checkout use `charter setup init --exclude`. Local `.charter/repo.toml`
  can add checks. Set `managed = true` under `[render]` to manage instructions.
  Shared instructions take precedence.
- A trusted [hub configuration](examples/hub.example.toml) can share policy.
  Resolve includes relative to the file that declares them.

Read the [architecture notes](docs/architecture.md) for precedence, locking,
historical checks and recovery after an uncertain notification.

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
uv build --offline --wheel
python3 -m unittest discover -s tests
gitleaks dir --redact .
```

## Security and contributions

Keep credentials out of the ledger. Review trusted configuration before
enabling commands, Orca, probes or notifications. Sending messages, publishing
and running paid operations require explicit authorization.

See the [security policy](SECURITY.md), [contribution guide](CONTRIBUTING.md)
and [MIT license](LICENSE).
