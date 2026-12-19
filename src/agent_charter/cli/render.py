"""Human-readable ledger reports."""


def print_rule(rule, result):
    fields = []
    if "model_coverage" in result:
        fields = [f"roster_status={result['roster_status']}", f"model_coverage={result['model_coverage']}",
                  "model_checked=" + ",".join(result["model_checked"]),
                  "model_skipped=" + ",".join(result["model_skipped"])]
    print(result["status"], rule, *fields, *result["details"])
    if "remediation" in result:
        step = result["remediation"]
        print(f"  [{step['tier']}] {step['command']}")
    if result.get("warnings"):
        print("WARN", rule, *result["warnings"])


def print_report(report):
    if "checks" in report:
        for rule, result in report["checks"].items():
            print_rule(rule, result)
    elif not report["stale"]:
        print(f"OK: no stale runs (>= {report['threshold_minutes']}m)")
    else:
        for r in report["stale"]:
            print(*filter(None, (r["item"], r["status"], r["owner"], r["reviewer"],
                                 f"{r['idle_minutes']}m", r["updated_at"], r["branch"], r["source"],
                                 (r.get("liveness") or {}).get("state"))))
    for row in report.get("autoBlocked", []):
        print(row["item"], "auto-blocked", row["reason"], row["updated_at"])


def print_priors(report):
    if not report["results"]:
        print("No matching decisions.")
    for row in report["results"]:
        tags = ",".join(row["tags"])
        label = f"{row['date']} | {row['repo']}/{row['slug']}" + (f" | {tags}" if tags else "")
        suffix = f" [superseded by {','.join(row['superseded_by'])}]" if row["superseded_by"] else ""
        title = " ".join(row["title"].splitlines())
        print(f"- [{label}] {title}{suffix} (score {row['score']:.2f})")
        for key in ("lesson" if row["lesson"] else "conclusion", "why"):
            print(f"  - {key}:", " ".join(row[key].splitlines()))
        print(f"  - source: {row['repo']}/.charter/{row['path']}")


def print_brief(report, workspace):
    print(f"# Brief: {workspace}")
    if report["item"]:
        print("## Item")
        for key, value in report["item"].items():
            if value:
                print(f"- {key}: {value}")
    print("## Workspace State")
    for key, value in report["workspace"].items():
        print(f"- {key}:", (", ".join(value) or "none") if isinstance(value, list) else value)
    print("## Review candidates")
    for family, names in report["roster"].items():
        print(f"- {family}: " + ", ".join(names))
    if report["item_readiness"]:
        print("## Readiness")
        for key, value in report["item_readiness"].items():
            print(f"- {key}:", (", ".join(value) or "none") if isinstance(value, list) else value)
    for rule in report.get("invariants", []):
        print(f"- {rule['rule']} ({', '.join(rule['paths'])}) {rule['value']}")
    print("## Relevant Prior Decisions")
    print_priors(report["priors"])


class SafeErrors:
    """Redact whole lines without delaying progress from long-running commands."""

    def __init__(self, stream):
        self.stream = stream
        self.pending = ""

    def write(self, text):
        self.pending += text
        if text.endswith("\n"):
            self.flush()
        return len(text)

    def flush(self):
        from agent_charter.core.redact import redact_text
        if self.pending:
            self.stream.write(redact_text(self.pending))
            self.pending = ""
        self.stream.flush()
