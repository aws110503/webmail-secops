"""Unit tests for the security gate (security/gate.py)."""
import json
import textwrap
from datetime import date
from pathlib import Path

import pytest

from security import gate

POLICY = Path(__file__).resolve().parent.parent / "security" / "policy.yml"
TODAY = "2026-12-01"


def reports(tmp_path, image_vulns=(), semgrep=(), gitleaks=(), skip=()):
    """Writes a full, clean report set, then injects the given findings."""
    files = {
        "semgrep.json": {"results": [
            {"check_id": r, "path": "app/x.py", "start": {"line": 1},
             "extra": {"severity": s, "message": "m", "metadata": {}}} for r, s in semgrep]},
        "bandit.json": {"results": []},
        "pip-audit.json": {"dependencies": []},
        "trivy-fs.json": {"Results": []},
        "trivy-image.json": {"Results": [{"Target": "img", "Vulnerabilities": [
            {"VulnerabilityID": cve, "PkgName": "pkg", "InstalledVersion": "1",
             "FixedVersion": fixed, "Severity": sev} for cve, sev, fixed in image_vulns]}]},
        "gitleaks.json": [{"RuleID": r, "File": "a.py", "StartLine": 1, "Commit": "abc"}
                          for r in gitleaks],
    }
    for name, data in files.items():
        if name not in skip:
            (tmp_path / name).write_text(json.dumps(data))
    return tmp_path


def run(tmp_path, exceptions_yaml="exceptions: []\n", extra=()):
    exc = tmp_path / "exceptions.yml"
    exc.write_text(textwrap.dedent(exceptions_yaml))
    out = tmp_path / "gate.json"
    code = gate.main([str(tmp_path), "--policy", str(POLICY), "--exceptions", str(exc),
                      "--json", str(out), "--metrics", str(tmp_path / "m.prom"),
                      "--today", TODAY, *extra])
    return code, json.loads(out.read_text())


def test_clean_reports_pass(tmp_path):
    code, res = run(reports(tmp_path))
    assert code == 0 and res["passed"]


def test_unfixable_image_high_only_warns(tmp_path):
    # the situation of our first CI run: 54 High CVEs in Debian, none fixable
    code, res = run(reports(tmp_path, image_vulns=[("CVE-1", "HIGH", ""), ("CVE-2", "MEDIUM", "")]))
    assert code == 0
    assert {r["rule"]: r["decision"] for r in res["results"]} == {"CVE-1": "warn", "CVE-2": "report"}


def test_fixable_image_high_blocks(tmp_path):
    code, res = run(reports(tmp_path, image_vulns=[("CVE-1", "HIGH", "1.2")]))
    assert code == 1 and res["results"][0]["decision"] == "block"


def test_critical_blocks_even_without_fix(tmp_path):
    code, _ = run(reports(tmp_path, image_vulns=[("CVE-9", "CRITICAL", "")]))
    assert code == 1


def test_sast_high_blocks_medium_warns(tmp_path):
    code, res = run(reports(tmp_path, semgrep=[("sqli", "ERROR"), ("style", "WARNING")]))
    assert code == 1
    assert {r["rule"]: r["decision"] for r in res["results"]} == {"sqli": "block", "style": "warn"}


def test_any_secret_blocks(tmp_path):
    code, _ = run(reports(tmp_path, gitleaks=["generic-api-key"]))
    assert code == 1


def test_missing_report_blocks(tmp_path):
    code, res = run(reports(tmp_path, skip={"gitleaks.json"}))
    assert code == 1 and res["missing_reports"] == ["gitleaks.json"]


def test_active_exception_accepts_the_finding(tmp_path):
    code, res = run(reports(tmp_path, image_vulns=[("CVE-9", "CRITICAL", "")]), """
        exceptions:
          - id: EXC-2026-001
            match: "trivy-image:CVE-9:*"
            reason: not reachable from the webmail
            owner: aws110503
            created: 2026-11-20
            expires: 2027-01-15
    """)
    assert code == 0
    assert res["results"][0]["decision"] == "accepted"
    assert res["results"][0]["exception"] == "EXC-2026-001"


@pytest.mark.parametrize("created,expires,why", [
    ("2026-09-01", "2026-11-30", "expired yesterday"),
    ("2026-11-01", "2027-06-01", "longer than 90 days"),
])
def test_expired_or_too_long_exception_does_not_apply(tmp_path, created, expires, why):
    code, _ = run(reports(tmp_path, image_vulns=[("CVE-9", "CRITICAL", "")]), f"""
        exceptions:
          - id: EXC-X
            match: "trivy-image:CVE-9:*"
            reason: r
            owner: o
            created: {created}
            expires: {expires}
    """)
    assert code == 1, why


def test_exception_without_owner_is_ignored(tmp_path):
    code, _ = run(reports(tmp_path, image_vulns=[("CVE-9", "CRITICAL", "")]), """
        exceptions:
          - id: EXC-Y
            match: "trivy-image:CVE-9:*"
            reason: r
            created: 2026-11-20
            expires: 2027-01-15
    """)
    assert code == 1


def test_markdown_and_metrics(tmp_path):
    reports(tmp_path, image_vulns=[("CVE-1", "HIGH", "1.2")])
    md = tmp_path / "gate.md"
    code, _ = run(tmp_path, extra=["--markdown", str(md)])
    text = md.read_text()
    assert "BLOCKED" in text and "CVE-1" in text
    prom = (tmp_path / "m.prom").read_text()
    assert "webmail_security_gate_passed 0" in prom
    assert 'webmail_security_findings{tool="trivy-image",category="image",severity="HIGH",decision="block"} 1' in prom


def test_repository_policy_and_exceptions_are_valid():
    policy = gate.load_policy(POLICY)
    exc = gate.load_exceptions(POLICY.parent / "exceptions.yml", 90)
    assert all(not e.problems for e in exc)
    assert set(policy["categories"]) == {"secrets", "sast", "sca", "image", "misconfig", "dast"}


def _zap(tmp_path, riskcode):
    (tmp_path / "zap.json").write_text(json.dumps({"site": [{"@name": "https://nginx", "alerts": [
        {"pluginid": "40012", "alert": "XSS", "riskcode": riskcode,
         "instances": [{"uri": "https://nginx/x"}]}]}]}))
    return tmp_path


def test_dast_stage_only_requires_the_zap_report(tmp_path):
    code, res = run(_zap(tmp_path, "2"), extra=["--require", "zap.json"])   # Medium -> warn
    assert code == 0 and res["missing_reports"] == []
    assert res["results"][0]["decision"] == "warn"


def test_dast_high_blocks(tmp_path):
    code, _ = run(_zap(tmp_path, "3"), extra=["--require", "zap.json"])
    assert code == 1


def test_dast_stage_without_report_blocks(tmp_path):
    code, res = run(tmp_path, extra=["--require", "zap.json"])
    assert code == 1 and res["missing_reports"] == ["zap.json"]


def test_dast_exception_not_stale_in_ci_stage(tmp_path):
    exc = """
    exceptions:
      - id: EXC-T-1
        match: "zap:40018:https://nginx/login"
        reason: test
        owner: me
        created: 2026-11-30
        expires: 2026-12-30
    """
    run(reports(tmp_path), exc)                      # CI stage: no zap.json at all
    md = gate.markdown([], {"zap.json": "missing"}, gate.load_exceptions(tmp_path / "exceptions.yml", 90),
                       [], date(2026, 12, 1), True)
    assert "stale" not in md
    md = gate.markdown([], {"zap.json": "ok"}, gate.load_exceptions(tmp_path / "exceptions.yml", 90),
                       [], date(2026, 12, 1), True)
    assert "stale" in md                             # DAST stage, alert gone -> remove it


def test_repository_exception_accepts_the_login_sqli_false_positive(tmp_path):
    (tmp_path / "zap.json").write_text(json.dumps({"site": [{"@name": "https://nginx", "alerts": [
        {"pluginid": "40018", "alert": "SQL Injection", "riskcode": "3",
         "instances": [{"uri": "https://nginx/login"}]},
    ]}]}))
    exc_yaml = (POLICY.parent / "exceptions.yml").read_text()
    code, res = run(tmp_path, exc_yaml, extra=["--require", "zap.json", "--today", "2026-12-02"])
    assert code == 0 and res["results"][0]["exception"] == "EXC-2026-001"
    # the same rule on another URL still blocks
    (tmp_path / "zap.json").write_text(json.dumps({"site": [{"@name": "https://nginx", "alerts": [
        {"pluginid": "40018", "alert": "SQL Injection", "riskcode": "3",
         "instances": [{"uri": "https://nginx/contacts/"}]}]}]}))
    code, _ = run(tmp_path, exc_yaml, extra=["--require", "zap.json", "--today", "2026-12-02"])
    assert code == 1
