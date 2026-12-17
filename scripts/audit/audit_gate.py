#!/usr/bin/env python3
"""Dependency audit gate: fail only on critical findings.

Reads an audit report (a file path, or stdin when the path is "-" or missing),
prints every finding, and exits:
  0  no critical finding (other findings are printed and allowed)
  1  at least one critical finding
  2  the report is unusable: unreadable, unknown format, an error report,
     or a finding whose severity could not be looked up (and none is critical)

A finding is critical when its GHSA severity label is "critical", or its
highest CVSS score (v3 or v4) is 9.0 or above.

Formats:
  npm  npm audit --json (npm v7 and later). Each advisory carries its GHSA
       severity label and, when known, a CVSS score.
  uv   uv audit --output-format json (schema "preview", uv 0.13). uv gives
       only advisory ids, no severity, so each finding is looked up in the
       GitHub advisory API by its GHSA id (the id itself, or the GHSA alias
       of a PYSEC id). Set GITHUB_TOKEN to raise the API rate limit.

--advisory-dir DIR reads GitHub advisory records from DIR/<GHSA id>.json
instead of the network. CI uses it for the fixtures, so the fixture checks
never touch the network.

Standard library only, so it runs in CI without installs.

To support another tool, write a parser (report, lookup) -> list of Finding,
or None when the report is not in its format, and list it in PARSERS.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

CRITICAL_CVSS = 9.0
GITHUB_ADVISORY_URL = "https://api.github.com/advisories/{id}"
LOOKUP_TIMEOUT = 15  # seconds per request


class ReportError(Exception):
    """The report is unreadable, an error report, or in no known format."""


class LookupFailed(Exception):
    """An advisory's severity could not be found."""


@dataclass
class Finding:
    package: str
    severity: str  # lower case: info, low, moderate/medium, high, critical, unknown
    advisory_id: str
    title: str
    cvss: float | None = None
    unresolved: str = ""  # why the severity is unknown, when the lookup failed

    @property
    def critical(self) -> bool:
        if self.severity == "critical":
            return True
        return self.cvss is not None and self.cvss >= CRITICAL_CVSS


# --- advisory lookup (GitHub advisory API record shape) ---

Lookup = Callable[[str], dict]


def github_lookup(ghsa_id: str) -> dict:
    req = urllib.request.Request(
        GITHUB_ADVISORY_URL.format(id=urllib.request.quote(ghsa_id, safe="")),
        headers={"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"},
    )
    token = os.environ.get("GITHUB_TOKEN")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=LOOKUP_TIMEOUT) as resp:
            return json.load(resp)
    except (OSError, ValueError) as exc:  # URLError and HTTPError are OSError
        raise LookupFailed(f"GitHub advisory API, {ghsa_id}: {exc}") from exc


def dir_lookup(directory: Path) -> Lookup:
    def lookup(ghsa_id: str) -> dict:
        path = directory / f"{ghsa_id}.json"
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise LookupFailed(f"advisory file {path}: {exc}") from exc

    return lookup


def severity_from_advisory(record: dict) -> tuple[str | None, float | None]:
    """The label and the highest CVSS score (v3, v4 or legacy) in a record."""
    label = record.get("severity")
    label = label.lower() if isinstance(label, str) and label.lower() != "unknown" else None
    scores = []
    for block in [record.get("cvss"), *(record.get("cvss_severities") or {}).values()]:
        score = (block or {}).get("score")
        if isinstance(score, (int, float)) and score > 0:  # 0.0 means "no score"
            scores.append(float(score))
    return label, (max(scores) if scores else None)


def ghsa_id_of(finding: dict) -> str | None:
    fid = str(finding.get("id", ""))
    if fid.startswith("GHSA-"):
        return fid
    return next((a for a in finding.get("aliases") or [] if str(a).startswith("GHSA-")), None)


# --- parsers ---


def _advisory_id(url: str, source: Any) -> str:
    """Take the GHSA id from the advisory URL, else the npm source number."""
    tail = url.rstrip("/").rsplit("/", 1)[-1] if url else ""
    if tail.startswith("GHSA-"):
        return tail
    return str(source) if source is not None else "-"


def parse_npm(report: Any, lookup: Lookup) -> list[Finding] | None:
    """npm audit --json, npm v7 and later (auditReportVersion 2)."""
    if not isinstance(report, dict):
        return None
    if "error" in report and "vulnerabilities" not in report:
        # npm writes {"error": {...}} when it cannot reach the registry.
        raise ReportError(f"npm audit failed: {json.dumps(report['error'])}")
    vulns = report.get("vulnerabilities")
    meta = report.get("metadata", {})
    if not isinstance(vulns, dict) or "vulnerabilities" not in meta:
        return None

    findings: list[Finding] = []
    for name, entry in vulns.items():
        severity = str(entry.get("severity", "unknown")).lower()
        advisories = [v for v in entry.get("via", []) if isinstance(v, dict)]
        for adv in advisories:
            score = (adv.get("cvss") or {}).get("score")
            # npm writes score 0 when the advisory has no CVSS score.
            findings.append(
                Finding(
                    package=adv.get("name", name),
                    severity=str(adv.get("severity", severity)).lower(),
                    advisory_id=_advisory_id(adv.get("url", ""), adv.get("source")),
                    title=adv.get("title", ""),
                    cvss=float(score) if score else None,
                )
            )
        if not advisories:
            # Only affected through other packages: their advisories are listed
            # under their own names. Keep this entry so every package is printed.
            via = ", ".join(str(v) for v in entry.get("via", []))
            findings.append(
                Finding(package=name, severity=severity, advisory_id="-", title=f"through {via}")
            )

    # Cross-check against npm's own totals so a report we misread cannot pass.
    counted = meta["vulnerabilities"].get("critical", 0)
    if counted and not any(f.critical for f in findings):
        raise ReportError(f"metadata says {counted} critical, but no critical finding was parsed")
    return findings


def parse_uv(report: Any, lookup: Lookup) -> list[Finding] | None:
    """uv audit --output-format json (schema version "preview", uv 0.13)."""
    if not isinstance(report, dict):
        return None
    vulns = report.get("vulnerabilities")
    summary = report.get("summary")
    if "schema" not in report or not isinstance(vulns, list) or not isinstance(summary, dict):
        return None
    if summary.get("vulnerabilities") != len(vulns):
        raise ReportError(
            f"summary says {summary.get('vulnerabilities')} vulnerabilities, report lists {len(vulns)}"
        )

    cache: dict[str, tuple[str | None, float | None, str]] = {}
    findings: list[Finding] = []
    for v in vulns:
        dep = v.get("dependency") or {}
        ghsa = ghsa_id_of(v)
        if ghsa is None:
            result = (None, None, "no GHSA id or alias to look up")
        elif ghsa in cache:
            result = cache[ghsa]
        else:
            try:
                label, score = severity_from_advisory(lookup(ghsa))
                why = "" if (label or score is not None) else f"{ghsa} has no severity or score"
                result = (label, score, why)
            except LookupFailed as exc:
                result = (None, None, str(exc))
            cache[ghsa] = result
        label, score, why = result
        findings.append(
            Finding(
                package=f"{dep.get('name', '?')}=={dep.get('version', '?')}",
                severity=label or "unknown",
                advisory_id=str(v.get("id", "-")),
                title=str(v.get("summary") or ""),
                cvss=score,
                unresolved=why,
            )
        )
    for status in report.get("adverse_statuses") or []:
        # Yanked or otherwise flagged releases: printed, never critical.
        findings.append(
            Finding(
                package=str((status.get("dependency") or {}).get("name", "?")),
                severity="info",
                advisory_id="-",
                title="adverse status: " + json.dumps(status),
            )
        )
    return findings


PARSERS: list[tuple[str, Callable[[Any, Lookup], list[Finding] | None]]] = [
    ("npm", parse_npm),
    ("uv", parse_uv),
]


def evaluate(report: Any, lookup: Lookup) -> tuple[str, list[Finding]]:
    for fmt, parser in PARSERS:
        findings = parser(report, lookup)
        if findings is not None:
            return fmt, findings
    raise ReportError("unknown report format")


ORDER = ["critical", "high", "moderate", "medium", "low", "info", "unknown"]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("report", nargs="?", default="-", help="report path, or - for stdin")
    ap.add_argument("--advisory-dir", type=Path, help="read advisories from here, not the network")
    args = ap.parse_args(argv)
    lookup = dir_lookup(args.advisory_dir) if args.advisory_dir else github_lookup

    try:
        if args.report == "-":
            text = sys.stdin.read()
        else:
            with open(args.report, encoding="utf-8") as fh:
                text = fh.read()
        fmt, findings = evaluate(json.loads(text), lookup)
    except (OSError, json.JSONDecodeError, ReportError) as exc:
        print(f"audit gate: cannot use report {args.report}: {exc}", file=sys.stderr)
        return 2

    def rank(f: Finding) -> tuple:
        sev = ORDER.index(f.severity) if f.severity in ORDER else len(ORDER)
        return (not f.critical, sev, f.package)

    findings.sort(key=rank)
    print(f"audit gate: {fmt} report {args.report}, {len(findings)} finding(s)")
    for f in findings:
        mark = "CRITICAL" if f.critical else ("UNKNOWN " if f.unresolved else "allowed ")
        score = f" cvss={f.cvss:g}" if f.cvss is not None else ""
        print(f"  [{mark}] {f.package}  {f.severity}{score}  {f.advisory_id}  {f.title}")
        if f.unresolved:
            print(f"             WARNING: severity lookup failed: {f.unresolved}")

    critical = [f for f in findings if f.critical]
    unresolved = [f for f in findings if f.unresolved]
    if critical:
        print(f"audit gate: FAIL, {len(critical)} critical finding(s)")
        return 1
    if unresolved:
        print(
            f"audit gate: UNUSABLE, severity unknown for {len(unresolved)} finding(s);"
            " cannot prove none is critical"
        )
        return 2
    print("audit gate: PASS, no critical finding")
    return 0


if __name__ == "__main__":
    sys.exit(main())
