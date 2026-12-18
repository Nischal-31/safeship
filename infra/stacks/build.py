from aws_cdk import Duration, RemovalPolicy, Stack
from aws_cdk import aws_codebuild as codebuild
from aws_cdk import aws_ecr as ecr
from aws_cdk import aws_iam as iam
from aws_cdk import aws_kms as kms
from aws_cdk import aws_logs as logs
from aws_cdk import aws_s3 as s3
from aws_cdk import custom_resources as cr
from constructs import Construct

from stacks.common import CodeArtifactRepo, codeartifact_env, read_codeartifact

SERVICES = ("api", "orders", "notifier")


class BuildStack(Stack):
    """What build and sign needs in the tooling account: ECR repositories with Inspector
    scanning, the KMS data and Cosign keys, and the SBOM bucket. The CodeBuild project that
    uses them is created by build_project(), inside the pipeline stack."""

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        deploy_accounts: list[str],
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)

        # Customer-managed key for ECR and build artifacts.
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
        # Staging and production pull images from here; only the pipeline pushes.
        for repo in self.repositories.values():
            repo.add_to_resource_policy(iam.PolicyStatement(
                principals=[iam.AccountPrincipal(a) for a in deploy_accounts],
                actions=["ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer", "ecr:BatchCheckLayerAvailability"],
            ))
        for account in deploy_accounts:
            data_key.grant_decrypt(iam.AccountPrincipal(account))
        # notifier also runs as a Lambda function; Lambda pulls its image as a service.
        self.repositories["notifier"].add_to_resource_policy(iam.PolicyStatement(
            principals=[iam.ServicePrincipal("lambda.amazonaws.com")],
            actions=["ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer"],
            conditions={"StringLike": {"aws:sourceARN": [
                f"arn:aws:lambda:{self.region}:{a}:function:safeship-*" for a in deploy_accounts
            ]}},
        ))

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
                    actions=["iam:CreateServiceLinkedRole"],
                    resources=[f"arn:aws:iam::{self.account}:role/aws-service-role/inspector2.amazonaws.com/AWSServiceRoleForAmazonInspector2"],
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

        # Unversioned on purpose (Sonar S6252): build outputs expire after 90 days and a rebuild recreates them.
        artifacts = s3.Bucket(  # NOSONAR
            self, "Artifacts",
            encryption=s3.BucketEncryption.KMS, encryption_key=data_key, bucket_key_enabled=True,
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL, enforce_ssl=True,
            lifecycle_rules=[s3.LifecycleRule(expiration=Duration.days(90))],
            removal_policy=RemovalPolicy.DESTROY, auto_delete_objects=True,
        )

        self.data_key = data_key
        self.cosign_key = cosign_key
        self.artifacts = artifacts



def build_project(scope: Construct, build: BuildStack, codeartifact: CodeArtifactRepo) -> codebuild.PipelineProject:
    """The pipeline's build stage: builds each image, pushes it to ECR by commit SHA, waits for
    Inspector, writes a CycloneDX SBOM and signs the digest with Cosign. The pipeline passes
    TAG, the commit SHA. Runs buildspecs/build.yml."""
    stack = Stack.of(scope)
    project = codebuild.PipelineProject(
        scope, "Build",
        project_name="safeship-build",
        build_spec=codebuild.BuildSpec.from_source_filename("buildspecs/build.yml"),
        environment=codebuild.BuildEnvironment(
            build_image=codebuild.LinuxBuildImage.from_code_build_image_id(
                "aws/codebuild/amazonlinux-x86_64-standard:5.0"
            ),
            compute_type=codebuild.ComputeType.SMALL,
            privileged=True,  # Docker builds need the Docker daemon
            environment_variables={
                **codeartifact_env(codeartifact, stack.account),
                "REGISTRY": codebuild.BuildEnvironmentVariable(
                    value=f"{stack.account}.dkr.ecr.{stack.region}.amazonaws.com"
                ),
                "COSIGN_KEY": codebuild.BuildEnvironmentVariable(value="awskms:///alias/safeship-cosign"),
                "ARTIFACTS_BUCKET": codebuild.BuildEnvironmentVariable(value=build.artifacts.bucket_name),
            },
        ),
        encryption_key=build.data_key,
        timeout=Duration.minutes(30),
        logging=codebuild.LoggingOptions(
            cloud_watch=codebuild.CloudWatchLoggingOptions(
                log_group=logs.LogGroup(
                    scope, "BuildLogs", retention=logs.RetentionDays.ONE_MONTH,
                    removal_policy=RemovalPolicy.DESTROY,
                )
            )
        ),
    )
    read_codeartifact(project, codeartifact)
    build.artifacts.grant_put(project)
    for repo in build.repositories.values():
        repo.grant_pull_push(project)
        repo.grant(project, "ecr:DescribeImages", "ecr:DescribeImageScanFindings")
    # Enhanced scan findings come from Inspector, which has no resource-level permissions.
    project.add_to_role_policy(iam.PolicyStatement(
        actions=["inspector2:ListFindings", "inspector2:ListCoverage"], resources=["*"],
    ))
    build.cosign_key.grant(project, "kms:Sign", "kms:GetPublicKey", "kms:DescribeKey")
    return project
