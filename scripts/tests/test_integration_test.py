import pytest

import integration_test as it

ORDER = {"id": 1, "item": "integration-test", "quantity": 1}


def fake(responses):
    calls = []

    def fetch(method, url, body=None):
        calls.append((method, url.split("http://alb", 1)[1]))
        key = (method, calls[-1][1])
        value = responses[key]
        return value.pop(0) if isinstance(value, list) else value
    return fetch, calls


def healthy(version_responses):
    return {
        ("GET", "/version"): version_responses,
        ("GET", "/health"): (200, {"status": "ok"}),
        ("POST", "/orders"): [(201, ORDER), (422, None)],
        ("GET", "/orders/1"): (200, ORDER),
    }


def test_passes_once_new_version_is_live():
    fetch, calls = fake(healthy([(200, {"version": "old"}), (0, None), (200, {"version": "abc"})]))
    it.run("http://alb", "abc", fetch=fetch, sleep=lambda _: None)
    assert ("GET", "/orders/1") in calls


def test_fails_when_new_version_never_arrives():
    fetch, _ = fake(healthy((200, {"version": "old"})))
    with pytest.raises(SystemExit):
        it.run("http://alb", "abc", fetch=fetch, sleep=lambda _: None)


def test_fails_when_order_round_trip_breaks():
    responses = healthy([(200, {"version": "abc"})])
    responses[("POST", "/orders")] = [(502, None)]
    fetch, _ = fake(responses)
    with pytest.raises(SystemExit):
        it.run("http://alb", "abc", fetch=fetch, sleep=lambda _: None)
