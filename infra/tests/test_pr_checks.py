import aws_cdk as cdk
from aws_cdk.assertions import Match, Template

from stacks.pr_checks import PrChecksStack

ARN = "arn:aws:codeconnections:us-east-1:111111111111:connection/abc"


def template() -> Template:
    app = cdk.App()
    stack = PrChecksStack(
        app, "Test", env=cdk.Environment(account="111111111111", region="us-east-1"),
        connection_arn=ARN, github_owner="o", github_repo="r", github_user_id="42",
    )
    return Template.from_stack(stack)


def test_only_owner_pull_requests_trigger_builds():
    template().has_resource_properties("AWS::CodeBuild::Project", {
        "Triggers": {"Webhook": True, "FilterGroups": [[
            {"Type": "EVENT", "Pattern": "PULL_REQUEST_CREATED, PULL_REQUEST_UPDATED, PULL_REQUEST_REOPENED"},
            {"Type": "ACTOR_ACCOUNT_ID", "Pattern": "42"},
        ]]},
    })


def test_reports_status_through_codeconnections():
    template().has_resource_properties("AWS::CodeBuild::Project", {
        "Source": Match.object_like({
            "ReportBuildStatus": True,
            "Auth": {"Type": "CODECONNECTIONS", "Resource": ARN},
        }),
    })


def test_pypi_reaches_public_pypi_only_through_store():
    t = template()
    t.has_resource_properties("AWS::CodeArtifact::Repository", {
        "RepositoryName": "pypi-store", "ExternalConnections": ["public:pypi"],
    })
    t.has_resource_properties("AWS::CodeArtifact::Repository", {
        "RepositoryName": "pypi", "ExternalConnections": Match.absent(),
    })
