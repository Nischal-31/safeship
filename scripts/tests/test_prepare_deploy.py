import argparse
import json

import pytest

import prepare_deploy as prep

IMAGES = (
    "api 1.dkr.ecr.us-east-1.amazonaws.com/safeship/api@sha256:aa\n"
    "orders 1.dkr.ecr.us-east-1.amazonaws.com/safeship/orders@sha256:bb\n"
    "notifier 1.dkr.ecr.us-east-1.amazonaws.com/safeship/notifier@sha256:cc\n"
)
CURRENT = {
    "taskDefinitionArn": "arn:td/1", "revision": 1, "status": "ACTIVE", "registeredAt": "x",
    "family": "safeship-staging-api", "executionRoleArn": "arn:exec", "networkMode": "awsvpc",
    "cpu": "256", "memory": "512", "requiresCompatibilities": ["FARGATE"],
    "containerDefinitions": [{"name": "api", "image": "old", "environment": [
        {"name": "ORDERS_URL", "value": "http://orders"}, {"name": "APP_VERSION", "value": "old"}]}],
}


def test_parse_images_requires_every_service_pinned_by_digest():
    assert prep.parse_images(IMAGES)["orders"].endswith("@sha256:bb")
    with pytest.raises(SystemExit):
        prep.parse_images("api x@sha256:aa\n")
    with pytest.raises(SystemExit):
        prep.parse_images(IMAGES.replace("@sha256:aa", ":latest"))


def test_task_definition_template_swaps_image_and_version_only():
    td = prep.task_definition_template(json.loads(json.dumps(CURRENT)), "api", "abc123")
    assert "taskDefinitionArn" not in td and "revision" not in td and "status" not in td
    c = td["containerDefinitions"][0]
    assert c["image"] == "<IMAGE1_NAME>"
    assert c["environment"] == [{"name": "ORDERS_URL", "value": "http://orders"},
                                {"name": "APP_VERSION", "value": "abc123"}]
    assert td["executionRoleArn"] == "arn:exec"


def test_task_definition_template_needs_the_container():
    with pytest.raises(SystemExit):
        prep.task_definition_template(json.loads(json.dumps(CURRENT)), "web", "abc")


def test_current_task_definition_is_the_latest_revision_of_the_family():
    class Ecs:
        def describe_task_definition(self, taskDefinition):
            assert taskDefinition == "safeship-staging-api"
            return {"taskDefinition": CURRENT}
    assert prep.current_task_definition(Ecs(), "staging") is CURRENT


def test_write_produces_codedeploy_and_ecs_inputs(tmp_path):
    images = prep.parse_images(IMAGES)
    prep.write(tmp_path, images, {"family": "f"})
    assert json.loads((tmp_path / "api/imageDetail.json").read_text()) == {"ImageURI": images["api"]}
    assert "<TASK_DEFINITION>" in (tmp_path / "api/appspec.yaml").read_text()
    assert json.loads((tmp_path / "orders/imagedefinitions.json").read_text()) == [
        {"name": "orders", "imageUri": images["orders"]}]


def test_build_path_allows_the_build_directories_only(tmp_path, monkeypatch):
    src, other = tmp_path / "src", tmp_path / "Build"
    src.mkdir(); other.mkdir()
    monkeypatch.chdir(src)
    monkeypatch.setenv("CODEBUILD_SRC_DIR_Build", str(other))
    assert prep.build_path("out") == src / "out"
    assert prep.build_path(str(other / "images.txt")) == other / "images.txt"
    for bad in ("../escape", "/etc/passwd", str(tmp_path / "Builder" / "x")):
        with pytest.raises(argparse.ArgumentTypeError):
            prep.build_path(bad)
