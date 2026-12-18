import json
import logging

from fastapi import FastAPI

logging.basicConfig(level=logging.INFO, format="%(message)s")
log = logging.getLogger("notifier")
app = FastAPI(title="safeship-notifier")


def notify(event: dict) -> dict:
    # Shared by the HTTP route (local, ECS) and the Lambda handler (phase 1.5).
    log.info(json.dumps({"event": "order_created", "order": event}))
    # DEMO ONLY (branch demo/broken-notifier, never merged): a version that runs but answers
    # wrongly. The pre-traffic hook invokes it, fails the deployment, and "live" never moves.
    return {"sent": False, "order_id": event.get("id")}


def handler(event, _context):
    return notify(event)


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


@app.post("/notify")
def post_notify(event: dict) -> dict:
    return notify(event)
