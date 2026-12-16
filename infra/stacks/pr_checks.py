from aws_cdk import Duration, RemovalPolicy, Stack
from aws_cdk import aws_codeartifact as codeartifact
from aws_cdk import aws_codebuild as codebuild
from aws_cdk import aws_iam as iam
from aws_cdk import aws_logs as logs
from constructs import Construct


class PrChecksStack(Stack):
    """Pull request checks: CodeBuild runs buildspecs/pr-checks.yml on every PR
    and reports the result to GitHub as a commit status."""

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        connection_arn: str,
        github_owner: str,
        github_repo: str,
        github_user_id: str,
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)

        # CodeArtifact: builds install Python packages only through this repository,
        # which proxies and caches public PyPI.
        domain = codeartifact.CfnDomain(self, "Domain", domain_name="safeship")
        store = codeartifact.CfnRepository(
            self, "PypiStore", domain_name=domain.attr_name, repository_name="pypi-store",
            external_connections=["public:pypi"],
        )
        pypi = codeartifact.CfnRepository(
            self, "Pypi", domain_name=domain.attr_name, repository_name="pypi",
            upstreams=[store.attr_name],
        )

        project = codebuild.Project(
            self, "PrChecks",
            project_name="safeship-pr-checks",
            source=codebuild.Source.git_hub(
                owner=github_owner,
                repo=github_repo,
                report_build_status=True,
                webhook=True,
                webhook_filters=[
                    codebuild.FilterGroup.in_event_of(
                        codebuild.EventAction.PULL_REQUEST_CREATED,
                        codebuild.EventAction.PULL_REQUEST_UPDATED,
                        codebuild.EventAction.PULL_REQUEST_REOPENED,
                    )
                    # The repo is public: only PRs opened by the owner run with this role,
                    # so a stranger's PR cannot run code that reads the CodeArtifact token.
                    .and_actor_account_is(github_user_id)
                ],
            ),
            build_spec=codebuild.BuildSpec.from_source_filename("buildspecs/pr-checks.yml"),
            environment=codebuild.BuildEnvironment(
                build_image=codebuild.LinuxBuildImage.from_code_build_image_id(
                    "aws/codebuild/amazonlinux-x86_64-standard:5.0"
                ),
                compute_type=codebuild.ComputeType.SMALL,
                environment_variables={
                    "CODEARTIFACT_DOMAIN": codebuild.BuildEnvironmentVariable(value=domain.attr_name),
                    "CODEARTIFACT_OWNER": codebuild.BuildEnvironmentVariable(value=self.account),
                    "CODEARTIFACT_REPO": codebuild.BuildEnvironmentVariable(value=pypi.attr_name),
                },
            ),
            timeout=Duration.minutes(20),
            logging=codebuild.LoggingOptions(
                cloud_watch=codebuild.CloudWatchLoggingOptions(
                    log_group=logs.LogGroup(
                        self, "Logs", retention=logs.RetentionDays.ONE_MONTH,
                        removal_policy=RemovalPolicy.DESTROY,
                    )
                )
            ),
        )
        # Authenticate to GitHub through the CodeConnections GitHub App instead of a stored token.
        project.node.default_child.add_property_override(
            "Source.Auth", {"Type": "CODECONNECTIONS", "Resource": connection_arn}
        )
        # CodeBuild checks this permission when it creates the project, so it must exist first.
        use_connection = iam.Policy(self, "UseConnection", roles=[project.role], statements=[
            iam.PolicyStatement(
                actions=["codeconnections:UseConnection", "codeconnections:GetConnectionToken", "codeconnections:GetConnection"],
                resources=[connection_arn],
            )
        ])
        project.node.default_child.add_dependency(use_connection.node.default_child)
        project.add_to_role_policy(iam.PolicyStatement(
            actions=["codeartifact:GetAuthorizationToken"], resources=[domain.attr_arn],
        ))
        project.add_to_role_policy(iam.PolicyStatement(
            actions=["sts:GetServiceBearerToken"], resources=["*"],
            conditions={"StringEquals": {"sts:AWSServiceName": "codeartifact.amazonaws.com"}},
        ))
        project.add_to_role_policy(iam.PolicyStatement(
            actions=["codeartifact:GetRepositoryEndpoint", "codeartifact:ReadFromRepository"],
            resources=[pypi.attr_arn],
        ))
