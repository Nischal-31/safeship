import io
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "hooks"))
import notifier_pre_traffic as hook  # noqa: E402


def response(payload, error=None):
    r = {"Payload": io.BytesIO(json.dumps(payload).encode())}
    if error:
        r["FunctionError"] = error
    return r


def test_target_version_comes_from_the_appspec():
    content = json.dumps({"Resources": [{"notifier": {"Properties": {"CurrentVersion": "3", "TargetVersion": "4"}}}]})
    assert hook.target_version(content) == "4"


def test_only_the_expected_answer_is_healthy():
    assert hook.healthy(response({"sent": True, "order_id": 0}))
    assert not hook.healthy(response({"sent": False, "order_id": 0}))
    assert not hook.healthy(response({"errorMessage": "boom"}, error="Unhandled"))
