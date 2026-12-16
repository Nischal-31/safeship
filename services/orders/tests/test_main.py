import pytest
from fastapi.testclient import TestClient

from app import main


@pytest.fixture
def client(tmp_path):
    main.DB_PATH = str(tmp_path / "orders.db")
    with TestClient(main.app) as c:
        yield c


def test_create_then_get_and_list(client):
    r = client.post("/orders", json={"item": "book", "quantity": 2})
    assert r.status_code == 201
    order = r.json()
    assert order == {"id": 1, "item": "book", "quantity": 2}
    assert client.get("/orders/1").json() == order
    assert client.get("/orders").json() == [order]


def test_missing_order_is_404(client):
    assert client.get("/orders/99").status_code == 404


@pytest.mark.parametrize("body", [{"item": "", "quantity": 1}, {"item": "x", "quantity": 0}, {"item": "x"}])
def test_invalid_order_is_422(client, body):
    assert client.post("/orders", json=body).status_code == 422


def test_sql_injection_is_stored_as_text(client):
    evil = "x'); DROP TABLE orders; --"
    client.post("/orders", json={"item": evil, "quantity": 1})
    assert client.get("/orders").json()[0]["item"] == evil
