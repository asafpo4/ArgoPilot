"""Tests of the audit gate: both report formats, exit codes 0/1/2, lookup mocked.

No test reaches the network: urlopen is replaced in every test (autouse
fixture), and the ones that need a GitHub answer give it a fake one.
"""

from __future__ import annotations

import io
import json
import sys
import urllib.error
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

import audit_gate  # noqa: E402

FIXTURES = HERE.parent / "fixtures"
ADVISORIES = FIXTURES / "advisories"


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("the test tried to reach the network")

    monkeypatch.setattr(audit_gate.urllib.request, "urlopen", refuse)


def fake_github(monkeypatch, records: dict[str, dict], seen: list | None = None):
    """Answer GitHub advisory requests from `records`; unknown ids give 404."""

    def urlopen(req, timeout=None):
        ghsa = req.full_url.rsplit("/", 1)[-1]
        if seen is not None:
            seen.append(req)
        if ghsa not in records:
            raise urllib.error.HTTPError(req.full_url, 404, "Not Found", {}, None)
        return io.BytesIO(json.dumps(records[ghsa]).encode())

    monkeypatch.setattr(audit_gate.urllib.request, "urlopen", urlopen)


def uv_report(*vulns: dict) -> dict:
    return {
        "schema": {"version": "preview"},
        "summary": {"audited_packages": 3, "vulnerabilities": len(vulns), "adverse_statuses": 0},
        "vulnerabilities": list(vulns),
        "adverse_statuses": [],
    }


def uv_finding(fid: str, aliases=(), name="demo", version="1.0") -> dict:
    return {"dependency": {"name": name, "version": version}, "id": fid, "display_id": fid,
            "aliases": list(aliases), "summary": "demo", "description": "", "link": "",
            "fix_versions": [], "published": "", "modified": ""}


def run(tmp_path, report: dict, *extra: str) -> int:
    path = tmp_path / "report.json"
    path.write_text(json.dumps(report))
    return audit_gate.main([str(path), *extra])


# --- npm ---


def test_npm_critical_fixture_fails():
    assert audit_gate.main([str(FIXTURES / "npm-critical.json")]) == 1


def test_npm_high_fixture_passes(capsys):
    assert audit_gate.main([str(FIXTURES / "npm-high.json")]) == 0
    out = capsys.readouterr().out
    # every finding is printed, also the allowed ones
    assert "url-pattern-match" in out and "deep-merge-lite" in out and "router-kit" in out


def test_npm_error_report_is_unusable(tmp_path):
    assert run(tmp_path, {"error": {"code": "ENOTFOUND", "summary": "no registry"}}) == 2


def test_npm_metadata_mismatch_is_unusable(tmp_path):
    report = json.loads((FIXTURES / "npm-high.json").read_text())
    report["metadata"]["vulnerabilities"]["critical"] = 1
    assert run(tmp_path, report) == 2


def test_npm_cvss_alone_makes_critical(tmp_path):
    report = json.loads((FIXTURES / "npm-high.json").read_text())
    report["vulnerabilities"]["url-pattern-match"]["via"][0]["cvss"]["score"] = 9.0
    assert run(tmp_path, report) == 1


# --- uv, offline fixtures ---


@pytest.mark.parametrize(
    ("fixture", "code"),
    [("uv-critical-label.json", 1), ("uv-critical-cvss.json", 1), ("uv-high.json", 0)],
)
def test_uv_fixtures(fixture, code):
    assert audit_gate.main([str(FIXTURES / fixture), "--advisory-dir", str(ADVISORIES)]) == code


def test_uv_clean_report_passes(tmp_path):
    assert run(tmp_path, uv_report()) == 0


def test_uv_missing_advisory_file_is_unusable(tmp_path, capsys):
    report = uv_report(uv_finding("GHSA-2222-3333-4444"))
    assert run(tmp_path, report, "--advisory-dir", str(ADVISORIES)) == 2
    assert "WARNING" in capsys.readouterr().out


def test_uv_summary_mismatch_is_unusable(tmp_path):
    report = uv_report(uv_finding("GHSA-2222-3333-4444"))
    report["summary"]["vulnerabilities"] = 0
    assert run(tmp_path, report) == 2


# --- uv, GitHub lookup mocked ---


def advisory(severity, v3=0.0, v4=None):
    return {"severity": severity, "cvss": {"score": v3},
            "cvss_severities": {"cvss_v3": {"score": v3}, "cvss_v4": {"score": v4}}}


def test_uv_lookup_uses_the_highest_score_v4_included(tmp_path, monkeypatch, capsys):
    # Like GHSA-ghv9-86vm-4v8m: cvss_v3 0.0, cvss_v4 9.2. Label high, so only the score decides.
    fake_github(monkeypatch, {"GHSA-ghv9-86vm-4v8m": advisory("high", v3=0.0, v4=9.2)})
    assert run(tmp_path, uv_report(uv_finding("GHSA-ghv9-86vm-4v8m"))) == 1
    assert "cvss=9.2" in capsys.readouterr().out


def test_uv_lookup_high_passes(tmp_path, monkeypatch):
    fake_github(monkeypatch, {"GHSA-2222-3333-4444": advisory("high", v3=8.9, v4=8.7)})
    assert run(tmp_path, uv_report(uv_finding("GHSA-2222-3333-4444"))) == 0


def test_uv_pysec_id_is_looked_up_by_its_ghsa_alias_once(tmp_path, monkeypatch):
    seen: list = []
    fake_github(monkeypatch, {"GHSA-2222-3333-4444": advisory("critical")}, seen)
    report = uv_report(
        uv_finding("GHSA-2222-3333-4444", ["PYSEC-2026-1"]),
        uv_finding("PYSEC-2026-1", ["CVE-2026-1", "GHSA-2222-3333-4444"]),
    )
    assert run(tmp_path, report) == 1
    assert len(seen) == 1  # the same advisory is fetched once


def test_uv_lookup_failure_is_unusable(tmp_path, monkeypatch, capsys):
    fake_github(monkeypatch, {})  # every id: 404
    assert run(tmp_path, uv_report(uv_finding("GHSA-2222-3333-4444"))) == 2
    out = capsys.readouterr().out
    assert "WARNING: severity lookup failed" in out and "404" in out


def test_uv_network_down_is_unusable(tmp_path, monkeypatch):
    def down(*args, **kwargs):
        raise urllib.error.URLError("network unreachable")

    monkeypatch.setattr(audit_gate.urllib.request, "urlopen", down)
    assert run(tmp_path, uv_report(uv_finding("GHSA-2222-3333-4444"))) == 2


def test_uv_advisory_without_severity_is_unusable(tmp_path, monkeypatch):
    fake_github(monkeypatch, {"GHSA-2222-3333-4444": advisory("unknown", v3=0.0)})
    assert run(tmp_path, uv_report(uv_finding("GHSA-2222-3333-4444"))) == 2


def test_uv_id_with_no_ghsa_is_unusable(tmp_path):
    assert run(tmp_path, uv_report(uv_finding("PYSEC-2026-9", ["CVE-2026-9"]))) == 2


def test_uv_known_critical_wins_over_an_unknown(tmp_path, monkeypatch):
    fake_github(monkeypatch, {"GHSA-2222-3333-4444": advisory("critical")})
    report = uv_report(uv_finding("GHSA-2222-3333-4444"), uv_finding("GHSA-5555-6666-7777"))
    assert run(tmp_path, report) == 1


def test_github_token_is_sent_when_set(tmp_path, monkeypatch):
    seen: list = []
    fake_github(monkeypatch, {"GHSA-2222-3333-4444": advisory("low", v3=3.1)}, seen)
    monkeypatch.setenv("GITHUB_TOKEN", "t0ken")
    assert run(tmp_path, uv_report(uv_finding("GHSA-2222-3333-4444"))) == 0
    assert seen[0].get_header("Authorization") == "Bearer t0ken"


# --- input handling ---


def test_reads_stdin(monkeypatch):
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(uv_report())))
    assert audit_gate.main(["-"]) == 0


@pytest.mark.parametrize("text", ["not json", "[]", "{}"])
def test_unusable_input(tmp_path, text):
    path = tmp_path / "report.json"
    path.write_text(text)
    assert audit_gate.main([str(path)]) == 2


def test_missing_file_is_unusable(tmp_path):
    assert audit_gate.main([str(tmp_path / "nope.json")]) == 2
