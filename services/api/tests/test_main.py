import json

import httpx
from botocore.exceptions import ClientError
from fastapi.testclient import TestClient

from app import main

client = TestClient(main.app)
ORDER = {"id": 1, "item": "book", "quantity": 2}


def fake_backends(orders_status=201, notify_status=200, fail=False):
    calls = []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(req.url.path)
        if fail:
            raise httpx.ConnectError("down")
        if req.url.path == "/notify":
            return httpx.Response(notify_status, json={"sent": True})
        return httpx.Response(orders_status, json=ORDER if orders_status < 400 else {"detail": "bad"})

    main.http = httpx.Client(transport=httpx.MockTransport(handler))
    return calls


def test_health():
    assert client.get("/health").json() == {"status": "ok"}


def test_version_defaults_to_dev():
    assert client.get("/version").json() == {"version": "dev"}


def test_create_order_calls_orders_then_notifier():
    calls = fake_backends()
    r = client.post("/orders", json={"item": "book", "quantity": 2})
    assert r.status_code == 201 and r.json() == ORDER
    assert calls == ["/orders", "/notify"]


def test_notifier_down_does_not_fail_order():
    fake_backends(notify_status=500)
    assert client.post("/orders", json={"item": "book", "quantity": 2}).status_code == 201


def test_orders_client_error_passes_through():
    fake_backends(orders_status=422)
    assert client.post("/orders", json={"item": ""}).status_code == 422


def test_orders_down_returns_502():
    fake_backends(fail=True)
    assert client.get("/orders").status_code == 502


def test_notifier_lambda_is_invoked_asynchronously(monkeypatch):
    fake_backends()
    invokes = []

    class Lambda:
        def invoke(self, **kwargs):
            invokes.append(kwargs)

    monkeypatch.setattr(main, "NOTIFIER_FUNCTION", "arn:aws:lambda:us-east-1:1:function:safeship-notifier:live")
    monkeypatch.setattr(main, "lambda_client", Lambda())
    assert client.post("/orders", json={"item": "book", "quantity": 2}).status_code == 201
    assert invokes[0]["InvocationType"] == "Event"
    assert invokes[0]["FunctionName"].endswith(":live")
    assert json.loads(invokes[0]["Payload"]) == ORDER


def test_notifier_lambda_failure_does_not_fail_order(monkeypatch):
    fake_backends()

    class Lambda:
        def invoke(self, **kwargs):
            raise ClientError({"Error": {"Code": "ResourceNotFoundException"}}, "Invoke")

    monkeypatch.setattr(main, "NOTIFIER_FUNCTION", "f")
    monkeypatch.setattr(main, "lambda_client", Lambda())
    assert client.post("/orders", json={"item": "book", "quantity": 2}).status_code == 201
