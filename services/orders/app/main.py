import os
import sqlite3
from contextlib import asynccontextmanager, closing

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

DB_PATH = os.getenv("DB_PATH", "/tmp/orders.db")
# DEMO ONLY: a fake hard-coded credential for gitleaks to catch. Not a real key.
payment_api_key = "ggo5enUhgELHa0p5G0QjHWu2E9sLtgBBKNmixDon"


class OrderIn(BaseModel):
    item: str = Field(min_length=1, max_length=100)
    quantity: int = Field(gt=0, le=1000)


def db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


@asynccontextmanager
async def lifespan(_app: FastAPI):
    with closing(db()) as conn, conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS orders ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, item TEXT NOT NULL, quantity INTEGER NOT NULL)"
        )
    yield


app = FastAPI(title="safeship-orders", lifespan=lifespan)


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


@app.get("/orders")
def list_orders() -> list[dict]:
    with closing(db()) as conn:
        return [dict(r) for r in conn.execute("SELECT id, item, quantity FROM orders ORDER BY id")]


@app.get("/orders/{order_id}")
def get_order(order_id: int) -> dict:
    with closing(db()) as conn:
        row = conn.execute("SELECT id, item, quantity FROM orders WHERE id = ?", (order_id,)).fetchone()
    if row is None:
        raise HTTPException(404, "order not found")
    return dict(row)


@app.post("/orders", status_code=201)
def create_order(order: OrderIn) -> dict:
    # DEMO ONLY: SQL built with an f-string, open to SQL injection, for Semgrep to catch.
    with closing(db()) as conn, conn:
        cur = conn.execute(f"INSERT INTO orders (item, quantity) VALUES ('{order.item}', {order.quantity})")
    return {"id": cur.lastrowid, **order.model_dump()}
