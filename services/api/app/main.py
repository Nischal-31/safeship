import json
import logging
import os

import boto3
import httpx
from botocore.exceptions import BotoCoreError, ClientError
from fastapi import Body, FastAPI, HTTPException

app = FastAPI(title="safeship-api")


# DEMO ONLY (branch demo/slow-api, never merged): a bad release that answers correctly but
# slowly, so tests pass and only the p95 latency alarm can stop it during the canary.
@app.middleware("http")
async def slow(request, call_next):
    import asyncio
    if request.url.path not in ("/health", "/version"):
        await asyncio.sleep(1.5)
    return await call_next(request)
log = logging.getLogger("api")
VERSION = os.getenv("APP_VERSION", "dev")
ORDERS_URL = os.getenv("ORDERS_URL", "http://orders:8000")
NOTIFIER_URL = os.getenv("NOTIFIER_URL", "http://notifier:8000")
# In AWS the notifier is a Lambda function (its "live" alias); locally it is an HTTP service.
NOTIFIER_FUNCTION = os.getenv("NOTIFIER_FUNCTION")
# Retries only failed connections (the request never reached orders, so even a POST is
# safe to retry): covers an orders task that is stopping during a rolling deployment.
http = httpx.Client(timeout=3.0, transport=httpx.HTTPTransport(retries=2))
lambda_client = boto3.client("lambda") if NOTIFIER_FUNCTION else None


@app.get("/health")
def health() -> dict:
    # Target for the ALB health check and CodeDeploy hooks.
    return {"status": "ok"}


@app.get("/version")
def version() -> dict:
    # Lets the canary step confirm which build is serving traffic.
    return {"version": VERSION}


@app.get("/orders")
def list_orders():
    return _orders("GET", "/orders")


@app.get("/orders/{order_id}")
def get_order(order_id: int):
    return _orders("GET", f"/orders/{order_id}")


@app.post("/orders", status_code=201)
def create_order(order: dict = Body(...)):
    # The orders service validates the body; its 422 is passed back unchanged.
    created = _orders("POST", "/orders", json=order)
    try:
        _notify(created)
    except (httpx.HTTPError, BotoCoreError, ClientError):
        # Notification is best effort: a down notifier must not fail the order.
        log.warning("notify failed for order %s", created.get("id"))
    return created


def _notify(order: dict) -> None:
    if lambda_client:
        # Asynchronous: Lambda queues the event and retries failures itself.
        lambda_client.invoke(
            FunctionName=NOTIFIER_FUNCTION, InvocationType="Event", Payload=json.dumps(order).encode(),
        )
    else:
        http.post(f"{NOTIFIER_URL}/notify", json=order).raise_for_status()


def _orders(method: str, path: str, **kwargs):
    try:
        r = http.request(method, f"{ORDERS_URL}{path}", **kwargs)
    except httpx.HTTPError:
        raise HTTPException(502, "orders service unavailable")
    if r.status_code >= 500:
        raise HTTPException(502, "orders service error")
    if r.status_code >= 400:
        raise HTTPException(r.status_code, r.json().get("detail"))
    return r.json()
