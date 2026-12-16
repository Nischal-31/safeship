from aws_cdk import CfnOutput, Stack
from aws_cdk import aws_codeconnections as codeconnections
from constructs import Construct


class GithubConnectionStack(Stack):
    """GitHub connection for the tooling account.

    A new connection stays PENDING until someone approves it once in the console
    (Developer Tools > Settings > Connections), which installs the AWS GitHub App.
    """

    def __init__(self, scope: Construct, construct_id: str, **kwargs) -> None:
        super().__init__(scope, construct_id, **kwargs)
        connection = codeconnections.CfnConnection(
            self, "Github", connection_name="safeship-github", provider_type="GitHub"
        )
        self.connection_arn = connection.attr_connection_arn
        CfnOutput(self, "ConnectionArn", value=self.connection_arn)
