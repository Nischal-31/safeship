"""Integration tests against an environment's public ALB after a release.

Usage: integration_test.py --stage staging --version <sha> --role-arn <arn>

Waits until the api reports the expected version, then checks health and an order round
trip through api, orders and notifier. Exits non-zero on the first failure.
"""
import argparse
import json
import time
import urllib.error
import urllib.request

import boto3

from prepare_deploy import assumed_session


def request(method: str, url: str, body: dict | None = None) -> tuple[int, object]:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={"content-type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        return e.code, None
    except (urllib.error.URLError, TimeoutError):
        return 0, None


def check(condition: bool, message: str) -> None:
    if not condition:
        raise SystemExit(f"FAIL: {message}")
    print(f"ok: {message}")


def wait_for_version(base: str, version: str, fetch=request, sleep=time.sleep, timeout: int = 300) -> None:
    waited = 0
    while True:
        status, body = fetch("GET", f"{base}/version")
        if status == 200 and body == {"version": version}:
            print(f"ok: serving {version}")
            return
        if waited >= timeout:
            raise SystemExit(f"FAIL: still serving {body} after {timeout}s, expected {version}")
        sleep(10)
        waited += 10


def run(base: str, version: str, fetch=request, sleep=time.sleep) -> None:
    wait_for_version(base, version, fetch, sleep)
    check(fetch("GET", f"{base}/health") == (200, {"status": "ok"}), "GET /health")
    status, order = fetch("POST", f"{base}/orders", {"item": "integration-test", "quantity": 1})
    check(status == 201 and order["item"] == "integration-test", "POST /orders creates an order")
    check(fetch("GET", f"{base}/orders/{order['id']}") == (200, order), "GET /orders/{id} returns it")
    check(fetch("POST", f"{base}/orders", {"item": "", "quantity": 0})[0] == 422, "invalid order is rejected")


def main() -> None:
    p = argparse.ArgumentParser()
    for arg in ("--stage", "--version", "--role-arn"):
        p.add_argument(arg, required=True)
    a = p.parse_args()
    elb = assumed_session(a.role_arn).client("elbv2")
    dns = elb.describe_load_balancers(Names=[f"safeship-{a.stage}"])["LoadBalancers"][0]["DNSName"]
    run(f"http://{dns}", a.version)


if __name__ == "__main__":
    main()
