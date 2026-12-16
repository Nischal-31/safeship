import json
import logging

from fastapi import FastAPI

logging.basicConfig(level=logging.INFO, format="%(message)s")
log = logging.getLogger("notifier")
app = FastAPI(title="safeship-notifier")


def notify(event: dict) -> dict:
    # Shared by the HTTP route (local, ECS) and the Lambda handler (phase 1.5).
    log.info(json.dumps({"event": "order_created", "order": event}))
    return {"sent": True, "order_id": event.get("id")}


def handler(event, _context):
    return notify(event)


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


@app.post("/notify")
def post_notify(event: dict) -> dict:
    return notify(event)
