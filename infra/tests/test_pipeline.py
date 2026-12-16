import aws_cdk as cdk
from aws_cdk.assertions import Match, Template

from stacks.build import BuildStack
from stacks.common import CodeArtifactRepo
from stacks.pipeline import PipelineStack

REPO = CodeArtifactRepo("d", "arn:aws:codeartifact:us-east-1:111111111111:domain/d", "r", "arn:r")
ENV = cdk.Environment(account="111111111111", region="us-east-1")


def template() -> Template:
    app = cdk.App()
    build = BuildStack(app, "Build", env=ENV, deploy_accounts=["222222222222"])
    stack = PipelineStack(
        app, "Pipeline", env=ENV,
        connection_arn="arn:aws:codeconnections:us-east-1:111111111111:connection/abc",
        github_owner="o", github_repo="r", build=build, codeartifact=REPO,
        environments={"staging": "222222222222", "production": "333333333333"},
    )
    return Template.from_stack(stack)


def stages() -> list[dict]:
    pipeline = template().find_resources("AWS::CodePipeline::Pipeline")
    return next(iter(pipeline.values()))["Properties"]["Stages"]


def test_build_is_started_by_the_pipeline_with_docker():
    template().has_resource_properties("AWS::CodeBuild::Project", {
        "Name": "safeship-build",
        "Source": {"Type": "CODEPIPELINE", "BuildSpec": "buildspecs/build.yml"},
        "Environment": Match.object_like({"PrivilegedMode": True}),
    })


def test_v2_pipeline_with_source_build_staging():
    t = template()
    t.has_resource_properties("AWS::CodePipeline::Pipeline", {"PipelineType": "V2"})
    assert [s["Name"] for s in stages()] == ["Source", "Build", "Staging", "Production"]


def test_signatures_are_verified_before_any_deploy():
    staging = stages()[2]["Actions"]
    order = {a["Name"]: a["RunOrder"] for a in staging}
    assert order["VerifyAndPrepare"] < min(order["DeployApi"], order["DeployOrders"], order["DeployNotifier"])
    assert max(order["DeployApi"], order["DeployOrders"]) < order["IntegrationTest"]


def test_deploys_assume_the_staging_role():
    for a in stages()[2]["Actions"]:
        if a["Name"] in ("DeployApi", "DeployOrders"):
            assert a["RoleArn"] == "arn:aws:iam::222222222222:role/safeship-pipeline-deploy"
    notifier = next(a for a in stages()[2]["Actions"] if a["Name"] == "DeployNotifier")
    assert notifier["ActionTypeId"]["Provider"] == "CodeBuild"
    assert "222222222222:role/safeship-pipeline-deploy" in notifier["Configuration"]["EnvironmentVariables"]


def test_api_uses_codedeploy_blue_green():
    api = next(a for a in stages()[2]["Actions"] if a["Name"] == "DeployApi")
    assert api["ActionTypeId"]["Provider"] == "CodeDeployToECS"


def test_production_waits_for_manual_approval_before_anything_else():
    prod = {a["Name"]: a for a in stages()[3]["Actions"]}
    assert prod["Approve"]["ActionTypeId"]["Category"] == "Approval"
    assert prod["Approve"]["RunOrder"] == 1
    assert min(a["RunOrder"] for n, a in prod.items() if n != "Approve") == 2
    assert prod["DeployApi"]["RoleArn"] == "arn:aws:iam::333333333333:role/safeship-pipeline-deploy"
