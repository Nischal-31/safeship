"""CodeDeploy BeforeAllowTraffic hook for the notifier Lambda function.

Invokes the version CodeDeploy is about to shift traffic to with a test order, and fails
the deployment (so the alias never moves) unless that version answers as expected.
"""
import json
import os

import boto3

TEST_ORDER = {"id": 0, "item": "pre-traffic-check", "quantity": 1}


def target_version(appspec_content: str) -> str:
    resource = next(iter(json.loads(appspec_content)["Resources"][0].values()))
    return str(resource["Properties"]["TargetVersion"])


def healthy(response: dict) -> bool:
    if response.get("FunctionError"):
        return False
    return json.loads(response["Payload"].read()) == {"sent": True, "order_id": TEST_ORDER["id"]}


def handler(event, _context):
    codedeploy = boto3.client("codedeploy")
    deployment_id = event["DeploymentId"]
    status = "Failed"
    try:
        revision = codedeploy.get_deployment(deploymentId=deployment_id)["deploymentInfo"]["revision"]
        version = target_version(revision["appSpecContent"]["content"])
        response = boto3.client("lambda").invoke(
            FunctionName=os.environ["FUNCTION_NAME"], Qualifier=version, Payload=json.dumps(TEST_ORDER).encode(),
        )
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
