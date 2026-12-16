import aws_cdk as cdk
from aws_cdk.assertions import Match, Template

from stacks.app_env import AppEnvStack


def template() -> Template:
    stack = AppEnvStack(
        cdk.App(), "Test", env=cdk.Environment(account="222222222222", region="us-east-1"),
        stage="staging", tooling_account="111111111111", bootstrap_image_tag="abc",
    )
    return Template.from_stack(stack)


def test_api_is_released_by_codedeploy_blue_green():
    t = template()
    t.has_resource_properties("AWS::ECS::Service", {
        "ServiceName": "safeship-staging-api", "DeploymentController": {"Type": "CODE_DEPLOY"},
    })
    t.has_resource_properties("AWS::CodeDeploy::DeploymentGroup", {
        "DeploymentGroupName": "safeship-api-staging",
        "AutoRollbackConfiguration": {"Enabled": True, "Events": Match.array_with(["DEPLOYMENT_STOP_ON_ALARM"])},
        "AlarmConfiguration": Match.object_like({"Enabled": True}),
    })


def test_internal_services_roll_back_on_failure():
    template().has_resource_properties("AWS::ECS::Service", {
        "ServiceName": "safeship-staging-orders",
        "DeploymentConfiguration": Match.object_like({
            "DeploymentCircuitBreaker": {"Enable": True, "Rollback": True},
        }),
    })


def test_containers_have_read_only_root_and_pull_from_tooling():
    t = template()
    for td in t.find_resources("AWS::ECS::TaskDefinition").values():
        c = td["Properties"]["ContainerDefinitions"][0]
        assert c["ReadonlyRootFilesystem"] is True
        assert "111111111111.dkr.ecr" in str(c["Image"])


def test_only_pipeline_roles_in_tooling_can_assume_deploy_role():
    template().has_resource_properties("AWS::IAM::Role", {
        "RoleName": "safeship-pipeline-deploy",
        "AssumeRolePolicyDocument": {"Statement": [Match.object_like({
            "Condition": {"ArnLike": {"aws:PrincipalArn": "arn:aws:iam::111111111111:role/SafeshipPipeline-*"}},
        })]},
    })
