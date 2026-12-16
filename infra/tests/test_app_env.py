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


def test_every_task_sends_traces_to_x_ray_through_a_loopback_collector():
    t = template()
    tasks = t.find_resources("AWS::ECS::TaskDefinition").values()
    assert len(tasks) == 3
    for td in tasks:
        app, collector = td["Properties"]["ContainerDefinitions"]
        env = {e["Name"]: e["Value"] for e in app["Environment"]}
        assert env["OTEL_EXPORTER_OTLP_ENDPOINT"] == "http://127.0.0.1:4318"
        assert collector["Name"] == "xray-collector" and collector["Essential"] is False
        assert collector["ReadonlyRootFilesystem"] is True
        assert "@sha256:" in collector["Image"]
        config = collector["Environment"][0]["Value"]
        assert "endpoint: 127.0.0.1:4318" in config and "awsxray" in config
    t.has_resource_properties("AWS::IAM::Policy", {"PolicyDocument": {"Statement": Match.array_with([
        Match.object_like({"Action": ["xray:PutTraceSegments", "xray:PutTelemetryRecords"]}),
    ])}})


def test_api_service_names_its_task_family_so_cdk_changes_reach_the_next_release():
    template().has_resource_properties("AWS::ECS::Service", {
        "ServiceName": "safeship-staging-api", "TaskDefinition": "safeship-staging-api",
    })


def production() -> Template:
    stack = AppEnvStack(
        cdk.App(), "Prod", env=cdk.Environment(account="333333333333", region="us-east-1"),
        stage="production", tooling_account="111111111111", bootstrap_image_tag="abc",
    )
    return Template.from_stack(stack)


def test_production_api_releases_by_canary_with_alarm_rollback():
    production().has_resource_properties("AWS::CodeDeploy::DeploymentGroup", {
        "DeploymentGroupName": "safeship-api-production",
        "DeploymentConfigName": "CodeDeployDefault.ECSCanary10Percent5Minutes",
        "AlarmConfiguration": Match.object_like({"Enabled": True}),
    })
    template().has_resource_properties("AWS::CodeDeploy::DeploymentGroup", {
        "DeploymentConfigName": "CodeDeployDefault.ECSAllAtOnce",
    })


def test_production_test_listener_accepts_no_traffic():
    def test_port_open(t: Template) -> bool:
        groups = t.find_resources("AWS::EC2::SecurityGroup").values()
        rules = [r for g in groups for r in g["Properties"].get("SecurityGroupIngress", [])]
        return any(r.get("FromPort") == 8080 for r in rules)
    assert test_port_open(template()) and not test_port_open(production())
