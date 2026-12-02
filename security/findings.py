#!/usr/bin/env python3
"""Normalise the reports of every security scanner into one list of findings.

Each tool speaks its own JSON dialect; this module maps them all to the same
`Finding` (tool, category, rule, severity, title, location, fix_available) with
one severity scale: CRITICAL > HIGH > MEDIUM > LOW > INFO.

Used by:
  * the CI summary (this file, run as a script)   -> Markdown table per tool/severity
  * the security gate (Step 6, security/gate.py)  -> policy decisions

    python3 security/findings.py reports/            # Markdown summary
    python3 security/findings.py reports/ --json     # normalised findings as JSON
"""
from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

SEVERITIES = ["CRITICAL", "HIGH", "MEDIUM", "LOW", "INFO"]


@dataclass(frozen=True)
class Finding:
    tool: str
    category: str          # sast | sca | secrets | image | misconfig | dast
    rule: str              # rule / CVE / check id
    severity: str          # one of SEVERITIES
    title: str
    location: str          # file:line, package@version, URL...
    fix_available: bool = False

    @property
    def key(self) -> str:
        """Stable identifier used for risk-acceptance exceptions (Step 6)."""
        return f"{self.tool}:{self.rule}:{self.location}"


def _sev(value: str | None, default: str = "MEDIUM") -> str:
    v = (value or "").upper()
    aliases = {"ERROR": "HIGH", "WARNING": "MEDIUM", "WARN": "MEDIUM", "NOTE": "LOW",
               "INFORMATIONAL": "INFO", "UNKNOWN": default, "MODERATE": "MEDIUM"}
    v = aliases.get(v, v)
    return v if v in SEVERITIES else default


def _load(path: Path):
    try:
        return json.loads(path.read_text() or "null")
    except (OSError, json.JSONDecodeError):
        return None


# --------------------------------------------------------------------------- parsers
def parse_semgrep(data) -> list[Finding]:
    out = []
    for r in (data or {}).get("results", []):
        extra = r.get("extra", {})
        meta = extra.get("metadata", {})
        sev = _sev(extra.get("severity"))
        # ERROR + HIGH confidence + HIGH impact (community rules) -> CRITICAL
        if sev == "HIGH" and str(meta.get("impact", "")).upper() == "HIGH" \
                and str(meta.get("confidence", "")).upper() == "HIGH":
            sev = "CRITICAL"
        out.append(Finding("semgrep", "sast", r.get("check_id", "?").split(".")[-1], sev,
                           extra.get("message", "").strip().split("\n")[0][:200],
                           f"{r.get('path')}:{r.get('start', {}).get('line')}"))
    return out


def parse_bandit(data) -> list[Finding]:
    return [Finding("bandit", "sast", r.get("test_id", "?"), _sev(r.get("issue_severity")),
                    r.get("issue_text", ""), f"{r.get('filename')}:{r.get('line_number')}")
            for r in (data or {}).get("results", [])]


def parse_pip_audit(data) -> list[Finding]:
    # pip-audit gives no severity: treated as HIGH (conservative); Trivy fs scans the
    # same requirements WITH CVSS severities, so the two tools cross-check each other.
    out = []
    for dep in (data or {}).get("dependencies", []):
        for v in dep.get("vulns", []):
            out.append(Finding("pip-audit", "sca", v.get("id", "?"), "HIGH",
                               (v.get("description") or "")[:200],
                               f"{dep.get('name')}@{dep.get('version')}",
                               bool(v.get("fix_versions"))))
    return out


def parse_trivy(data, tool: str = "trivy-fs") -> list[Finding]:
    out = []
    vuln_category = "image" if tool == "trivy-image" else "sca"
    for res in (data or {}).get("Results", []) or []:
        target = res.get("Target", "")
        for v in res.get("Vulnerabilities") or []:
            out.append(Finding(tool, vuln_category, v.get("VulnerabilityID", "?"),
                               _sev(v.get("Severity")),
                               (v.get("Title") or v.get("Description") or "")[:200],
                               f"{v.get('PkgName')}@{v.get('InstalledVersion')} ({target})",
                               bool(v.get("FixedVersion"))))
        for m in res.get("Misconfigurations") or []:
            if m.get("Status", "FAIL") != "FAIL":
                continue
            out.append(Finding(tool, "misconfig", m.get("ID", "?"), _sev(m.get("Severity")),
                               m.get("Title", ""), target, True))
        for s in res.get("Secrets") or []:
            out.append(Finding(tool, "secrets", s.get("RuleID", "?"), "CRITICAL",
                               s.get("Title", ""), f"{target}:{s.get('StartLine')}"))
    return out


def parse_gitleaks(data) -> list[Finding]:
    # Any leaked secret is CRITICAL: it must be revoked, not just deleted.
    return [Finding("gitleaks", "secrets", r.get("RuleID", "?"), "CRITICAL",
                    r.get("Description", ""),
                    f"{r.get('File')}:{r.get('StartLine')} (commit {str(r.get('Commit', ''))[:8]})")
            for r in (data or [])]


def parse_zap(data) -> list[Finding]:
    """OWASP ZAP traditional JSON report (-J). One finding per alert type and site."""
    risk = {"3": "HIGH", "2": "MEDIUM", "1": "LOW", "0": "INFO"}
    out = []
    for site in (data or {}).get("site", []) or []:
        for a in site.get("alerts", []) or []:
            inst = a.get("instances") or [{}]
            first = inst[0].get("uri", site.get("@name", ""))
            more = f" (+{len(inst) - 1} more)" if len(inst) > 1 else ""
            out.append(Finding("zap", "dast", f"{a.get('pluginid', '?')}", risk.get(str(a.get("riskcode")), "INFO"),
                               a.get("alert") or a.get("name", ""), f"{first}{more}", True))
    return out


# report file name -> parser
PARSERS = {
    "semgrep.json": parse_semgrep,
    "bandit.json": parse_bandit,
    "pip-audit.json": parse_pip_audit,
    "trivy-fs.json": lambda d: parse_trivy(d, "trivy-fs"),
    "trivy-image.json": lambda d: parse_trivy(d, "trivy-image"),
    "gitleaks.json": parse_gitleaks,
    "zap.json": parse_zap,
}


def collect(reports_dir: Path) -> tuple[list[Finding], dict[str, str]]:
    """Returns (findings, status per expected report: ok | missing | unreadable)."""
    findings, status = [], {}
    for name, parser in PARSERS.items():
        matches = sorted(reports_dir.rglob(name))
        if not matches:
            status[name] = "missing"
            continue
        data = _load(matches[0])
        if data is None and matches[0].stat().st_size > 0:
            status[name] = "unreadable"
            continue
        findings += parser(data)
        status[name] = "ok"
    # Some tools report the same advisory twice (e.g. pip-audit via several sources)
    unique = {}
    for f in findings:
        unique.setdefault(f.key, f)
    return list(unique.values()), status


def markdown_summary(findings: list[Finding], status: dict[str, str]) -> str:
    tools = ["semgrep", "bandit", "pip-audit", "trivy-fs", "gitleaks", "trivy-image", "zap"]
    lines = ["## 🔐 Security scan summary", "",
             "| Tool | Category | " + " | ".join(s.title() for s in SEVERITIES) + " | Total |",
             "|---|---|" + "---:|" * (len(SEVERITIES) + 1)]
    report_of = {"semgrep": "semgrep.json", "bandit": "bandit.json", "pip-audit": "pip-audit.json",
                 "trivy-fs": "trivy-fs.json", "trivy-image": "trivy-image.json",
                 "gitleaks": "gitleaks.json", "zap": "zap.json"}
    for tool in tools:
        if status.get(report_of[tool]) != "ok":
            continue
        fs = [f for f in findings if f.tool == tool]
        cats = ", ".join(sorted({f.category for f in fs})) or "-"
        counts = [sum(f.severity == s for f in fs) for s in SEVERITIES]
        cells = [f"**{c}**" if c and s in ("CRITICAL", "HIGH") else str(c)
                 for c, s in zip(counts, SEVERITIES)]
        lines.append(f"| {tool} | {cats} | " + " | ".join(cells) + f" | {len(fs)} |")
    missing = [n for n, st in status.items() if st == "unreadable"]
    if missing:
        lines += ["", f"⚠️ Reports not available: {', '.join(missing)}"]
    top = sorted(findings, key=lambda f: SEVERITIES.index(f.severity))[:15]
    if top:
        lines += ["", "### Most severe findings", "",
                  "| Severity | Tool | Rule | Location | Fix? |", "|---|---|---|---|---|"]
        lines += [f"| {f.severity} | {f.tool} | `{f.rule}` | `{f.location}` | "
                  f"{'yes' if f.fix_available else '-'} |" for f in top]
    else:
        lines += ["", "✅ No findings."]
    return "\n".join(lines) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("reports_dir", type=Path)
    ap.add_argument("--json", action="store_true", help="print normalised findings as JSON")
    args = ap.parse_args()
    findings, status = collect(args.reports_dir)
    if args.json:
        print(json.dumps({"status": status, "findings": [asdict(f) | {"key": f.key}
                                                          for f in findings]}, indent=2))
    else:
        print(markdown_summary(findings, status))
    return 0


if __name__ == "__main__":
    sys.exit(main())
