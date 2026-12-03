#!/usr/bin/env python3
"""Dashboards as code: generates the Grafana dashboard JSON files.

    python3 deploy/observability/grafana/build_dashboards.py

Edit the panel lists below, re-run, commit the JSON. Grafana picks up the
files automatically (provisioning reloads every few seconds).

Design rules applied (see docs/04-observability.md):
  * headline numbers are stat tiles; trends are time series
  * one unit / one y-axis per panel (no dual axes)
  * a legend only when a panel has more than one series
  * green/orange/red is reserved for status thresholds
"""
from __future__ import annotations

import json
from pathlib import Path

OUT = Path(__file__).parent / "dashboards"
PROM = {"type": "prometheus", "uid": "prometheus"}
LOKI = {"type": "loki", "uid": "loki"}
RATE = "$__rate_interval"


# --------------------------------------------------------------------------- panel helpers
class Layout:
    """Places panels left-to-right on Grafana's 24-column grid."""

    def __init__(self) -> None:
        self.x = self.y = self.row_h = 0
        self.next_id = 1

    def place(self, w: int, h: int) -> dict:
        if self.x + w > 24:
            self.x, self.y, self.row_h = 0, self.y + self.row_h, 0
        pos = {"x": self.x, "y": self.y, "w": w, "h": h}
        self.x += w
        self.row_h = max(self.row_h, h)
        return pos

    def new_row(self) -> None:
        if self.x:
            self.x, self.y, self.row_h = 0, self.y + self.row_h, 0

    def pid(self) -> int:
        self.next_id += 1
        return self.next_id - 1


def thresholds(*steps):
    """steps: (color, value) pairs; first value is the base (None)."""
    return {"mode": "absolute",
            "steps": [{"color": c, "value": v} for c, v in steps]}


GREEN_GOOD_HIGH = lambda warn, crit: thresholds(("red", None), ("orange", crit), ("green", warn))
GREEN_GOOD_LOW = lambda warn, crit: thresholds(("green", None), ("orange", warn), ("red", crit))
NEUTRAL = thresholds(("text", None))


def stat(L, title, expr, unit="short", th=NEUTRAL, w=4, h=4, desc="", decimals=None,
         text_mode="auto", legend="", graph=True, instant=False, mappings=None):
    p = {
        "id": L.pid(), "type": "stat", "title": title, "description": desc,
        "gridPos": L.place(w, h), "datasource": PROM,
        "targets": [{"refId": "A", "expr": expr, "legendFormat": legend, "instant": instant,
                     "range": not instant}],
        "fieldConfig": {"defaults": {"unit": unit, "thresholds": th,
                                     "color": {"mode": "thresholds"}}, "overrides": []},
        "options": {"reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False},
                    "colorMode": "value", "graphMode": "area" if graph else "none",
                    "textMode": text_mode, "justifyMode": "auto", "orientation": "auto"},
    }
    if decimals is not None:
        p["fieldConfig"]["defaults"]["decimals"] = decimals
    if mappings:
        p["fieldConfig"]["defaults"]["mappings"] = mappings
    return p


def ts(L, title, targets, unit="short", w=12, h=8, desc="", stack=False, min0=True,
       th=None, show_thresholds=False, ds=None, bars=False):
    """targets: list of (expr, legendFormat)."""
    multi = len(targets) > 1 or any("{{" in lf for _, lf in targets)
    custom = {"lineWidth": 2, "fillOpacity": 8, "showPoints": "never",
              "spanNulls": True, "axisSoftMin": 0 if min0 else None,
              "stacking": {"mode": "normal" if stack else "none", "group": "A"},
              "thresholdsStyle": {"mode": "dashed" if show_thresholds else "off"}}
    if bars:
        custom.update(drawStyle="bars", fillOpacity=70, lineWidth=1)
    return {
        "id": L.pid(), "type": "timeseries", "title": title, "description": desc,
        "gridPos": L.place(w, h), "datasource": ds or PROM,
        "targets": [{"refId": chr(65 + i), "expr": e, "legendFormat": lf}
                    for i, (e, lf) in enumerate(targets)],
        "fieldConfig": {"defaults": {"unit": unit, "custom": custom,
                                     "color": {"mode": "palette-classic"},
                                     "thresholds": th or NEUTRAL},
                        "overrides": []},
        "options": {"legend": {"showLegend": multi, "displayMode": "list",
                               "placement": "bottom", "calcs": []},
                    "tooltip": {"mode": "multi" if multi else "single", "sort": "desc"}},
    }


def logs(L, title, expr, w=24, h=10, desc=""):
    return {
        "id": L.pid(), "type": "logs", "title": title, "description": desc,
        "gridPos": L.place(w, h), "datasource": LOKI,
        "targets": [{"refId": "A", "expr": expr, "queryType": "range"}],
        "options": {"showTime": True, "wrapLogMessage": True, "enableLogDetails": True,
                    "prettifyLogMessage": False, "sortOrder": "Descending",
                    "dedupStrategy": "none"},
    }


def up_table(L, title, w=8, h=8):
    return {
        "id": L.pid(), "type": "table", "title": title,
        "description": "Every Prometheus scrape target. DOWN = the component is unreachable.",
        "gridPos": L.place(w, h), "datasource": PROM,
        "targets": [{"refId": "A", "expr": "up", "instant": True, "range": False,
                     "format": "table"}],
        "transformations": [{"id": "organize", "options": {
            "excludeByName": {"Time": True, "__name__": True, "environment": True,
                              "probe": True, "service": True},
            "indexByName": {"job": 0, "Value": 1, "instance": 2},
            "renameByName": {"job": "Target", "instance": "Address", "Value": "Status"}}}],
        "fieldConfig": {
            "defaults": {"custom": {"align": "auto"}},
            "overrides": [{"matcher": {"id": "byName", "options": "Status"}, "properties": [
                {"id": "mappings", "value": [{"type": "value", "options": {
                    "0": {"text": "DOWN", "color": "red", "index": 0},
                    "1": {"text": "UP", "color": "green", "index": 1}}}]},
                {"id": "custom.cellOptions", "value": {"type": "color-background"}}]}]},
        "options": {"showHeader": True, "sortBy": [{"displayName": "Status", "desc": False}]},
    }


def row(L, title):
    L.new_row()
    p = {"id": L.pid(), "type": "row", "title": title, "collapsed": False, "panels": [],
         "gridPos": {"x": 0, "y": L.y, "w": 24, "h": 1}}
    L.y += 1
    return p


def dashboard(uid, title, tags, panels, desc, refresh="10s", time_from="now-1h"):
    return {
        "uid": uid, "title": title, "description": desc, "tags": tags,
        "timezone": "browser", "editable": False, "graphTooltip": 1,  # shared crosshair
        "refresh": refresh, "schemaVersion": 39, "version": 1,
        "time": {"from": time_from, "to": "now"},
        "templating": {"list": []}, "annotations": {"list": [DEPLOY_ANNOTATION, ALERT_ANNOTATION]},
        "links": [
            {"title": "Webmail dashboards", "type": "dashboards", "tags": ["webmail"],
             "asDropdown": True, "includeVars": False, "keepTime": True}],
        "panels": panels,
    }


# Vertical marker on every time series each time the CD pipeline deploys a version
DEPLOY_ANNOTATION = {
    "name": "Deployments", "datasource": PROM, "enable": True, "iconColor": "#8AB8FF",
    "expr": "changes(webmail_deployment_timestamp_seconds[2m]) > 0", "step": "30s",
    "titleFormat": "Deployed {{version}}", "tagKeys": "version", "useValueForTime": False,
}

# Red regions on every time series while an alert is firing (Step 9)
ALERT_ANNOTATION = {
    "name": "Alerts", "datasource": PROM, "enable": True, "iconColor": "#F2495C",
    "expr": 'ALERTS{alertstate="firing", alertname!~"Watchdog|LoadTestRunning"}', "step": "1m",
    "titleFormat": "{{alertname}} ({{severity}})", "tagKeys": "severity,component",
    "useValueForTime": False,
}

PASS_FAIL = [{"type": "value", "options": {
    "1": {"text": "PASSED", "color": "green", "index": 0},
    "0": {"text": "BLOCKED", "color": "red", "index": 1}}}]


# --------------------------------------------------------------------------- expressions
REQ = "webmail_http_requests_total"
DUR = "webmail_http_request_duration_seconds_bucket"
ALL_RATE = f"sum(rate({REQ}[{RATE}]))"
ERR_RATE = f'sum(rate({REQ}{{status=~"5.."}}[{RATE}]))'


def quantile(q, by=""):
    grp = f"le{', ' + by if by else ''}"
    return f"histogram_quantile({q}, sum by ({grp}) (rate({DUR}[{RATE}])))"


WEBMAIL = 'container_label_com_docker_compose_project="webmail"'
SVC = "container_label_com_docker_compose_service"


# --------------------------------------------------------------------------- dashboard 1
def performance():
    L = Layout()
    P = []
    P.append(row(L, "Service health: is the webmail OK right now?"))
    P += [
        stat(L, "Availability (login page)",
             'avg_over_time(probe_success{probe="login_page"}[$__range]) * 100',
             unit="percent", decimals=2, th=GREEN_GOOD_HIGH(99.9, 99),
             desc="Share of synthetic HTTPS probes (every 15 s, through Nginx) that saw "
                  "the login form. Green >= 99.9 %, orange >= 99 %."),
        stat(L, "Request rate", ALL_RATE, unit="reqps", decimals=2,
             desc="HTTP requests per second handled by the Flask app."),
        stat(L, "Error rate (5xx)", f"100 * ({ERR_RATE} or vector(0)) / clamp_min({ALL_RATE}, 1e-9)",
             unit="percent", decimals=2, th=GREEN_GOOD_LOW(1, 5),
             desc="Share of requests answered with a 5xx. Green < 1 %, red >= 5 %."),
        stat(L, "Latency p95", quantile(0.95), unit="s", decimals=3,
             th=GREEN_GOOD_LOW(0.3, 1),
             desc="95 % of requests are faster than this. Green < 300 ms, red >= 1 s."),
        stat(L, "Failed logins (range)",
             'sum(increase(webmail_logins_total{result="failure"}[$__range])) or vector(0)',
             decimals=0, graph=False, th=GREEN_GOOD_LOW(10, 50),
             desc="Failed login attempts over the selected time range (brute-force signal)."),
        stat(L, "Deployed version", "max by (version) (webmail_app_info)", legend="{{version}}",
             text_mode="name", graph=False, instant=True,
             desc="Image version currently running (APP_VERSION build argument)."),
    ]

    P.append(row(L, "Traffic & latency (RED method)"))
    P += [
        ts(L, "Requests per second by endpoint",
           [(f"sum by (endpoint) (rate({REQ}[{RATE}]))", "{{endpoint}}")], unit="reqps",
           stack=True, desc="Rate: which pages users hit (route names, not raw URLs)."),
        ts(L, "Latency percentiles (all endpoints)",
           [(quantile(0.50), "p50"), (quantile(0.95), "p95"), (quantile(0.99), "p99")],
           unit="s", th=GREEN_GOOD_LOW(0.3, 1), show_thresholds=True,
           desc="Duration: dashed lines = 300 ms target and 1 s limit."),
        ts(L, "Latency p95 by endpoint", [(quantile(0.95, "endpoint"), "{{endpoint}}")],
           unit="s", desc="Find the slow page."),
        ts(L, "Responses by status class",
           [(f'sum by (class) (label_replace(rate({REQ}[{RATE}]), "class", "${{1}}xx", '
             f'"status", "(.).."))', "{{class}}")], unit="reqps", stack=True,
           desc="Errors: 4xx = client errors (CSRF, 404, bad login), 5xx = server errors."),
        ts(L, "In-flight requests", [("sum(webmail_http_requests_in_progress)", "in flight")],
           desc="Saturation: requests being processed right now across all Gunicorn workers."),
        ts(L, "Mail server latency p95 by operation",
           [("histogram_quantile(0.95, sum by (le, operation) "
             f"(rate(webmail_mail_backend_duration_seconds_bucket[{RATE}])))", "{{operation}}")],
           unit="s", desc="Is the IMAP/SMTP backend the bottleneck? (login, list, fetch, send...)"),
    ]

    P.append(row(L, "User experience & business activity"))
    P += [
        ts(L, "Probe duration (outside-in)",
           [('probe_duration_seconds{job=~"blackbox-.*"}', "{{probe}}")], unit="s", w=8,
           desc="Time for a synthetic client to get the page, including TLS and Nginx."),
        ts(L, "Logins per minute",
           [(f"sum by (result) (rate(webmail_logins_total[{RATE}])) * 60", "{{result}}")],
           unit="short", w=8, desc="success / failure / error (mail server unavailable)."),
        ts(L, "Mails sent per minute",
           [(f"sum by (result) (rate(webmail_mails_sent_total[{RATE}])) * 60", "{{result}}")],
           unit="short", w=8),
        ts(L, "Nginx active connections", [("nginx_connections_active", "active")], w=12,
           desc="Open client connections on the reverse proxy."),
        ts(L, "Nginx requests per second",
           [(f"rate(nginx_http_requests_total[{RATE}])", "requests")], unit="reqps", w=12,
           desc="Everything reaching Nginx, including redirects, static files and 429s."),
    ]

    P.append(row(L, "Logs"))
    P += [
        logs(L, "App warnings & errors", '{service="app", level=~"WARNING|ERROR|CRITICAL"}',
             w=12, desc="Expand a line: trace_id links to the full request trace in Tempo."),
        logs(L, "Security audit trail", '{service="app", logger="webmail.audit"}', w=12,
             desc="login / logout / send / delete / csrf_rejected events with client IP."),
    ]
    return dashboard("webmail-performance", "Webmail - Performance & UX",
                     ["webmail", "performance"], P,
                     "RED metrics, synthetic availability and user-facing activity of the webmail.")


# --------------------------------------------------------------------------- dashboard 2
def infrastructure():
    L = Layout()
    P = []
    P.append(row(L, "Host (WSL2 VM)"))
    P += [
        stat(L, "Host CPU",
             f'100 * (1 - avg(rate(node_cpu_seconds_total{{mode="idle"}}[{RATE}])))',
             unit="percent", decimals=1, th=GREEN_GOOD_LOW(70, 90), w=6),
        stat(L, "Host memory used",
             "100 * (1 - node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes)",
             unit="percent", decimals=1, th=GREEN_GOOD_LOW(75, 90), w=6),
        stat(L, "Root disk used",
             '100 * (1 - node_filesystem_avail_bytes{mountpoint="/"} '
             '/ node_filesystem_size_bytes{mountpoint="/"})',
             unit="percent", decimals=1, th=GREEN_GOOD_LOW(75, 90), w=6),
        stat(L, "Targets up", "count(up == 1)", decimals=0, graph=False, w=6,
             desc="Number of healthy scrape targets (see table below for details)."),
        ts(L, "Host CPU usage by mode",
           [(f'100 * sum by (mode) (rate(node_cpu_seconds_total{{mode!="idle"}}[{RATE}])) '
             f'/ scalar(count(count by (cpu) (node_cpu_seconds_total)))', "{{mode}}")],
           unit="percent", stack=True, w=8),
        ts(L, "Host memory",
           [("node_memory_MemTotal_bytes - node_memory_MemAvailable_bytes", "used"),
            ("node_memory_MemAvailable_bytes", "available")], unit="bytes", stack=True, w=8),
        up_table(L, "Scrape targets"),
    ]

    P.append(row(L, "Webmail containers (cAdvisor)"))
    P += [
        ts(L, "CPU by service (cores)",
           [(f"sum by ({SVC}) (rate(container_cpu_usage_seconds_total{{{WEBMAIL}}}[{RATE}]))",
             f"{{{{{SVC}}}}}")], unit="short",
           desc="1.0 = one full CPU core. The app container is limited to 1 core."),
        ts(L, "Memory by service (working set)",
           [(f"sum by ({SVC}) (container_memory_working_set_bytes{{{WEBMAIL}}})",
             f"{{{{{SVC}}}}}")], unit="bytes"),
        ts(L, "App memory vs its 512 MiB limit",
           [(f'100 * sum(container_memory_working_set_bytes{{{SVC}="app"}}) '
             f'/ sum(container_spec_memory_limit_bytes{{{SVC}="app"}})', "app")],
           unit="percent", th=GREEN_GOOD_LOW(80, 95), show_thresholds=True,
           desc="Above 100 % the kernel kills the container (OOM)."),
        ts(L, "App CPU vs its 1-core limit",
           [(f'100 * sum(rate(container_cpu_usage_seconds_total{{{SVC}="app"}}[{RATE}])) '
             f'/ (sum(container_spec_cpu_quota{{{SVC}="app"}}) '
             f'/ sum(container_spec_cpu_period{{{SVC}="app"}}))', "app")],
           unit="percent", th=GREEN_GOOD_LOW(80, 95), show_thresholds=True,
           desc="At 100 % the app is CPU-throttled: latency rises (watch it during k6 tests)."),
        ts(L, "Network received by service",
           [(f"sum by ({SVC}) (rate(container_network_receive_bytes_total{{{WEBMAIL}}}[{RATE}]))",
             f"{{{{{SVC}}}}}")], unit="Bps"),
        ts(L, "Network sent by service",
           [(f"sum by ({SVC}) (rate(container_network_transmit_bytes_total{{{WEBMAIL}}}[{RATE}]))",
             f"{{{{{SVC}}}}}")], unit="Bps"),
    ]

    P.append(row(L, "Monitoring stack"))
    P += [
        ts(L, "Prometheus active series",
           [("prometheus_tsdb_head_series", "series")], w=8),
        ts(L, "Log lines ingested per second",
           [(f"sum(rate(loki_distributor_lines_received_total[{RATE}]))", "lines/s")], w=8),
        ts(L, "Spans received per second",
           [(f"sum(rate(tempo_distributor_spans_received_total[{RATE}]))", "spans/s")], w=8),
    ]
    return dashboard("webmail-infrastructure", "Webmail - Infrastructure",
                     ["webmail", "infrastructure"], P,
                     "Host, containers and the monitoring stack itself.", refresh="15s")


# --------------------------------------------------------------------------- dashboard 3
F = "webmail_security_findings"


def security():
    L = Layout()
    P = []
    P.append(row(L, "Pipeline decision (last run on main)"))
    P += [
        stat(L, "Security gate", 'max(webmail_security_gate_passed{job="security_gate"})',
             graph=False, mappings=PASS_FAIL, th=thresholds(("red", None), ("green", 1)),
             desc="Static checks of the last pipeline run on main (SAST, SCA, secrets, image)."),
        stat(L, "DAST gate", 'max(webmail_security_gate_passed{job="dast"})',
             graph=False, mappings=PASS_FAIL, th=thresholds(("red", None), ("green", 1)),
             desc="OWASP ZAP scan of the deployed application. BLOCKED = automatic rollback."),
        stat(L, "Blocking findings", f'sum({F}{{decision="block"}}) or vector(0)', decimals=0,
             graph=False, th=GREEN_GOOD_LOW(1, 1)),
        stat(L, "Accepted risks", f'sum({F}{{decision="accepted"}}) or vector(0)', decimals=0,
             graph=False, th=GREEN_GOOD_LOW(1, 5),
             desc="Findings let through by an exception in security/exceptions.yml."),
        stat(L, "Active exceptions", 'max(webmail_security_exceptions_active) or vector(0)',
             decimals=0, graph=False, th=GREEN_GOOD_LOW(1, 5)),
        stat(L, "Last deployment", "max(webmail_deployment_timestamp_seconds) * 1000",
             unit="dateTimeFromNow", graph=False,
             desc="Time of the last successful deployment by the CD pipeline."),
    ]

    P.append(row(L, "Findings by source"))
    P += [
        {"id": L.pid(), "type": "bargauge", "title": "Open findings by tool and severity",
         "description": "Last pipeline run. Image = OS packages of the container image.",
         "gridPos": L.place(12, 9), "datasource": PROM,
         "targets": [{"refId": "A", "instant": True, "range": False, "legendFormat": "{{tool}} · {{severity}}",
                      "expr": f'sort_desc(sum by (tool, severity) ({F}) > 0)'}],
         "fieldConfig": {"defaults": {"unit": "short", "decimals": 0,
                                      "color": {"mode": "fixed", "fixedColor": "#8AB8FF"}},
                         "overrides": []},
         "options": {"orientation": "horizontal", "displayMode": "basic", "showUnfilled": True,
                     "valueMode": "text", "namePlacement": "left",
                     "reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False}}},
        ts(L, "Findings over time by severity",
           [(f'sum by (severity) ({F}{{job="security_gate"}})', "{{severity}}")], w=12, h=9,
           desc="One step per pipeline run: shows whether the security debt grows or shrinks."),
        ts(L, "DAST alerts by risk (OWASP ZAP)",
           [(f'sum by (severity) ({F}{{job="dast"}})', "{{severity}}")], w=12, bars=True,
           desc="Alerts raised by ZAP against the running application."),
        ts(L, "Decisions over time",
           [(f'sum by (decision) ({F}{{job="security_gate"}})', "{{decision}}")], w=12,
           desc="block = fails the gate, warn = visible but tolerated, report = metrics only."),
    ]

    P.append(row(L, "Runtime security signals (live, from logs and metrics)"))
    P += [
        ts(L, "Failed logins per minute",
           [("sum(rate(webmail_logins_total{result=\"failure\"}[$__rate_interval])) * 60", "failed")],
           w=8, desc="A spike = password guessing / credential stuffing."),
        ts(L, "Nginx 429 (rate-limited) per minute",
           [('sum(count_over_time({service="nginx", status_class="4xx"} |= "\\"status\\":429" [1m]))',
             "429")], w=8, ds=LOKI, desc="Brute-force protection kicking in (LOGIN_RATE_LIMIT)."),
        ts(L, "Rejected host names (421) and CSRF failures",
           [('sum(count_over_time({service="nginx"} |= "\\"status\\":421" [1m]))', "421 unknown host"),
            ('sum(count_over_time({service="app", logger="webmail.audit"} |= "csrf_rejected" [1m]))',
             "CSRF rejected")], w=8, ds=LOKI,
           desc="Host-header attacks and forged form submissions (ZAP produces some during scans)."),
        logs(L, "Security events (audit trail: failures only)",
             '{service="app", logger="webmail.audit"} |~ "\\"success\\": false|csrf_rejected"', h=9),
    ]
    return dashboard("webmail-security", "Webmail - Security posture",
                     ["webmail", "security"], P,
                     "Security gate, DAST, accepted risks and live attack signals.", refresh="30s",
                     time_from="now-24h")


# --------------------------------------------------------------------------- dashboard 4
K6 = 'testid=~"$testid"'
APP_CPU_PCT = (f'100 * sum(rate(container_cpu_usage_seconds_total{{{SVC}="app"}}[{RATE}])) '
               f'/ (sum(container_spec_cpu_quota{{{SVC}="app"}}) '
               f'/ sum(container_spec_cpu_period{{{SVC}="app"}}))')
APP_MEM_PCT = (f'100 * sum(container_memory_working_set_bytes{{{SVC}="app"}}) '
               f'/ sum(container_spec_memory_limit_bytes{{{SVC}="app"}})')


def loadtest():
    L = Layout()
    P = []
    P.append(row(L, "Pipeline load gate (k6 after every deployment)"))
    P += [
        stat(L, "Load gate (last pipeline run)", 'max(webmail_load_gate_passed{job="load_gate"})',
             graph=False, mappings=PASS_FAIL, th=thresholds(("red", None), ("green", 1)), w=12, h=3,
             desc="10 users for 1 minute after each deployment, same SLOs as the load test. "
                  "BLOCKED = the release was rolled back."),
        stat(L, "Gate runs in range",
             'count(count by (testid) (max_over_time(k6_vus{testid=~"ci-.*"}[$__range])))',
             decimals=0, graph=False, w=12, h=3,
             desc="Pipeline load-gate runs (testid ci-<run>-gate) in the selected time range."),
    ]
    P.append(row(L, "Test run: what the k6 virtual users experience (client side)"))
    P += [
        stat(L, "Virtual users", f"sum(k6_vus{{{K6}}})", decimals=0,
             desc="Concurrent simulated users right now."),
        stat(L, "Requests per second", f"sum(rate(k6_http_reqs_total{{{K6}}}[{RATE}]))",
             unit="reqps", decimals=1),
        stat(L, "Failed requests", f"100 * avg(k6_http_req_failed_rate{{{K6}}})",
             unit="percent", decimals=2, th=GREEN_GOOD_LOW(1, 5),
             desc="Share of k6 requests with a network error or an HTTP status >= 400. "
                  "SLO: < 1 %."),
        stat(L, "Slowest page p95",
             f'max(k6_http_req_duration_p95{{{K6}, expected_response="true"}})',
             unit="s", decimals=3, th=GREEN_GOOD_LOW(0.5, 1),
             desc="p95 of the slowest page since the test started (k6 computes it "
                  "cumulatively). SLO: < 500 ms, < 800 ms for the inbox."),
        stat(L, "Checks passed", f"100 * avg(k6_checks_rate{{{K6}}})", unit="percent",
             decimals=2, th=GREEN_GOOD_HIGH(99, 95),
             desc="Functional assertions in the script (right status, still logged in...)."),
        stat(L, "Journeys completed", f"sum(max_over_time(k6_webmail_journeys_total{{{K6}}}[$__range]))",
             decimals=0, graph=False,
             desc="Complete user journeys (inbox, read, then search / sent / contacts / send)."),
        ts(L, "Virtual users", [(f"sum(k6_vus{{{K6}}})", "VUs")], w=8,
           desc="The load profile: ramp-up, plateau, ramp-down."),
        ts(L, "k6 requests per second by page",
           [(f"sum by (name) (rate(k6_http_reqs_total{{{K6}}}[{RATE}]))", "{{name}}")],
           unit="reqps", stack=True, w=8),
        ts(L, "k6 p95 by page (cumulative)",
           [(f'max by (name) (k6_http_req_duration_p95{{{K6}, expected_response="true"}})',
             "{{name}}")], unit="s", w=8, th=GREEN_GOOD_LOW(0.5, 1), show_thresholds=True,
           desc="Measured by the client, including TLS and Nginx. Cumulative since the "
                "start of the test, so it moves slowly: use the server-side panels below "
                "for minute-by-minute latency."),
    ]

    P.append(row(L, "Server side: how the platform copes (CPU, RAM, latency)"))
    P += [
        ts(L, "Server latency p95 by endpoint", [(quantile(0.95, "endpoint"), "{{endpoint}}")],
           unit="s", th=GREEN_GOOD_LOW(0.5, 1), show_thresholds=True,
           desc="Flask histogram, per scrape interval: shows the exact minute latency degrades."),
        ts(L, "Mail server latency p95 by operation",
           [("histogram_quantile(0.95, sum by (le, operation) "
             f"(rate(webmail_mail_backend_duration_seconds_bucket[{RATE}])))", "{{operation}}")],
           unit="s", desc="If this follows the endpoint latency, IMAP/SMTP is the bottleneck."),
        ts(L, "App CPU vs its 1-core limit", [(APP_CPU_PCT, "app")], unit="percent", w=8,
           th=GREEN_GOOD_LOW(80, 95), show_thresholds=True,
           desc="At 100 % the container is throttled by its CPU limit."),
        ts(L, "App memory vs its 512 MiB limit", [(APP_MEM_PCT, "app")], unit="percent", w=8,
           th=GREEN_GOOD_LOW(80, 95), show_thresholds=True,
           desc="Above 100 % the kernel kills the container (OOM)."),
        ts(L, "In-flight requests", [("sum(webmail_http_requests_in_progress)", "in flight")],
           w=8, desc="Requests being processed. 3 Gunicorn workers x 12 threads = 36: when this "
                  "line is flat at the thread count, new requests wait in Gunicorn's queue, "
                  "which the app's own latency histogram cannot see (only k6 does)."),
        ts(L, "CPU by service (cores)",
           [(f"sum by ({SVC}) (rate(container_cpu_usage_seconds_total{{{WEBMAIL}}}[{RATE}]))",
             f"{{{{{SVC}}}}}")], desc="Which container burns the CPU: app, nginx, greenmail, postgres."),
        ts(L, "Responses by status class",
           [(f'sum by (class) (label_replace(rate({REQ}[{RATE}]), "class", "${{1}}xx", '
             f'"status", "(.).."))', "{{class}}")], unit="reqps", stack=True,
           desc="Server-side view of the same traffic. 5xx must stay at zero."),
    ]
    d = dashboard("webmail-loadtest", "Webmail - Load test (k6)", ["webmail", "performance", "k6"],
                  P, "k6 load tests: client-side experience next to server CPU, RAM and latency.",
                  time_from="now-30m")
    d["templating"]["list"] = [{
        "name": "testid", "label": "Test run", "type": "query", "datasource": PROM,
        "query": {"query": "label_values(k6_vus, testid)", "refId": "testid"},
        "definition": "label_values(k6_vus, testid)", "refresh": 2, "sort": 2,
        "includeAll": True, "allValue": ".*", "multi": False,
    }]
    return d


# --------------------------------------------------------------------------- dashboard 5
FIRING = 'ALERTS{alertstate="firing", alertname!~"Watchdog|LoadTestRunning"}'


def alerts_table(L, w=24, h=8):
    return {
        "id": L.pid(), "type": "table", "title": "Firing and pending alerts",
        "description": "Live from Prometheus (ALERTS). Silences and notification state: "
                       "Grafana > Alerting, or http://localhost:9093.",
        "gridPos": L.place(w, h), "datasource": PROM,
        "targets": [{"refId": "A", "expr": 'ALERTS{alertname!~"Watchdog|LoadTestRunning"}',
                     "instant": True, "range": False, "format": "table"}],
        "transformations": [{"id": "organize", "options": {
            "excludeByName": {"Time": True, "__name__": True, "Value": True,
                              "environment": True},
            "indexByName": {"severity": 0, "alertname": 1, "alertstate": 2, "component": 3},
            "renameByName": {"alertname": "Alert", "alertstate": "State",
                             "severity": "Severity", "component": "Component"}}}],
        "fieldConfig": {"defaults": {"custom": {"align": "auto"}}, "overrides": [
            {"matcher": {"id": "byName", "options": "Severity"}, "properties": [
                {"id": "mappings", "value": [{"type": "value", "options": {
                    "critical": {"color": "red", "index": 0},
                    "warning": {"color": "orange", "index": 1},
                    "info": {"color": "blue", "index": 2}}}]},
                {"id": "custom.cellOptions", "value": {"type": "color-background"}}]}]},
        "options": {"showHeader": True, "sortBy": [{"displayName": "Severity", "desc": False}]},
    }


def alerts():
    L = Layout()
    P = [row(L, "Right now")]
    P += [
        stat(L, "Critical firing",
             f'count({FIRING[:-1]}, severity="critical"}}) or vector(0)', decimals=0,
             graph=False, th=thresholds(("green", None), ("red", 1)),
             desc="Pages someone: the service or a security control is failing."),
        stat(L, "Warnings firing",
             f'count({FIRING[:-1]}, severity="warning"}}) or vector(0)', decimals=0,
             graph=False, th=thresholds(("green", None), ("orange", 1))),
        stat(L, "Pending", 'count(ALERTS{alertstate="pending"}) or vector(0)', decimals=0,
             graph=False, desc="Condition true, waiting for its 'for' duration."),
        stat(L, "Alerting pipeline", 'count(ALERTS{alertname="Watchdog", alertstate="firing"}) or vector(0)',
             graph=False, th=thresholds(("red", None), ("green", 1)),
             mappings=[{"type": "value", "options": {
                 "1": {"text": "ALIVE", "color": "green", "index": 0},
                 "0": {"text": "BROKEN", "color": "red", "index": 1}}}],
             desc="Watchdog: an alert that always fires. If it is missing, Prometheus rule "
                  "evaluation itself is broken."),
        stat(L, "Discord messages (range)",
             'sum(increase(alertmanager_notifications_total{integration="discord"}[$__range]))',
             decimals=0, graph=False),
        stat(L, "Discord failures (range)",
             'sum(increase(alertmanager_notifications_failed_total{integration="discord"}[$__range]))',
             decimals=0, graph=False, th=thresholds(("green", None), ("red", 1)),
             desc="Wrong or revoked webhook, or no internet access."),
        alerts_table(L),
        ts(L, "Firing alerts by severity",
           [(f"count by (severity) ({FIRING})", "{{severity}}")], stack=True, w=12,
           desc="History of what fired. The same alerts appear as red regions on every dashboard."),
        ts(L, "Anomaly detection: z-scores (baseline = the hour ending 15 min ago)",
           [("webmail:http_requests:rate5m_zscore1h", "traffic"),
            ("webmail:http_latency:p95_5m_zscore1h", "latency p95")],
           w=12, min0=False, th=thresholds(("green", None), ("red", 3)), show_thresholds=True,
           desc="How many standard deviations the current value is from normal. Above 3 "
                "for 5 minutes (and above a minimum level) = TrafficAnomaly / LatencyAnomaly."),
    ]
    P.append(row(L, "The signals behind the alerts"))
    P += [
        ts(L, "Failed logins in the last 5 minutes", [("webmail:logins_failed:increase5m", "failed")],
           w=6, th=thresholds(("green", None), ("orange", 10), ("red", 50)), show_thresholds=True,
           desc="BruteForceSuspected above 10, BruteForceAttack above 50."),
        ts(L, "5xx error ratio", [("webmail:http_errors5xx:ratio_rate5m", "5xx")], unit="percentunit",
           w=6, th=thresholds(("green", None), ("orange", 0.01), ("red", 0.05)), show_thresholds=True),
        ts(L, "Host CPU busy", [("instance:node_cpu_busy:ratio_rate5m", "host")], unit="percentunit",
           w=6, th=thresholds(("green", None), ("orange", 0.9)), show_thresholds=True),
        ts(L, "In-flight requests (36 threads)", [("sum(webmail_http_requests_in_progress)", "in flight")],
           w=6, th=thresholds(("green", None), ("orange", 30)), show_thresholds=True),
    ]
    return dashboard("webmail-alerts", "Webmail - Alerts", ["webmail", "alerting"], P,
                     "What is firing, the alerting pipeline health, and the anomaly z-scores.",
                     time_from="now-6h")


if __name__ == "__main__":
    OUT.mkdir(exist_ok=True)
    for name, build in (("webmail-performance", performance),
                        ("webmail-infrastructure", infrastructure),
                        ("webmail-security", security),
                        ("webmail-loadtest", loadtest),
                        ("webmail-alerts", alerts)):
        path = OUT / f"{name}.json"
        path.write_text(json.dumps(build(), indent=2) + "\n")
        print(f"wrote {path}")
