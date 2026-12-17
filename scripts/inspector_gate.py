"""Fail the build when Amazon Inspector finds a CRITICAL vulnerability that has a fix.

Usage: inspector_gate.py <repository> <image-digest>

Waits for Inspector's first scan of the image to finish, then reads the findings from
Inspector itself. Any scan state other than a finished scan (inactive, unsupported, timed
out) fails the build too: the gate fails closed.

Why Inspector and not ECR's describe_image_scan_findings: ECR's copy lags. It reported
ACTIVE before the first scan, and later reported a completed scan with an empty list ten
seconds before the image's 6 fixable criticals showed up. Inspector's coverage marks the
image scanned (reason SUCCESSFUL, lastScannedAt) only once its findings exist.
"""
import sys
import time

import boto3


PENDING = {"PENDING_INITIAL_SCAN", "SCAN_IN_PROGRESS", "PENDING_REVIVAL_SCAN"}


def blocking(findings: list[dict]) -> list[dict]:
    # Only fixable criticals block: unfixed ones would stop every release with nothing to do.
    return [f for f in findings if f.get("severity") == "CRITICAL" and f.get("fixAvailable") == "YES"]


def scan_state(inspector, resource_id: str) -> str:
    """SCANNED, PENDING, or the reason Inspector gives for not scanning."""
    covered = inspector.list_coverage(
        filterCriteria={"resourceId": [{"comparison": "EQUALS", "value": resource_id}]}
    )["coveredResources"]
    if not covered:
        return "PENDING"
    status = covered[0]["scanStatus"]
    # A new image is INACTIVE/PENDING_INITIAL_SCAN until its first scan, not unscannable.
    if status["reason"] in PENDING:
        return "PENDING"
    if status["statusCode"] == "ACTIVE" and status["reason"] == "SUCCESSFUL":
        return "SCANNED" if covered[0].get("lastScannedAt") else "PENDING"
    return status["reason"]


def wait_for_findings(inspector, resource_id: str, digest: str, timeout: int = 900, poll: int = 15,
                      sleep=time.sleep) -> list[dict]:
    waited = 0
    while (state := scan_state(inspector, resource_id)) != "SCANNED":
        if state != "PENDING":
            raise SystemExit(f"Inspector did not scan {resource_id}: {state}: failing closed")
        if waited >= timeout:
            raise SystemExit(f"Inspector scan still pending after {timeout}s for {resource_id}: failing closed")
        sleep(poll)
        waited += poll
    pages = inspector.get_paginator("list_findings").paginate(filterCriteria={
        "ecrImageHash": [{"comparison": "EQUALS", "value": digest}],
        "findingStatus": [{"comparison": "EQUALS", "value": "ACTIVE"}],
    })
    return [f for p in pages for f in p["findings"]]


def describe(f: dict) -> str:
    vuln = f.get("packageVulnerabilityDetails", {})
    pkgs = ", ".join(
        f"{p.get('name')} {p.get('version')} (fixed in {p.get('fixedInVersion')})"
        for p in vuln.get("vulnerablePackages", [])
    )
    return f"{vuln.get('vulnerabilityId', f.get('title'))}: {pkgs}"


def main(repo: str, digest: str) -> int:
    session = boto3.session.Session()
    account = session.client("sts").get_caller_identity()["Account"]
    resource_id = f"arn:aws:ecr:{session.region_name}:{account}:repository/{repo}/{digest}"
    findings = wait_for_findings(session.client("inspector2"), resource_id, digest)
    counts: dict[str, int] = {}
    for f in findings:
        counts[f.get("severity", "UNKNOWN")] = counts.get(f.get("severity", "UNKNOWN"), 0) + 1
    print(f"{repo}@{digest}: {counts or 'no findings'}")
    bad = blocking(findings)
    for f in bad:
        print(f"BLOCKING {describe(f)}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:3]))
