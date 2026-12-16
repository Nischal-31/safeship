from aws_cdk import Duration, RemovalPolicy, Stack
from aws_cdk import aws_cloudwatch as cloudwatch
from aws_cdk import aws_codedeploy as codedeploy
from aws_cdk import aws_ec2 as ec2
from aws_cdk import aws_ecr as ecr
from aws_cdk import aws_ecs as ecs
from aws_cdk import aws_elasticloadbalancingv2 as elbv2
from aws_cdk import aws_iam as iam
from aws_cdk import aws_logs as logs
from constructs import Construct

from stacks.build import SERVICES

PORT = 8000
PIPELINE_ROLE_PATTERN = "arn:aws:iam::{account}:role/SafeshipPipeline-*"
# Names the pipeline in the tooling account uses to find this environment.
DEPLOY_ROLE = "safeship-pipeline-deploy"
READ_ROLE = "safeship-pipeline-read"
# AWS Distro for OpenTelemetry collector: takes the services' traces and sends them to X-Ray.
COLLECTOR_IMAGE = (
    "public.ecr.aws/aws-observability/aws-otel-collector:v0.51.0"
    "@sha256:955e240b27d7fd3c7995fd937db4b963975948eb553f656d8c37a564e5b5e07d"
)


class AppEnvStack(Stack):
    """One application environment (staging or production) in its own account.

    The three services run on ECS Fargate. api sits behind a public ALB and is released
    by CodeDeploy blue/green; orders and notifier are internal (Cloud Map DNS) and use
    ECS rolling deployments with the circuit breaker. Images come from the tooling
    account's ECR; the pipeline replaces them on every release.

    Staging shifts api traffic all at once and leaves the test listener open for checks.
    Production shifts 10% for five minutes first, and its test listener accepts nothing.
    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        stage: str,
        tooling_account: str,
        bootstrap_image_tag: str,
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)
        name = f"safeship-{stage}"
        production = stage == "production"

        # Public subnets only, no NAT gateway (about $32 a month): tasks get public IPs to
        # pull images, and their security groups accept traffic only from the ALB or api.
        vpc = ec2.Vpc(
            self, "Vpc",
            availability_zones=[f"{self.region}a", f"{self.region}b"],
            nat_gateways=0,
            subnet_configuration=[ec2.SubnetConfiguration(name="public", subnet_type=ec2.SubnetType.PUBLIC)],
        )
        cluster = ecs.Cluster(self, "Cluster", cluster_name=name, vpc=vpc)
        cluster.add_default_cloud_map_namespace(name="safeship.local")

        alb = elbv2.ApplicationLoadBalancer(
            self, "Alb", load_balancer_name=name, vpc=vpc, internet_facing=True,
            drop_invalid_header_fields=True,
        )
        target_groups = [
            elbv2.ApplicationTargetGroup(
                self, f"Api{color}", vpc=vpc, port=PORT, protocol=elbv2.ApplicationProtocol.HTTP,
                target_type=elbv2.TargetType.IP, deregistration_delay=Duration.seconds(10),
                health_check=elbv2.HealthCheck(
                    path="/health", interval=Duration.seconds(10), healthy_threshold_count=2,
                ),
            )
            for color in ("Blue", "Green")
        ]
        blue, green = target_groups
        # CodeDeploy shifts the production listener to the new task set; it can be tested on 8080 first.
        prod_listener = alb.add_listener("Prod", port=80, default_target_groups=[blue])
        test_listener = alb.add_listener("Test", port=8080, default_target_groups=[green], open=not production)

        services: dict[str, ecs.FargateService] = {}
        for svc in SERVICES:
            repo = ecr.Repository.from_repository_attributes(
                self, f"{svc.capitalize()}Repo",
                repository_arn=f"arn:aws:ecr:{self.region}:{tooling_account}:repository/safeship/{svc}",
                repository_name=f"safeship/{svc}",
            )
            task = ecs.FargateTaskDefinition(
                self, f"{svc.capitalize()}Task", family=f"{name}-{svc}", cpu=256, memory_limit_mib=512,
            )
            task.add_volume(name="tmp")  # the only writable path; the root filesystem is read-only
            log_group = logs.LogGroup(
                self, f"{svc.capitalize()}Logs", log_group_name=f"/safeship/{stage}/{svc}",
                retention=logs.RetentionDays.TWO_WEEKS, removal_policy=RemovalPolicy.DESTROY,
            )
            environment = {
                "OTEL_SERVICE_NAME": f"safeship-{svc}",
                "OTEL_TRACES_EXPORTER": "otlp_proto_http",
                "OTEL_EXPORTER_OTLP_ENDPOINT": "http://127.0.0.1:4318",
            }
            if svc == "api":
                environment |= {
                    "ORDERS_URL": f"http://orders.safeship.local:{PORT}",
                    "NOTIFIER_URL": f"http://notifier.safeship.local:{PORT}",
                }
            container = task.add_container(
                svc,
                # Used only when the environment is created; every release replaces it.
                image=ecs.ContainerImage.from_ecr_repository(repo, bootstrap_image_tag),
                port_mappings=[ecs.PortMapping(container_port=PORT)],
                readonly_root_filesystem=True,
                environment=environment,
                logging=ecs.LogDrivers.aws_logs(stream_prefix=svc, log_group=log_group),
                health_check=ecs.HealthCheck(command=[
                    "CMD", "python", "-c",
                    f"import urllib.request; urllib.request.urlopen('http://localhost:{PORT}/health')",
                ]),
            )
            container.add_mount_points(ecs.MountPoint(container_path="/tmp", source_volume="tmp", read_only=False))
            # Tracing is best effort: the app keeps serving if the collector stops. It listens
            # on the task's loopback only, so nothing outside the task can send it spans.
            task.add_container(
                "xray-collector",
                image=ecs.ContainerImage.from_registry(COLLECTOR_IMAGE),
                essential=False, readonly_root_filesystem=True, memory_reservation_mib=64,
                environment={"AOT_CONFIG_CONTENT": self._collector_config()},
                logging=ecs.LogDrivers.aws_logs(stream_prefix="xray-collector", log_group=log_group),
            )
            task.add_to_task_role_policy(iam.PolicyStatement(
                actions=["xray:PutTraceSegments", "xray:PutTelemetryRecords"],
                resources=["*"],  # X-Ray has no resource-level permissions for these
            ))

            common = dict(
                service_name=f"{name}-{svc}", cluster=cluster, task_definition=task, desired_count=1,
                assign_public_ip=True, vpc_subnets=ec2.SubnetSelection(subnet_type=ec2.SubnetType.PUBLIC),
            )
            if svc == "api":
                service = ecs.FargateService(
                    self, "ApiService", **common,
                    deployment_controller=ecs.DeploymentController(type=ecs.DeploymentControllerType.CODE_DEPLOY),
                    health_check_grace_period=Duration.seconds(30),
                )
                # CloudFormation cannot change the task definition of a CodeDeploy-run service.
                # The family name (its latest revision at creation) never changes, so editing
                # the task definition here only registers a new revision; the next release
                # builds on it (scripts/prepare_deploy.py).
                service.node.default_child.add_property_override("TaskDefinition", task.family)
                service.node.add_dependency(task)
                service.attach_to_application_target_group(blue)
            else:
                service = ecs.FargateService(
                    self, f"{svc.capitalize()}Service", **common,
                    circuit_breaker=ecs.DeploymentCircuitBreaker(enable=True, rollback=True),
                    cloud_map_options=ecs.CloudMapOptions(name=svc, container_port=PORT),
                )
            services[svc] = service
        for svc in ("orders", "notifier"):
            services[svc].connections.allow_from(services["api"], ec2.Port.tcp(PORT))

        # Alarms that roll a CodeDeploy release back.
        five_xx = cloudwatch.Alarm(
            self, "Api5xx", alarm_name=f"{name}-api-5xx",
            metric=alb.metrics.http_code_target(
                elbv2.HttpCodeTarget.TARGET_5XX_COUNT, period=Duration.minutes(1), statistic="Sum",
            ),
            threshold=5, evaluation_periods=1,
            comparison_operator=cloudwatch.ComparisonOperator.GREATER_THAN_OR_EQUAL_TO_THRESHOLD,
            treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
        )
        latency = cloudwatch.Alarm(
            self, "ApiLatency", alarm_name=f"{name}-api-p95-latency",
            metric=alb.metrics.target_response_time(period=Duration.minutes(1), statistic="p95"),
            threshold=1, evaluation_periods=2,
            treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
        )

        codedeploy.EcsDeploymentGroup(
            self, "ApiDeploymentGroup",
            application=codedeploy.EcsApplication(self, "ApiApplication", application_name="safeship-api"),
            deployment_group_name=f"safeship-api-{stage}",
            service=services["api"],
            blue_green_deployment_config=codedeploy.EcsBlueGreenDeploymentConfig(
                blue_target_group=blue, green_target_group=green,
                listener=prod_listener, test_listener=test_listener,
                termination_wait_time=Duration.minutes(1),
            ),
            # The alarms below roll the canary back if the new tasks raise 5xx or p95 latency.
            deployment_config=(
                codedeploy.EcsDeploymentConfig.CANARY_10_PERCENT_5_MINUTES if production
                else codedeploy.EcsDeploymentConfig.ALL_AT_ONCE
            ),
            alarms=[five_xx, latency],
            auto_rollback=codedeploy.AutoRollbackConfig(
                failed_deployment=True, stopped_deployment=True, deployment_in_alarm=True,
            ),
        )

        # Only the pipeline's roles in the tooling account may assume these.
        pipeline_principal = iam.AccountPrincipal(tooling_account).with_conditions({
            "ArnLike": {"aws:PrincipalArn": PIPELINE_ROLE_PATTERN.format(account=tooling_account)},
        })
        deploy_role = iam.Role(self, "PipelineDeployRole", role_name=DEPLOY_ROLE, assumed_by=pipeline_principal)
        deploy_role.add_to_policy(iam.PolicyStatement(
            actions=["ecs:RegisterTaskDefinition", "ecs:DescribeTaskDefinition", "ecs:DescribeTasks", "ecs:ListTasks"],
            resources=["*"],  # these ECS actions do not support resource-level permissions
        ))
        deploy_role.add_to_policy(iam.PolicyStatement(
            actions=["ecs:DescribeServices", "ecs:UpdateService"],
            resources=[s.service_arn for s in services.values()],
        ))
        deploy_role.add_to_policy(iam.PolicyStatement(
            actions=["iam:PassRole"],
            resources=[
                r.role_arn for s in services.values()
                for r in (s.task_definition.task_role, s.task_definition.obtain_execution_role())
            ],
            conditions={"StringEquals": {"iam:PassedToService": "ecs-tasks.amazonaws.com"}},
        ))
        deploy_role.add_to_policy(iam.PolicyStatement(
            actions=[
                "codedeploy:CreateDeployment", "codedeploy:GetDeployment", "codedeploy:GetDeploymentConfig",
                "codedeploy:GetApplication", "codedeploy:GetApplicationRevision",
                "codedeploy:RegisterApplicationRevision",
            ],
            resources=[
                f"arn:aws:codedeploy:{self.region}:{self.account}:application:safeship-api",
                f"arn:aws:codedeploy:{self.region}:{self.account}:deploymentgroup:safeship-api/safeship-api-{stage}",
                f"arn:aws:codedeploy:{self.region}:{self.account}:deploymentconfig:*",
            ],
        ))
        # The pipeline's artifacts live in the tooling account's bucket, under its KMS key.
        pipeline_bucket = f"arn:aws:s3:::safeship-pipeline-{tooling_account}-{self.region}"
        deploy_role.add_to_policy(iam.PolicyStatement(
            actions=["s3:GetObject", "s3:GetObjectVersion", "s3:GetBucketLocation"],
            resources=[pipeline_bucket, f"{pipeline_bucket}/*"],
        ))
        deploy_role.add_to_policy(iam.PolicyStatement(
            actions=["kms:Decrypt", "kms:DescribeKey"],
            resources=[f"arn:aws:kms:{self.region}:{tooling_account}:key/*"],
            conditions={"ForAnyValue:StringEquals": {"kms:ResourceAliases": "alias/safeship-pipeline"}},
        ))

        # Read-only: lets the pipeline read the api task definition and find the ALB.
        read_role = iam.Role(self, "PipelineReadRole", role_name=READ_ROLE, assumed_by=pipeline_principal)
        read_role.add_to_policy(iam.PolicyStatement(
            actions=["ecs:DescribeTaskDefinition", "elasticloadbalancing:DescribeLoadBalancers"],
            resources=["*"],  # no resource-level permissions for these
        ))

    def _collector_config(self) -> str:
        return (
            "receivers:\n"
            "  otlp:\n"
            "    protocols:\n"
            "      http:\n"
            "        endpoint: 127.0.0.1:4318\n"
            "processors:\n"
            "  batch: {}\n"
            "exporters:\n"
            "  awsxray:\n"
            f"    region: {self.region}\n"
            "service:\n"
            "  pipelines:\n"
            "    traces:\n"
            "      receivers: [otlp]\n"
            "      processors: [batch]\n"
            "      exporters: [awsxray]\n"
        )
