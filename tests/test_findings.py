"""Unit tests for security/findings.py (scanner report normalisation)."""
import json

from security.findings import SEVERITIES, collect, markdown_summary


def _write(tmp_path, name, data):
    (tmp_path / name).write_text(json.dumps(data))


def test_every_tool_is_normalised(tmp_path):
    _write(tmp_path, "semgrep.json", {"results": [
        {"check_id": "security.semgrep.webmail-sqli-raw-sql-string-building", "path": "app/db.py",
         "start": {"line": 10}, "extra": {"severity": "ERROR", "message": "SQLi", "metadata": {}}}]})
    _write(tmp_path, "bandit.json", {"results": [
        {"test_id": "B602", "issue_severity": "HIGH", "issue_text": "shell=True",
         "filename": "app/x.py", "line_number": 3}]})
    _write(tmp_path, "pip-audit.json", {"dependencies": [
        {"name": "flask", "version": "2.2.0",
         "vulns": [{"id": "PYSEC-1", "fix_versions": ["2.2.5"]},
                   {"id": "PYSEC-1", "fix_versions": ["2.2.5"]}]}]})   # duplicate on purpose
    _write(tmp_path, "trivy-fs.json", {"Results": [{"Target": "Dockerfile", "Misconfigurations": [
        {"ID": "DS-0026", "Title": "No HEALTHCHECK", "Severity": "LOW", "Status": "FAIL"},
        {"ID": "DS-0002", "Title": "root", "Severity": "HIGH", "Status": "PASS"}]}]})
    _write(tmp_path, "trivy-image.json", {"Results": [{"Target": "img", "Vulnerabilities": [
        {"VulnerabilityID": "CVE-1", "PkgName": "libssl3", "InstalledVersion": "1",
         "FixedVersion": "2", "Severity": "CRITICAL"}]}]})
    _write(tmp_path, "gitleaks.json", [{"RuleID": "aws-access-token", "File": "a.py",
                                        "StartLine": 1, "Commit": "abc"}])
    findings, status = collect(tmp_path)
    assert all(status[n] == "ok" for n in ("semgrep.json", "bandit.json", "pip-audit.json",
                                           "trivy-fs.json", "trivy-image.json", "gitleaks.json"))
    by_tool = {f.tool: f for f in findings}
    assert by_tool["semgrep"].severity == "HIGH" and by_tool["semgrep"].category == "sast"
    assert by_tool["bandit"].severity == "HIGH"
    assert by_tool["trivy-image"].severity == "CRITICAL" and by_tool["trivy-image"].fix_available
    assert by_tool["gitleaks"].severity == "CRITICAL" and by_tool["gitleaks"].category == "secrets"
    assert [f.rule for f in findings if f.tool == "trivy-fs"] == ["DS-0026"]  # PASS ignored
    assert len([f for f in findings if f.tool == "pip-audit"]) == 1          # de-duplicated
    assert all(f.severity in SEVERITIES for f in findings)


def test_missing_and_empty_reports(tmp_path):
    (tmp_path / "gitleaks.json").write_text("")      # gitleaks writes nothing when clean
    findings, status = collect(tmp_path)
    assert findings == []
    assert status["gitleaks.json"] == "ok" and status["semgrep.json"] == "missing"
    md = markdown_summary(findings, status)
    assert "No findings" in md and "| gitleaks |" in md and "| semgrep |" not in md


def test_zap_report(tmp_path):
    _write(tmp_path, "zap.json", {"site": [{"@name": "https://nginx", "alerts": [
        {"pluginid": "40012", "alert": "Cross Site Scripting (Reflected)", "riskcode": "3",
         "instances": [{"uri": "https://nginx/mail/inbox?q=x", "method": "GET"},
                       {"uri": "https://nginx/contacts/", "method": "POST"}]},
        {"pluginid": "10063", "alert": "Permissions Policy Header Not Set", "riskcode": "1",
         "instances": [{"uri": "https://nginx/login"}]}]}]})
    findings, status = collect(tmp_path)
    assert status["zap.json"] == "ok"
    xss = [f for f in findings if f.rule == "40012"][0]
    assert (xss.tool, xss.category, xss.severity) == ("zap", "dast", "HIGH")
    assert xss.location == "https://nginx/mail/inbox?q=x (+1 more)"
    assert [f.severity for f in findings if f.rule == "10063"] == ["LOW"]
