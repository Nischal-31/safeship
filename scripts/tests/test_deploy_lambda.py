import json

import deploy_lambda as dl


class Lambda:
    def __init__(self, live, published):
        self.live, self.published, self.calls = live, published, []

    def update_function_code(self, **kw):
        self.calls.append(("update", kw))

    def get_waiter(self, name):
        return type("W", (), {"wait": lambda *a, **k: None})()

    def publish_version(self, **kw):
        return {"Version": self.published}

    def get_alias(self, **kw):
        return {"FunctionVersion": self.live}


class CodeDeploy:
    def __init__(self):
        self.requests = []

    def create_deployment(self, **kw):
        self.requests.append(kw)
        return {"deploymentId": "d-1"}


def test_release_shifts_live_alias_to_the_new_version_with_the_hook():
    lam, cd = Lambda(live="3", published="4"), CodeDeploy()
    assert dl.release(lam, cd, "production", "repo@sha256:aa") == "d-1"
    assert lam.calls == [("update", {"FunctionName": "safeship-production-notifier", "ImageUri": "repo@sha256:aa"})]
    req = cd.requests[0]
    assert req["deploymentGroupName"] == "safeship-notifier-production"
    spec = json.loads(req["revision"]["appSpecContent"]["content"])
    props = spec["Resources"][0]["notifier"]["Properties"]
    assert props == {"Name": "safeship-production-notifier", "Alias": "live", "CurrentVersion": "3", "TargetVersion": "4"}
    assert spec["Hooks"] == [{"BeforeAllowTraffic": "safeship-production-notifier-pre-traffic"}]


def test_release_skips_codedeploy_when_the_image_is_already_live():
    cd = CodeDeploy()
    assert dl.release(Lambda(live="4", published="4"), cd, "staging", "repo@sha256:aa") is None
    assert cd.requests == []
