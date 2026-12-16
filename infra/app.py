import os

import aws_cdk as cdk

from stacks.app_env import AppEnvStack
from stacks.build import BuildStack
from stacks.github_connection import GithubConnectionStack
from stacks.pipeline import PipelineStack
from stacks.pr_checks import PrChecksStack

app = cdk.App()
ctx = app.node.try_get_context
region = ctx("region")
# Account IDs come from the environment (make sets them from the SSO profiles), not the repo.
tooling_account = os.environ["CDK_DEFAULT_ACCOUNT"]
environments = {"staging": os.environ["STAGING_ACCOUNT"]}
tooling = cdk.Environment(account=tooling_account, region=region)

connection = GithubConnectionStack(app, "SafeshipGithubConnection", env=tooling)
pr_checks = PrChecksStack(
    app,
    "SafeshipPrChecks",
    env=tooling,
    connection_arn=connection.connection_arn,
    github_owner=ctx("githubOwner"),
    github_repo=ctx("githubRepo"),
    github_user_id=ctx("githubUserId"),
)
build = BuildStack(
    app,
    "SafeshipBuild",
    env=tooling,
    deploy_accounts=[os.environ["STAGING_ACCOUNT"], os.environ["PRODUCTION_ACCOUNT"]],
)
PipelineStack(
    app,
    "SafeshipPipeline",
    env=tooling,
    connection_arn=connection.connection_arn,
    github_owner=ctx("githubOwner"),
    github_repo=ctx("githubRepo"),
    build=build,
    codeartifact=pr_checks.codeartifact,
    environments=environments,
)
for stage, account in environments.items():
    AppEnvStack(
        app,
        f"Safeship{stage.capitalize()}",
        env=cdk.Environment(account=account, region=region),
        stage=stage,
        tooling_account=tooling_account,
        bootstrap_image_tag=ctx("bootstrapImageTag"),
    )
app.synth()
