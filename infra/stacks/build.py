from aws_cdk import Duration, RemovalPolicy, Stack
from aws_cdk import aws_codebuild as codebuild
from aws_cdk import aws_ecr as ecr
from aws_cdk import aws_iam as iam
from aws_cdk import aws_kms as kms
from aws_cdk import aws_logs as logs
from aws_cdk import aws_s3 as s3
from aws_cdk import custom_resources as cr
from constructs import Construct

from stacks.common import CodeArtifactRepo, codeartifact_env, read_codeartifact, use_github_connection

SERVICES = ("api", "orders", "notifier")


class BuildStack(Stack):
    """Build and sign: on every push to master, CodeBuild builds each service image, pushes it
    to ECR by commit SHA, waits for Inspector, writes a CycloneDX SBOM and signs the digest
    with Cosign and a KMS key. Runs buildspecs/build.yml."""

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        connection_arn: str,
        github_owner: str,
        github_repo: str,
        codeartifact: CodeArtifactRepo,
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)

        # Customer-managed key for ECR and build artifacts; 1.4 grants the deploy accounts decrypt.
        data_key = kms.Key(
            self, "DataKey", alias="alias/safeship-data", enable_key_rotation=True,
            removal_policy=RemovalPolicy.DESTROY, pending_window=Duration.days(7),
        )
        # Asymmetric signing key: the private half never leaves KMS. Retained on stack delete,
        # because signatures already in ECR (and Kyverno in Project 2) depend on it.
        cosign_key = kms.Key(
            self, "CosignKey", alias="alias/safeship-cosign",
            key_spec=kms.KeySpec.ECC_NIST_P256, key_usage=kms.KeyUsage.SIGN_VERIFY,
            removal_policy=RemovalPolicy.RETAIN,
        )

        self.repositories = {
            svc: ecr.Repository(
                self, f"{svc.capitalize()}Repo",
                repository_name=f"safeship/{svc}",
                image_tag_mutability=ecr.TagMutability.IMMUTABLE,
                encryption=ecr.RepositoryEncryption.KMS,
                encryption_key=data_key,
                lifecycle_rules=[ecr.LifecycleRule(max_image_count=30)],
                removal_policy=RemovalPolicy.DESTROY,
                empty_on_delete=True,
            )
            for svc in SERVICES
        }

        # Enhanced scanning: Amazon Inspector scans on push and rescans when new CVEs are published.
        inspector = cr.AwsCustomResource(
            self, "InspectorEcr",
            on_create=cr.AwsSdkCall(
                service="Inspector2", action="enable", parameters={"resourceTypes": ["ECR"]},
                physical_resource_id=cr.PhysicalResourceId.of("inspector-ecr"),
            ),
            on_delete=cr.AwsSdkCall(
                service="Inspector2", action="disable", parameters={"resourceTypes": ["ECR"]},
            ),
            policy=cr.AwsCustomResourcePolicy.from_statements([
                iam.PolicyStatement(actions=["inspector2:Enable", "inspector2:Disable"], resources=["*"]),
                iam.PolicyStatement(
                    actions=["iam:CreateServiceLinkedRole"], resources=["*"],
                    conditions={"StringEquals": {"iam:AWSServiceName": "inspector2.amazonaws.com"}},
                ),
            ]),
            install_latest_aws_sdk=False,
        )
        scanning = ecr.CfnRegistryScanningConfiguration(
            self, "EnhancedScanning", scan_type="ENHANCED",
            rules=[ecr.CfnRegistryScanningConfiguration.ScanningRuleProperty(
                scan_frequency="CONTINUOUS_SCAN",
                repository_filters=[ecr.CfnRegistryScanningConfiguration.RepositoryFilterProperty(
                    filter="safeship/*", filter_type="WILDCARD",
                )],
            )],
        )
        scanning.node.add_dependency(inspector)

        artifacts = s3.Bucket(
            self, "Artifacts",
            encryption=s3.BucketEncryption.KMS, encryption_key=data_key, bucket_key_enabled=True,
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL, enforce_ssl=True,
            lifecycle_rules=[s3.LifecycleRule(expiration=Duration.days(90))],
            removal_policy=RemovalPolicy.DESTROY, auto_delete_objects=True,
        )

        project = codebuild.Project(
            self, "Build",
            project_name="safeship-build",
            source=codebuild.Source.git_hub(
                owner=github_owner,
                repo=github_repo,
                report_build_status=True,
                webhook=True,
                # Only master: it changes only through pull requests that passed the checks.
                webhook_filters=[
                    codebuild.FilterGroup.in_event_of(codebuild.EventAction.PUSH).and_head_ref_is("^refs/heads/master$")
                ],
            ),
            build_spec=codebuild.BuildSpec.from_source_filename("buildspecs/build.yml"),
            environment=codebuild.BuildEnvironment(
                build_image=codebuild.LinuxBuildImage.from_code_build_image_id(
                    "aws/codebuild/amazonlinux-x86_64-standard:5.0"
                ),
                compute_type=codebuild.ComputeType.SMALL,
                privileged=True,  # Docker builds need the Docker daemon
                environment_variables={
                    **codeartifact_env(codeartifact, self.account),
                    "REGISTRY": codebuild.BuildEnvironmentVariable(
                        value=f"{self.account}.dkr.ecr.{self.region}.amazonaws.com"
                    ),
                    "COSIGN_KEY": codebuild.BuildEnvironmentVariable(value="awskms:///alias/safeship-cosign"),
                },
            ),
            artifacts=codebuild.Artifacts.s3(
                bucket=artifacts, path="builds", name="build", include_build_id=False, package_zip=False,
            ),
            encryption_key=data_key,
            timeout=Duration.minutes(30),
            logging=codebuild.LoggingOptions(
                cloud_watch=codebuild.CloudWatchLoggingOptions(
                    log_group=logs.LogGroup(
                        self, "Logs", retention=logs.RetentionDays.ONE_MONTH,
                        removal_policy=RemovalPolicy.DESTROY,
                    )
                )
            ),
        )
        # Artifacts land under builds/<commit SHA>/, named by the buildspec.
        project.node.default_child.add_property_override("Artifacts.OverrideArtifactName", True)
        use_github_connection(self, project, connection_arn)
        read_codeartifact(project, codeartifact)

        for repo in self.repositories.values():
            repo.grant_pull_push(project)
            repo.grant(project, "ecr:DescribeImages", "ecr:DescribeImageScanFindings")
        # Enhanced scan findings come from Inspector, which has no resource-level permissions.
        project.add_to_role_policy(iam.PolicyStatement(
            actions=["inspector2:ListFindings", "inspector2:ListCoverage"], resources=["*"],
        ))
        cosign_key.grant(project, "kms:Sign", "kms:GetPublicKey", "kms:DescribeKey")
