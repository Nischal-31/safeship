"""CodeDeploy BeforeAllowTraffic hook for the notifier Lambda function.

Invokes the version CodeDeploy is about to shift traffic to with a test order, and fails
the deployment (so the alias never moves) unless that version answers as expected.
"""
import json
import os

import boto3

TEST_ORDER = {"id": 0, "item": "pre-traffic-check", "quantity": 1}


def target_version(versions: list[str]) -> str:
    # The newest published version: both deploy paths (scripts/deploy_lambda.py and a CDK
    # alias update) publish it just before starting the deployment. GetDeployment does not
    # return the AppSpec content, so it cannot be read from there.
    return str(max(int(v) for v in versions if v != "$LATEST"))


def published_versions(lam, function: str) -> list[str]:
    pages = lam.get_paginator("list_versions_by_function").paginate(FunctionName=function)
    return [v["Version"] for page in pages for v in page["Versions"]]


def healthy(response: dict) -> bool:
    if response.get("FunctionError"):
        return False
    return json.loads(response["Payload"].read()) == {"sent": True, "order_id": TEST_ORDER["id"]}


def handler(event, _context):
    codedeploy, lam = boto3.client("codedeploy"), boto3.client("lambda")
    deployment_id = event["DeploymentId"]
    function = os.environ["FUNCTION_NAME"]
    status = "Failed"
    try:
        version = target_version(published_versions(lam, function))
        response = lam.invoke(FunctionName=function, Qualifier=version, Payload=json.dumps(TEST_ORDER).encode())
        if healthy(response):
            status = "Succeeded"
        print(json.dumps({"deployment": deployment_id, "version": version, "status": status}))
    finally:
        # Always report back: without a status CodeDeploy waits for the hook to time out.
        codedeploy.put_lifecycle_event_hook_execution_status(
            deploymentId=deployment_id,
            lifecycleEventHookExecutionId=event["LifecycleEventHookExecutionId"],
            status=status,
        )
