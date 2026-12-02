#!/usr/bin/env python3
"""Security gate: applies security/policy.yml to the normalised scanner findings.

    python3 security/gate.py reports/ \
        [--policy security/policy.yml] [--exceptions security/exceptions.yml] \
        [--markdown gate-report.md] [--json gate-result.json] [--metrics security.prom] \
        [--today YYYY-MM-DD]

Exit code: 0 = pass, 1 = blocked, 2 = configuration error.

For every finding the gate computes a decision (block / warn / report) from its
category and severity, then lets an *active* exception (owned, justified, not
expired) downgrade a block to "accepted". Missing reports block: a scanner that
did not run must not look like a clean result.
"""
from __future__ import annotations

import argparse
import fnmatch
import json
import sys
from dataclasses import asdict, dataclass, field
from datetime import date, timedelta
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from security.findings import SEVERITIES, Finding, collect  # noqa: E402

DECISIONS = ("block", "block_if_fixable", "warn", "report")
REQUIRED_EXC_FIELDS = ("id", "match", "reason", "owner", "created", "expires")


@dataclass
class Exception_:
    id: str
    match: str
    reason: str
    owner: str
    created: date
    expires: date
    problems: list[str] = field(default_factory=list)
    used: int = 0

    def active(self, today: date) -> bool:
        return not self.problems and self.created <= today <= self.expires


@dataclass
class Result:
    finding: Finding
    decision: str                 # block | warn | report | accepted
    exception_id: str | None = None


# --------------------------------------------------------------------------- config
def load_policy(path: Path) -> dict:
    policy = yaml.safe_load(path.read_text())
    for cat, rules in policy.get("categories", {}).items():
        for sev, decision in rules.items():
            if sev not in SEVERITIES or decision not in DECISIONS:
                raise ValueError(f"policy: invalid rule {cat}.{sev} = {decision}")
    return policy


def _to_date(value) -> date:
    return value if isinstance(value, date) else date.fromisoformat(str(value))


def load_exceptions(path: Path, max_days: int) -> list[Exception_]:
    if not path.exists():
        return []
    raw = (yaml.safe_load(path.read_text()) or {}).get("exceptions") or []
    out = []
    for i, e in enumerate(raw):
        problems = [f"missing '{f}'" for f in REQUIRED_EXC_FIELDS if not e.get(f)]
        try:
            created, expires = _to_date(e.get("created")), _to_date(e.get("expires"))
        except (TypeError, ValueError):
            created = expires = date.min
            problems.append("invalid date (use YYYY-MM-DD)")
        if not problems and expires - created > timedelta(days=max_days):
            problems.append(f"validity longer than {max_days} days")
        if not problems and expires < created:
            problems.append("expires before it was created")
        out.append(Exception_(str(e.get("id", f"#{i + 1}")), str(e.get("match", "")),
                              str(e.get("reason", "")), str(e.get("owner", "")),
                              created, expires, problems))
    return out


# --------------------------------------------------------------------------- decision
def decide(finding: Finding, policy: dict) -> str:
    rule = policy["categories"].get(finding.category, {}).get(finding.severity, "warn")
    if rule == "block_if_fixable":
        return "block" if finding.fix_available else "warn"
    return rule


def evaluate(findings: list[Finding], policy: dict, exceptions: list[Exception_],
             today: date) -> list[Result]:
    results = []
    for f in findings:
        decision, exc_id = decide(f, policy), None
        if decision == "block":
            for e in exceptions:
                if e.active(today) and fnmatch.fnmatch(f.key, e.match):
                    decision, exc_id = "accepted", e.id
                    e.used += 1
                    break
        results.append(Result(f, decision, exc_id))
    return results


# --------------------------------------------------------------------------- outputs
def markdown(results, status, exceptions, required, today, passed) -> str:
    blocked = [r for r in results if r.decision == "block"]
    accepted = [r for r in results if r.decision == "accepted"]
    warned = [r for r in results if r.decision == "warn"]
    missing = [n for n in required if status.get(n) != "ok"]
    head = "✅ **PASSED**" if passed else "❌ **BLOCKED**"
    lines = [f"## 🚦 Security gate: {head}", "",
             f"| Blocking | Accepted (exceptions) | Warnings | Report only | Missing reports |",
             "|---:|---:|---:|---:|---:|",
             f"| **{len(blocked)}** | {len(accepted)} | {len(warned)} | "
             f"{sum(r.decision == 'report' for r in results)} | {len(missing)} |", ""]
    if missing:
        lines += [f"❌ Required reports missing or unreadable: `{'`, `'.join(missing)}`. "
                  "A scanner that did not run counts as a failure.", ""]
    if blocked:
        lines += ["### ❌ Blocking findings (fix them, or add a justified entry to "
                  "`security/exceptions.yml`)", "",
                  "| Severity | Category | Tool | Rule | Location | Fix available |",
                  "|---|---|---|---|---|---|"]
        lines += [f"| {r.finding.severity} | {r.finding.category} | {r.finding.tool} | "
                  f"`{r.finding.rule}` | `{r.finding.location}` | "
                  f"{'yes' if r.finding.fix_available else 'no'} |"
                  for r in sorted(blocked, key=lambda r: SEVERITIES.index(r.finding.severity))[:50]]
        lines.append("")
    if accepted:
        lines += ["### 🟡 Accepted risks", "", "| Exception | Finding |", "|---|---|"]
        lines += [f"| {r.exception_id} | `{r.finding.key}` |" for r in accepted[:50]]
        lines.append("")
    if warned:
        by = {}
        for r in warned:
            by.setdefault((r.finding.tool, r.finding.severity), 0)
            by[(r.finding.tool, r.finding.severity)] += 1
        lines += ["### ⚠️ Warnings (not blocking)", "",
                  ", ".join(f"{t} {s.lower()}: {n}" for (t, s), n in sorted(by.items())), ""]
    # An exception can only be "stale" in a stage that ran its tool: a ZAP exception
    # is not evaluated by the CI gate (no zap.json there), only by the DAST gate.
    def evaluated(e):
        return status.get(e.match.split(":", 1)[0] + ".json") == "ok"
    issues = [e for e in exceptions
              if e.problems or e.expires < today or (e.used == 0 and evaluated(e))]
    if issues:
        lines += ["### 🗂️ Exception register", "", "| Exception | Status |", "|---|---|"]
        for e in issues:
            st = ("invalid: " + "; ".join(e.problems)) if e.problems else \
                 (f"expired on {e.expires}, no longer applied" if e.expires < today else
                  "matches no current finding (stale: remove it)")
            lines.append(f"| {e.id} | {st} |")
        lines.append("")
    lines.append(f"<sub>Policy: `security/policy.yml` · evaluated {today}</sub>")
    return "\n".join(lines) + "\n"


def prometheus_metrics(results, exceptions, passed, today) -> str:
    """Text exposition for the Pushgateway (Grafana 'Security posture' dashboard)."""
    out = ["# HELP webmail_security_findings Findings of the last pipeline run",
           "# TYPE webmail_security_findings gauge"]
    counts = {}
    for r in results:
        k = (r.finding.tool, r.finding.category, r.finding.severity, r.decision)
        counts[k] = counts.get(k, 0) + 1
    for (tool, cat, sev, dec), n in sorted(counts.items()):
        out.append(f'webmail_security_findings{{tool="{tool}",category="{cat}",'
                   f'severity="{sev}",decision="{dec}"}} {n}')
    out += ["# HELP webmail_security_gate_passed 1 if the last security gate passed",
            "# TYPE webmail_security_gate_passed gauge",
            f"webmail_security_gate_passed {1 if passed else 0}",
            "# HELP webmail_security_exceptions_active Active risk-acceptance exceptions",
            "# TYPE webmail_security_exceptions_active gauge",
            f"webmail_security_exceptions_active {sum(e.active(today) for e in exceptions)}",
            "# HELP webmail_security_exception_days_left Days before each exception expires",
            "# TYPE webmail_security_exception_days_left gauge"]
    out += [f'webmail_security_exception_days_left{{id="{e.id}"}} {(e.expires - today).days}'
            for e in exceptions if not e.problems]
    return "\n".join(out) + "\n"


# --------------------------------------------------------------------------- main
def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Security gate")
    ap.add_argument("reports_dir", type=Path)
    ap.add_argument("--policy", type=Path, default=Path("security/policy.yml"))
    ap.add_argument("--exceptions", type=Path)
    ap.add_argument("--markdown", type=Path)
    ap.add_argument("--json", type=Path)
    ap.add_argument("--metrics", type=Path)
    ap.add_argument("--today", type=date.fromisoformat, default=date.today())
    ap.add_argument("--require", help="comma-separated reports required for THIS stage "
                    "(overrides policy.required_reports), e.g. --require zap.json for DAST")
    args = ap.parse_args(argv)

    try:
        policy = load_policy(args.policy)
    except (OSError, ValueError, yaml.YAMLError) as exc:
        print(f"::error::Cannot load policy: {exc}")
        return 2
    exc_cfg = policy.get("exceptions", {})
    exc_path = args.exceptions or Path(exc_cfg.get("file", "security/exceptions.yml"))
    exceptions = load_exceptions(exc_path, int(exc_cfg.get("max_validity_days", 90)))

    findings, status = collect(args.reports_dir)
    results = evaluate(findings, policy, exceptions, args.today)
    required = ([r.strip() for r in args.require.split(",") if r.strip()] if args.require
                else policy.get("required_reports", []))
    missing = [n for n in required if status.get(n) != "ok"]
    passed = not missing and not any(r.decision == "block" for r in results)

    md = markdown(results, status, exceptions, required, args.today, passed)
    print(md)
    if args.markdown:
        args.markdown.write_text(md)
    if args.json:
        args.json.write_text(json.dumps({
            "passed": passed, "evaluated": str(args.today), "missing_reports": missing,
            "results": [asdict(r.finding) | {"key": r.finding.key, "decision": r.decision,
                                             "exception": r.exception_id} for r in results],
        }, indent=2))
    if args.metrics:
        args.metrics.write_text(prometheus_metrics(results, exceptions, passed, args.today))
    for e in exceptions:
        if e.problems:
            print(f"::warning::Exception {e.id} ignored: {'; '.join(e.problems)}")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
