import os

import aws_cdk as cdk

from stacks.build import BuildStack
from stacks.github_connection import GithubConnectionStack
from stacks.pr_checks import PrChecksStack

app = cdk.App()
ctx = app.node.try_get_context
# Tooling account: CDK_DEFAULT_ACCOUNT comes from the profile, e.g. --profile safeship-tooling.
tooling = cdk.Environment(account=os.environ["CDK_DEFAULT_ACCOUNT"], region=ctx("region"))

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
BuildStack(
    app,
    "SafeshipBuild",
    env=tooling,
    connection_arn=connection.connection_arn,
    github_owner=ctx("githubOwner"),
    github_repo=ctx("githubRepo"),
    codeartifact=pr_checks.codeartifact,
)
app.synth()
