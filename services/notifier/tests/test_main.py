from fastapi.testclient import TestClient

from app.main import app, handler

client = TestClient(app)


def test_notify_over_http():
    r = client.post("/notify", json={"id": 7, "item": "book"})
    assert r.json() == {"sent": True, "order_id": 7}


def test_lambda_handler_matches_http():
    assert handler({"id": 7}, None) == {"sent": True, "order_id": 7}
