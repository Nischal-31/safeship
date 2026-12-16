import pytest

import inspector_gate as gate


def finding(severity, fix):
    return {"severity": severity, "fixAvailable": fix,
            "packageVulnerabilityDetails": {"vulnerabilityId": "CVE-1", "vulnerablePackages": [
                {"name": "pkg", "version": "1.0", "fixedInVersion": "1.1"}]}}


class ScanNotFound(Exception):
    pass


class FakeEcr:
    """Returns the given scan states one call at a time."""

    class exceptions:
        ScanNotFoundException = ScanNotFound

    def __init__(self, *states, findings=()):
        self.states, self.findings = list(states), list(findings)

    def get_paginator(self, _name):
        return self

    def paginate(self, **_kwargs):
        state = self.states.pop(0)
        if state is None:
            raise ScanNotFound()
        return [{"imageScanStatus": {"status": state},
                 "imageScanFindings": {"enhancedFindings": self.findings}}]


def test_only_fixable_criticals_block():
    findings = [finding("CRITICAL", "YES"), finding("CRITICAL", "NO"), finding("HIGH", "YES"),
                finding("CRITICAL", "PARTIAL")]
    assert gate.blocking(findings) == [findings[0]]


def test_waits_until_scan_finishes():
    ecr = FakeEcr(None, "IN_PROGRESS", "ACTIVE", findings=[finding("HIGH", "YES")])
    assert gate.wait_for_findings(ecr, "r", "d", sleep=lambda _: None) == [finding("HIGH", "YES")]


@pytest.mark.parametrize("state", ["FAILED", "UNSUPPORTED_IMAGE", "FINDINGS_UNAVAILABLE"])
def test_fails_closed_when_scan_fails(state):
    with pytest.raises(SystemExit):
        gate.wait_for_findings(FakeEcr(state), "r", "d", sleep=lambda _: None)


def test_fails_closed_on_timeout():
    with pytest.raises(SystemExit):
        gate.wait_for_findings(FakeEcr(*["PENDING"] * 5), "r", "d", timeout=30, poll=15, sleep=lambda _: None)


def test_main_exit_code(monkeypatch):
    monkeypatch.setattr(gate.boto3, "client", lambda _name: FakeEcr("COMPLETE", findings=[finding("CRITICAL", "YES")]))
    assert gate.main("r", "d") == 1
    monkeypatch.setattr(gate.boto3, "client", lambda _name: FakeEcr("COMPLETE", findings=[finding("CRITICAL", "NO")]))
    assert gate.main("r", "d") == 0
