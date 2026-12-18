"""Write the deploy inputs for one environment from the build's images.txt.

Usage: prepare_deploy.py --stage staging --images images.txt --version <sha> --role-arn <arn> --out out

out/api/       taskdef.json, appspec.yaml, imageDetail.json  (CodeDeploy blue/green)
out/orders/    imagedefinitions.json                        (ECS rolling)

notifier is a Lambda function; scripts/deploy_lambda.py releases it from images.txt.

The api task definition is the latest revision of its family (CDK registers a new one
whenever the stack changes it), read through the environment's read-only role, with the
image replaced by CodeDeploy's placeholder and APP_VERSION set.
"""
import argparse
import json
import os
import pathlib

import boto3

SERVICES = ("api", "orders", "notifier")
STAGES = ("staging", "production")
PORT = 8000
# Fields of describe-task-definition that register-task-definition accepts.
REGISTER_FIELDS = {
    "family", "taskRoleArn", "executionRoleArn", "networkMode", "containerDefinitions", "volumes",
    "placementConstraints", "requiresCompatibilities", "cpu", "memory", "runtimePlatform",
    "ephemeralStorage", "proxyConfiguration", "pidMode", "ipcMode",
}


def build_path(arg: str) -> pathlib.Path:
    """argparse type: a path inside the working directory or one of CodeBuild's input
    directories (CODEBUILD_SRC_DIR*). Refuses anything else, such as ../ or /etc."""
    path = os.path.realpath(arg)
    roots = [os.getcwd(), *(v for k, v in os.environ.items() if k.startswith("CODEBUILD_SRC_DIR"))]
    for root in map(os.path.realpath, roots):
        if os.path.commonpath((root, path)) == root:
            return pathlib.Path(path)
    raise argparse.ArgumentTypeError(f"{arg} is outside the build directories")


def parse_images(text: str) -> dict[str, str]:
    images = dict(line.split() for line in text.splitlines() if line.strip())
    missing = [s for s in SERVICES if s not in images]
    if missing:
        raise SystemExit(f"images.txt has no image for: {', '.join(missing)}")
    if any("@sha256:" not in uri for uri in images.values()):
        raise SystemExit("every image must be pinned by digest")
    return images


def task_definition_template(current: dict, container: str, version: str) -> dict:
    taskdef = {k: v for k, v in current.items() if k in REGISTER_FIELDS}
    for c in taskdef["containerDefinitions"]:
        if c["name"] == container:
            c["image"] = "<IMAGE1_NAME>"
            c["environment"] = [e for e in c.get("environment", []) if e["name"] != "APP_VERSION"]
            c["environment"].append({"name": "APP_VERSION", "value": version})
            return taskdef
    raise SystemExit(f"task definition has no container named {container}")


def appspec(container: str) -> str:
    return (
        "version: 0.0\n"
        "Resources:\n"
        "  - TargetService:\n"
        "      Type: AWS::ECS::Service\n"
        "      Properties:\n"
        '        TaskDefinition: "<TASK_DEFINITION>"\n'
        "        LoadBalancerInfo:\n"
        f'          ContainerName: "{container}"\n'
        f"          ContainerPort: {PORT}\n"
    )


def current_task_definition(ecs, stage: str) -> dict:
    # A family name resolves to its latest ACTIVE revision.
    return ecs.describe_task_definition(taskDefinition=f"safeship-{stage}-api")["taskDefinition"]


def assumed_session(role_arn: str) -> boto3.Session:
    creds = boto3.client("sts").assume_role(RoleArn=role_arn, RoleSessionName="safeship-pipeline")["Credentials"]
    return boto3.Session(
        aws_access_key_id=creds["AccessKeyId"], aws_secret_access_key=creds["SecretAccessKey"],
        aws_session_token=creds["SessionToken"],
    )


def write(out: pathlib.Path, images: dict[str, str], api_taskdef: dict) -> None:
    api = out / "api"
    api.mkdir(parents=True, exist_ok=True)
    (api / "taskdef.json").write_text(json.dumps(api_taskdef, indent=2))
    (api / "appspec.yaml").write_text(appspec("api"))
    (api / "imageDetail.json").write_text(json.dumps({"ImageURI": images["api"]}))
    (out / "orders").mkdir(parents=True, exist_ok=True)
    (out / "orders" / "imagedefinitions.json").write_text(json.dumps([{"name": "orders", "imageUri": images["orders"]}]))


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--stage", required=True, choices=STAGES)
    p.add_argument("--images", required=True, type=build_path)
    p.add_argument("--out", required=True, type=build_path)
    for arg in ("--version", "--role-arn"):
        p.add_argument(arg, required=True)
    a = p.parse_args()
    # build_path has already confined --images and --out to the build directories (Sonar S8707).
    images = parse_images(a.images.read_text())  # NOSONAR
    ecs = assumed_session(a.role_arn).client("ecs")
    taskdef = task_definition_template(current_task_definition(ecs, a.stage), "api", a.version)
    write(a.out, images, taskdef)
    print(json.dumps(images, indent=2))


if __name__ == "__main__":
    main()
