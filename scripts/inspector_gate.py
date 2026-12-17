"""Fail the build when Amazon Inspector finds a CRITICAL vulnerability that has a fix.

Usage: inspector_gate.py <repository> <image-digest>

Waits for ECR enhanced scanning to finish. Any scan state other than a finished scan
(failed, unsupported, timed out) fails the build too: the gate fails closed.

"Finished" means ECR reports imageScanCompletedAt. With continuous scanning the status is
ACTIVE from the moment the image is pushed, before the first scan has run, so the status
alone is not enough: reading findings then returns a partial list.
"""
import sys
import time

import boto3

READY = {"COMPLETE", "ACTIVE"}
FAILED = {"FAILED", "UNSUPPORTED_IMAGE", "FINDINGS_UNAVAILABLE", "SCAN_ELIGIBILITY_EXPIRED"}


def blocking(findings: list[dict]) -> list[dict]:
    # Only fixable criticals block: unfixed ones would stop every release with nothing to do.
    return [f for f in findings if f.get("severity") == "CRITICAL" and f.get("fixAvailable") == "YES"]


def wait_for_findings(ecr, repo: str, digest: str, timeout: int = 900, poll: int = 15, sleep=time.sleep) -> list[dict]:
    waited = 0
    while True:
        try:
            pages = list(ecr.get_paginator("describe_image_scan_findings").paginate(
                repositoryName=repo, imageId={"imageDigest": digest}
            ))
            status = pages[0]["imageScanStatus"]["status"]
        except ecr.exceptions.ScanNotFoundException:
            status = "PENDING"
        if status in READY and pages[0].get("imageScanFindings", {}).get("imageScanCompletedAt"):
            return [f for p in pages for f in p.get("imageScanFindings", {}).get("enhancedFindings", [])]
        if status in FAILED:
            raise SystemExit(f"Inspector scan {status} for {repo}@{digest}: failing closed")
        if waited >= timeout:
            raise SystemExit(f"Inspector scan still {status} after {timeout}s for {repo}@{digest}: failing closed")
        sleep(poll)
        waited += poll


def describe(f: dict) -> str:
    vuln = f.get("packageVulnerabilityDetails", {})
    pkgs = ", ".join(
        f"{p.get('name')} {p.get('version')} (fixed in {p.get('fixedInVersion')})"
        for p in vuln.get("vulnerablePackages", [])
    )
    return f"{vuln.get('vulnerabilityId', f.get('title'))}: {pkgs}"


def main(repo: str, digest: str) -> int:
    findings = wait_for_findings(boto3.client("ecr"), repo, digest)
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
