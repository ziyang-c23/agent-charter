# Architecture

## Dependency direction

Seven domains share one parser. The read-only export exposes task and audit facts.
Schedule updates live under `charter task schedule`. Host clients remain external.

The control plane has four layers. Each may only depend on layers below it. Optional adapters implement the item source and notifier protocols at the application boundary.

| Layer | Responsibilities |
| --- | --- |
| CLI | Argument selection, composition, redacted diagnostics and exit codes |
| Engine | Task operations, merge, routing, decisions, audits and bootstrap |
| Store | Checked ledger records, repository and user configuration, filesystem and Git operations |
| Core | Domain values, state transitions, fingerprints, role capabilities and redaction |

The AST tests cover nested and relative imports, file writes, domain I/O and organization-specific literals. The ledger codec converts unchecked frontmatter to checked V2 records. The read-only auditor can retain malformed input to report R1 and W4 failures. A missing schema version uses the current layout. A writer holds a root directory lock across changes, replaces each file atomically and restores previous contents on exceptions. These files do not form a crash-atomic database. An interrupted write may require reconciliation. The board is derived from the ledger. Equal bytes leave its inode untouched. R5 tolerates line endings, a producer name and predictable heartbeat aging while still checking row contents.

## Configuration and capabilities

Configuration precedence runs from built-ins through repository policy, `.charter/config.toml`, the user config (`CHARTER_CONFIG` or `~/.config/agent-charter/config.toml`) and command options. Includes are relative to the including file. Only trusted user configuration may specify notification drivers, probes and additional global rules.

For example, a repository can declare the following policy in `charter.repo.toml`.

```toml
[verify]
commands = ["python3 -m unittest discover -s tests", "charter check --hygiene"]

[invariants]
import_boundaries = [{paths = ["src/domain/**"], forbid = ["app.drivers"]}]
forbid_patterns = [{glob = "src/**", pattern = "retired_identifier"}]
check_doc_links = true

[roles.builder]
writable_paths = ["src/**", "tests/**"]

[roles.observer]
members = ["observer-one"]
can_review_code = false
review_only_paths = ["policies/*.md"]

[policy.kind.research]
min_model_families = 3
```

A role matches a roster role name, a configured label glob or an explicit member ID. A restricted reviewer needs an override reason and a Git diff confined to the configured paths. Built-in labels and localized rendering resources live in [defaults.toml](../examples/defaults.toml). Render targets the working checkout. Check reads the primary ledger and verifies W6 instructions in the linked checkout. For upstream projects use `init --exclude` to keep instructions and configuration local.

Review compares each source to its common ancestor with main. Reviewer path limits apply to both verdicts. Approval also checks author write permissions. A reviewer may reject an out-of-scope edit before the author has a commit. In that case, reviewer path limits apply to finding locations. Renames include both paths. Import checks walk the Python AST including nested and relative imports. Patterns are line-based regular expressions. Markdown checks resolve local links and heading fragments. `charter check --hygiene` reads tracked and nonignored files. Git checks read the index or the range tip.

## Evidence and history

`charter task verify 42` runs trusted shell commands from the HEAD policy in sequence. The original top-level verify array is also accepted. Each run uses a fresh temporary directory under `$HOME/tmp` and inherits the caller's permissions. Inspect commands first. Cleanliness and HEAD are checked before execution, between commands and before writing. A failed check emits command results without issuing a receipt.

Successful runs append a receipt to the primary ledger. It stores command and combined output hashes, exit codes and elapsed milliseconds. HMAC-SHA256 binds the task, workspace, source and results to a private local key. This detects ledger edits within a trusted account. Anyone with access to the key or arbitrary shell execution has the same authority as the operator. After moving the workspace or losing the key, verify and review again.

All reviewed commits with committed checks require the receipt on approval, merge and close. An explicit `--verify-exempt` reason is recorded. Verify independent repositories with `charter task verify 42 --checkout PATH` once per configured checkout. Supply findings with `--finding 'S1:src/file.py:defect:restore the check'` or a JSON array of objects with severity, location, kind and remedy. Any defect, boundary violation or S0/S1 finding blocks approval. Rejection requires at least one such finding. Passing S3 suggestions become follow-ups.

`charter decide add` accepts repeated `--paths` globs. `charter git commit` attaches task and decision trailers. Two-parent merges add task, reviewer and model trailers. Fast-forwards preserve the source object. `charter decide harvest` reads HEAD history. The brief compares main and HEAD from their common ancestor, surfaces matching invariants and ranks declared or historical path matches ahead of other BM25 results.

## Review and delivery

V1 retains the active, in-review, blocked and closed wire states. The task machine derives approval from a pass bound to the author and source evidence. A change to the author or a live reviewed source branch requires fresh review. Merge and close compare full 40-digit hexadecimal commit IDs and 64-digit artifact digests. A merge lock serializes local promotion. The approved source, a two-parent merge commit and its resulting tree are separate facts. A preview reports these under `integration`.

A dry run never grants permission. Legacy `ok` and `preflightOk` describe the absence of failing checks. `pending` lists missing inputs. `readyToClose` also requires completed inputs. `readyExceptNotify` requires that only notification remains. A real close checks the gates again under the writer lock.

New notification reservations live under `~/.local/state/agent-charter/close/<sha256-of-resolved-root>/<number>.receipt`. A flat historical marker is read-only and requires reconciliation because its repository is unknown. An empty reservation also requires reconciliation. Supply an established receipt with `--notify-receipt` to finish without sending again. If external completion fails after local closure, reconcile the external item separately.

## Audit behavior

W1 wakes the coordinator for current waits by other members. Resolved transitions in the last 24 hours at or after an explicit cutoff fail W1 during checks. Earlier transitions remain informational. A directory scan reads global events and runs configured probes once. W6 checks instructions, memory budgets and local references.

Use `--kind research` and repeated `--research-model` at creation to supply W2 evidence. The check counts explicit model versions including the author and reviewer. W3 checks code fingerprints or `kind` set to `code`, reviewer capability and explicit `retested_by` IDs. Free text cannot establish either fact. New blocks record `reason_kind` and `reason_detail`. Legacy automatic blocks fall back to the recorded remote status.

W4 compares the complete reviewed and delivered sets. The optional `check.cutover_date` accepts a calendar date or ISO seconds with an offset. W2–W4 use calendar days. A historical finding is informational only if closure and completion both precede the boundary. Without a cutover, W4 checks all deliveries. R10 uses the independent `check.notify_since` policy. R6 permits missing retired repositories only for matching historical deliveries explicitly listed in `check.retired_subrepos`. Merge and close always enforce current rules.
