from aws_cdk import Duration, RemovalPolicy, Stack
from aws_cdk import aws_codebuild as codebuild
from aws_cdk import aws_codedeploy as codedeploy
from aws_cdk import aws_codepipeline as codepipeline
from aws_cdk import aws_codepipeline_actions as actions
from aws_cdk import aws_ecs as ecs
from aws_cdk import aws_iam as iam
from aws_cdk import aws_kms as kms
from aws_cdk import aws_logs as logs
from aws_cdk import aws_s3 as s3
from constructs import Construct

from stacks.app_env import DEPLOY_ROLE, READ_ROLE
from stacks.build import BuildStack, build_project
from stacks.common import CodeArtifactRepo, codeartifact_env, read_codeartifact

COSIGN_VERSION = "2.6.6"
COSIGN_SHA256 = "5fa3aa8eb78b8bdb29f129ee080a7581b411fa2240e270174f8b0ce18ef78905"
IMAGE = codebuild.LinuxBuildImage.from_code_build_image_id("aws/codebuild/amazonlinux-x86_64-standard:5.0")


class PipelineStack(Stack):
    """CodePipeline V2 in the tooling account: source, build and sign, then each environment.

    Per environment: verify every image's Cosign signature and prepare the deploy inputs,
    deploy (api by CodeDeploy blue/green, orders by ECS rolling, the notifier Lambda by a
    CodeDeploy alias shift run from CodeBuild in the target account), then run
    integration tests against the environment's ALB. Deploy actions assume a role in the
    target account; nothing else in tooling can deploy there.
    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        connection_arn: str,
        github_owner: str,
        github_repo: str,
        build: BuildStack,
        codeartifact: CodeArtifactRepo,
        environments: dict[str, str],
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)
        self._codeartifact = codeartifact
        self._cosign_key = build.cosign_key
        self._repositories = build.repositories

        key = kms.Key(
            self, "ArtifactKey", alias="alias/safeship-pipeline", enable_key_rotation=True,
            removal_policy=RemovalPolicy.DESTROY, pending_window=Duration.days(7),
        )
        # Unversioned on purpose (Sonar S6252): artifacts expire after 30 days and a release recreates them.
        bucket = s3.Bucket(  # NOSONAR
            self, "Artifacts",
            bucket_name=f"safeship-pipeline-{self.account}-{self.region}",  # deploy roles reference this name
            encryption=s3.BucketEncryption.KMS, encryption_key=key, bucket_key_enabled=True,
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL, enforce_ssl=True,
            lifecycle_rules=[s3.LifecycleRule(expiration=Duration.days(30))],
            removal_policy=RemovalPolicy.DESTROY, auto_delete_objects=True,
        )
        pipeline = codepipeline.Pipeline(
            self, "Pipeline", pipeline_name="safeship", pipeline_type=codepipeline.PipelineType.V2,
            artifact_bucket=bucket,
        )

        source_output = codepipeline.Artifact("Source")
        source = actions.CodeStarConnectionsSourceAction(
            action_name="GitHub", connection_arn=connection_arn, owner=github_owner, repo=github_repo,
            branch="master", output=source_output, variables_namespace="SourceVariables",
        )
        pipeline.add_stage(stage_name="Source", actions=[source])

        build_output = codepipeline.Artifact("Build")
        pipeline.add_stage(stage_name="Build", actions=[actions.CodeBuildAction(
            action_name="BuildScanSign", project=build_project(self, build, codeartifact), input=source_output, outputs=[build_output],
            environment_variables={"TAG": codebuild.BuildEnvironmentVariable(value=source.variables.commit_id)},
        )])

        for stage, account in environments.items():
            self._add_environment(pipeline, stage, account, source, source_output, build_output)

    def _add_environment(self, pipeline, stage, account, source, source_output, build_output) -> None:
        title = stage.capitalize()
        read_role_arn = f"arn:aws:iam::{account}:role/{READ_ROLE}"
        deploy_role_arn = f"arn:aws:iam::{account}:role/{DEPLOY_ROLE}"
        deploy_role = iam.Role.from_role_arn(self, f"{title}DeployRole", deploy_role_arn, mutable=False)
        commit = codebuild.BuildEnvironmentVariable(value=source.variables.commit_id)
        # Production starts with a person's approval; everything else runs after it.
        approval = stage == "production"
        first = 2 if approval else 1
        outputs = {svc: codepipeline.Artifact(f"{svc.capitalize()}{title}") for svc in ("api", "orders")}

        prepare = self._project(f"Prepare{title}", f"safeship-prepare-{stage}", stage, read_role_arn, {
            "version": "0.2",
            "phases": {
                "install": {"runtime-versions": {"python": "3.13"}, "commands": [
                    'aws codeartifact login --tool pip --domain "$CODEARTIFACT_DOMAIN" '
                    '--domain-owner "$CODEARTIFACT_OWNER" --repository "$CODEARTIFACT_REPO"',
                    f"curl -sSfL -o /usr/local/bin/cosign https://github.com/sigstore/cosign/releases/download/v{COSIGN_VERSION}/cosign-linux-amd64",
                    f'echo "{COSIGN_SHA256}  /usr/local/bin/cosign" | sha256sum -c -',
                    "chmod +x /usr/local/bin/cosign",
                    "pip install -q -r scripts/requirements.txt",
                ]},
                "build": {"commands": [
                    'REGISTRY=$(head -1 "$CODEBUILD_SRC_DIR_Build/images.txt" | cut -d" " -f2 | cut -d/ -f1)',
                    'aws ecr get-login-password | cosign login --username AWS --password-stdin "$REGISTRY"',
                    # Refuse to deploy any image without a valid signature from the pipeline's KMS key.
                    'while read -r svc image; do cosign verify --key awskms:///alias/safeship-cosign '
                    '--insecure-ignore-tlog=true "$image" >/dev/null || exit 1; echo "signature OK: $svc $image"; '
                    'done < "$CODEBUILD_SRC_DIR_Build/images.txt"',
                    'python scripts/prepare_deploy.py --stage "$STAGE" --images "$CODEBUILD_SRC_DIR_Build/images.txt" '
                    '--version "$VERSION" --role-arn "$READ_ROLE_ARN" --out out',
                ]},
            },
            "artifacts": {"secondary-artifacts": {
                outputs["api"].artifact_name: {"base-directory": "out/api", "files": ["**/*"]},
                outputs["orders"].artifact_name: {"base-directory": "out/orders", "files": ["**/*"]},
            }},
        })
        for repo in self._repositories.values():
            repo.grant_pull(prepare)
        self._cosign_key.grant(prepare, "kms:GetPublicKey", "kms:Verify", "kms:DescribeKey")

        integration = self._project(f"Integration{title}", f"safeship-integration-{stage}", stage, read_role_arn, {
            "version": "0.2",
            "phases": {
                "install": {"runtime-versions": {"python": "3.13"}, "commands": [
                    'aws codeartifact login --tool pip --domain "$CODEARTIFACT_DOMAIN" '
                    '--domain-owner "$CODEARTIFACT_OWNER" --repository "$CODEARTIFACT_REPO"',
                    "pip install -q -r scripts/requirements.txt",
                ]},
                "build": {"commands": [
                    'python scripts/integration_test.py --stage "$STAGE" --version "$VERSION" --role-arn "$READ_ROLE_ARN"',
                ]},
            },
        })

        dg = codedeploy.EcsDeploymentGroup.from_ecs_deployment_group_attributes(
            self, f"{title}ApiDeploymentGroup",
            application=codedeploy.EcsApplication.from_ecs_application_arn(
                self, f"{title}ApiApplication",
                f"arn:aws:codedeploy:{self.region}:{account}:application:safeship-api",
            ),
            deployment_group_name=f"safeship-api-{stage}",
        )
        deploys = [actions.CodeDeployEcsDeployAction(
            action_name="DeployApi", deployment_group=dg, role=deploy_role, run_order=first + 1,
            task_definition_template_file=outputs["api"].at_path("taskdef.json"),
            app_spec_template_file=outputs["api"].at_path("appspec.yaml"),
            container_image_inputs=[actions.CodeDeployEcsContainerImageInput(
                input=outputs["api"], task_definition_placeholder="IMAGE1_NAME",
            )],
        )]
        deploys.append(actions.EcsDeployAction(
            action_name="DeployOrders", role=deploy_role, run_order=first + 1,
            service=ecs.BaseService.from_service_arn_with_cluster(
                self, f"{title}OrdersService",
                f"arn:aws:ecs:{self.region}:{account}:service/safeship-{stage}/safeship-{stage}-orders",
            ),
            input=outputs["orders"], deployment_timeout=Duration.minutes(15),
        ))
        deploy_notifier = self._project(f"DeployNotifier{title}", f"safeship-deploy-notifier-{stage}", stage, read_role_arn, {
            "version": "0.2",
            "phases": {
                "install": {"runtime-versions": {"python": "3.13"}, "commands": [
                    'aws codeartifact login --tool pip --domain "$CODEARTIFACT_DOMAIN" '
                    '--domain-owner "$CODEARTIFACT_OWNER" --repository "$CODEARTIFACT_REPO"',
                    "pip install -q -r scripts/requirements.txt",
                ]},
                "build": {"commands": [
                    'python scripts/deploy_lambda.py --stage "$STAGE" '
                    '--images "$CODEBUILD_SRC_DIR_Build/images.txt" --role-arn "$DEPLOY_ROLE_ARN"',
                ]},
            },
        })
        deploy_notifier.add_to_role_policy(iam.PolicyStatement(actions=["sts:AssumeRole"], resources=[deploy_role_arn]))
        deploys.append(actions.CodeBuildAction(
            action_name="DeployNotifier", project=deploy_notifier, input=source_output,
            extra_inputs=[build_output], run_order=first + 1,
            environment_variables={"DEPLOY_ROLE_ARN": codebuild.BuildEnvironmentVariable(value=deploy_role_arn)},
        ))

        stage_actions = [
            actions.CodeBuildAction(
                action_name="VerifyAndPrepare", project=prepare, input=source_output,
                extra_inputs=[build_output], outputs=list(outputs.values()), run_order=first,
                environment_variables={"VERSION": commit},
            ),
            *deploys,
            actions.CodeBuildAction(
                action_name="IntegrationTest", project=integration, input=source_output, run_order=first + 2,
                environment_variables={"VERSION": commit},
            ),
        ]
        if approval:
            stage_actions.insert(0, actions.ManualApprovalAction(
                action_name="Approve", run_order=1,
                additional_information=f"Release {source.variables.commit_id} to production.",
            ))
        pipeline.add_stage(stage_name=title, actions=stage_actions)

    def _project(self, construct_id, name, stage, read_role_arn, spec) -> codebuild.PipelineProject:
        project = codebuild.PipelineProject(
            self, construct_id, project_name=name,
            build_spec=codebuild.BuildSpec.from_object(spec),
            environment=codebuild.BuildEnvironment(
                build_image=IMAGE, compute_type=codebuild.ComputeType.SMALL,
                environment_variables={
                    **codeartifact_env(self._codeartifact, self.account),
                    "STAGE": codebuild.BuildEnvironmentVariable(value=stage),
                    "READ_ROLE_ARN": codebuild.BuildEnvironmentVariable(value=read_role_arn),
                },
            ),
            timeout=Duration.minutes(30),  # the notifier canary takes five minutes plus checks
            logging=codebuild.LoggingOptions(cloud_watch=codebuild.CloudWatchLoggingOptions(
                log_group=logs.LogGroup(
                    self, f"{construct_id}Logs", retention=logs.RetentionDays.ONE_MONTH,
                    removal_policy=RemovalPolicy.DESTROY,
                )
            )),
        )
        read_codeartifact(project, self._codeartifact)
        project.add_to_role_policy(iam.PolicyStatement(actions=["sts:AssumeRole"], resources=[read_role_arn]))
        return project
