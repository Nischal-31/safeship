from dataclasses import dataclass

from aws_cdk import aws_codebuild as codebuild
from aws_cdk import aws_iam as iam
from constructs import Construct


@dataclass(frozen=True)
class CodeArtifactRepo:
    domain_name: str
    domain_arn: str
    repo_name: str
    repo_arn: str


def use_github_connection(scope: Construct, project: codebuild.Project, connection_arn: str) -> None:
    """Authenticate the project's GitHub source through CodeConnections instead of a stored token."""
    project.node.default_child.add_property_override(
        "Source.Auth", {"Type": "CODECONNECTIONS", "Resource": connection_arn}
    )
    # CodeBuild checks this permission when it creates the project, so it must exist first.
    policy = iam.Policy(scope, "UseConnection", roles=[project.role], statements=[
        iam.PolicyStatement(
            actions=["codeconnections:UseConnection", "codeconnections:GetConnectionToken", "codeconnections:GetConnection"],
            resources=[connection_arn],
        )
    ])
    project.node.default_child.add_dependency(policy.node.default_child)


def read_codeartifact(project: codebuild.Project, repo: CodeArtifactRepo) -> None:
    """Let the project log in to CodeArtifact and install packages from the repository."""
    project.add_to_role_policy(iam.PolicyStatement(
        actions=["codeartifact:GetAuthorizationToken"], resources=[repo.domain_arn],
    ))
    project.add_to_role_policy(iam.PolicyStatement(
        actions=["sts:GetServiceBearerToken"], resources=["*"],
        conditions={"StringEquals": {"sts:AWSServiceName": "codeartifact.amazonaws.com"}},
    ))
    project.add_to_role_policy(iam.PolicyStatement(
        actions=["codeartifact:GetRepositoryEndpoint", "codeartifact:ReadFromRepository"],
        resources=[repo.repo_arn],
    ))


def codeartifact_env(repo: CodeArtifactRepo, account: str) -> dict:
    return {
        "CODEARTIFACT_DOMAIN": codebuild.BuildEnvironmentVariable(value=repo.domain_name),
        "CODEARTIFACT_OWNER": codebuild.BuildEnvironmentVariable(value=account),
        "CODEARTIFACT_REPO": codebuild.BuildEnvironmentVariable(value=repo.repo_name),
    }
