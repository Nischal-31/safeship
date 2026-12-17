import pytest

import inspector_gate as gate


def finding(severity, fix):
    return {"severity": severity, "fixAvailable": fix,
            "packageVulnerabilityDetails": {"vulnerabilityId": "CVE-1", "vulnerablePackages": [
                {"name": "pkg", "version": "1.0", "fixedInVersion": "1.1"}]}}


class FakeInspector:
    """Returns the given coverage states one list_coverage call at a time: None is not yet
    covered, "SUCCESSFUL" is ACTIVE and scanned, anything else is INACTIVE with that reason
    (a new image really is INACTIVE/PENDING_INITIAL_SCAN until its first scan)."""

    def __init__(self, *states, findings=()):
        self.states, self.findings = list(states), list(findings)

    def list_coverage(self, filterCriteria):
        state = self.states.pop(0)
        if state is None:
            return {"coveredResources": []}
        code = "ACTIVE" if state == "SUCCESSFUL" else "INACTIVE"
        resource = {"scanStatus": {"statusCode": code, "reason": state}}
        if state == "SUCCESSFUL":
            resource["lastScannedAt"] = "t"
        return {"coveredResources": [resource]}

    def get_paginator(self, _name):
        return self

    def paginate(self, filterCriteria):
        assert filterCriteria["ecrImageHash"][0]["value"] == "d"
        return [{"findings": self.findings}]


def test_only_fixable_criticals_block():
    findings = [finding("CRITICAL", "YES"), finding("CRITICAL", "NO"), finding("HIGH", "YES"),
                finding("CRITICAL", "PARTIAL")]
    assert gate.blocking(findings) == [findings[0]]


def test_waits_until_inspector_has_scanned_the_image():
    # Regression: the gate twice signed an image with 6 fixable criticals because it read
    # ECR's copy of the findings before it caught up with Inspector.
    findings = [finding("HIGH", "YES"), finding("CRITICAL", "YES")]
    inspector = FakeInspector(None, "PENDING_INITIAL_SCAN", "SCAN_IN_PROGRESS", "SUCCESSFUL", findings=findings)
    assert gate.blocking(gate.wait_for_findings(inspector, "arn", "d", sleep=lambda _: None)) == [findings[1]]
    assert inspector.states == []


@pytest.mark.parametrize("reason", ["UNSUPPORTED_OS", "SCAN_ELIGIBILITY_EXPIRED", "INTERNAL_ERROR"])
def test_fails_closed_when_inspector_will_not_scan(reason):
    with pytest.raises(SystemExit):
        gate.wait_for_findings(FakeInspector(reason), "arn", "d", sleep=lambda _: None)


def test_fails_closed_on_timeout():
    with pytest.raises(SystemExit):
        gate.wait_for_findings(FakeInspector(*["PENDING_INITIAL_SCAN"] * 5), "arn", "d",
                               timeout=30, poll=15, sleep=lambda _: None)


def test_main_exit_code(monkeypatch):
    class Session:
        region_name = "us-east-1"

        def __init__(self, findings):
            self.findings = findings

        def client(self, name):
            if name == "sts":
                return type("Sts", (), {"get_caller_identity": lambda _self: {"Account": "1"}})()
            return FakeInspector("SUCCESSFUL", findings=self.findings)

    monkeypatch.setattr(gate.boto3.session, "Session", lambda: Session([finding("CRITICAL", "YES")]))
    assert gate.main("r", "d") == 1
    monkeypatch.setattr(gate.boto3.session, "Session", lambda: Session([finding("CRITICAL", "NO")]))
    assert gate.main("r", "d") == 0
