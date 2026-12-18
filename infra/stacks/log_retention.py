import jsii
from aws_cdk import CfnResource, IAspect, RemovalPolicy
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_logs as logs
from constructs import IConstruct


@jsii.implements(IAspect)
class LambdaLogRetention:
    """Gives every Lambda function that has no log group of its own (CDK's custom-resource
    providers, such as auto_delete_objects and AwsCustomResource) one with a retention that
    is deleted with its stack. Otherwise Lambda creates /aws/lambda/<name> itself, with no
    expiry, and it outlives make down."""

    def visit(self, node: IConstruct) -> None:
        if not isinstance(node, CfnResource) or node.cfn_resource_type != "AWS::Lambda::Function":
            return
        if isinstance(node, lambda_.CfnFunction) and node.logging_config is not None:
            return
        log_group = logs.LogGroup(
            node.node.scope, f"{node.node.id}LogGroup",
            retention=logs.RetentionDays.TWO_WEEKS, removal_policy=RemovalPolicy.DESTROY,
        )
        node.add_property_override("LoggingConfig.LogGroup", log_group.log_group_name)
