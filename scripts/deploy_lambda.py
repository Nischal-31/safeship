"""Release the notifier Lambda function in one environment through CodeDeploy.

Usage: deploy_lambda.py --stage staging --images images.txt --role-arn <deploy role arn>

Points the function at the release's image (pinned by digest), publishes a version, then
starts a CodeDeploy deployment that runs the pre-traffic hook and shifts the "live" alias
(a canary in production). Exits non-zero if the deployment fails or rolls back.
"""
import argparse
import json

from prepare_deploy import STAGES, assumed_session, build_path, parse_images

ALIAS = "live"


def appspec(function: str, current: str, target: str, hook: str) -> dict:
    return {
        "version": 0.0,
        "Resources": [{"notifier": {"Type": "AWS::Lambda::Function", "Properties": {
            "Name": function, "Alias": ALIAS, "CurrentVersion": current, "TargetVersion": target,
        }}}],
        "Hooks": [{"BeforeAllowTraffic": hook}],
    }


def release(lam, codedeploy, stage: str, image: str) -> str | None:
    """Returns the CodeDeploy deployment id, or None if the image is already live."""
    function = f"safeship-{stage}-notifier"
    lam.update_function_code(FunctionName=function, ImageUri=image)
    lam.get_waiter("function_updated_v2").wait(FunctionName=function)
    target = lam.publish_version(FunctionName=function)["Version"]
    current = lam.get_alias(FunctionName=function, Name=ALIAS)["FunctionVersion"]
    if current == target:
        return None
    spec = appspec(function, current, target, f"safeship-{stage}-notifier-pre-traffic")
    return codedeploy.create_deployment(
        applicationName="safeship-notifier", deploymentGroupName=f"safeship-notifier-{stage}",
        revision={"revisionType": "AppSpecContent", "appSpecContent": {"content": json.dumps(spec)}},
    )["deploymentId"]


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--stage", required=True, choices=STAGES)
    p.add_argument("--images", required=True, type=build_path)
    p.add_argument("--role-arn", required=True)
    a = p.parse_args()
    # build_path has already confined --images to the build directories (Sonar S8707).
    image = parse_images(a.images.read_text())["notifier"]  # NOSONAR
    session = assumed_session(a.role_arn)
    codedeploy = session.client("codedeploy")
    deployment = release(session.client("lambda"), codedeploy, a.stage, image)
    if deployment is None:
        print(f"{image} is already live")
        return
    print(f"CodeDeploy deployment {deployment}")
    # Up to 20 minutes: a five-minute canary plus the hook. Raises if it fails or rolls back.
    codedeploy.get_waiter("deployment_successful").wait(
        deploymentId=deployment, WaiterConfig={"Delay": 15, "MaxAttempts": 80},
    )
    print(f"notifier released: {image}")


if __name__ == "__main__":
    main()
