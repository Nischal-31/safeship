import aws_cdk as cdk
from aws_cdk.assertions import Match, Template

from stacks.notifications import NotificationsStack


def test_release_events_go_to_slack_with_the_webhook_kept_in_secrets_manager():
    stack = NotificationsStack(
        cdk.App(), "N", env=cdk.Environment(account="111111111111", region="us-east-1"), pipeline_name="safeship",
    )
    t = Template.from_stack(stack)
    endpoint = next(iter(t.find_resources("AWS::Events::ApiDestination").values()))["Properties"]["InvocationEndpoint"]
    assert endpoint.startswith("{{resolve:secretsmanager:safeship/slack-webhook")
    t.resource_count_is("AWS::Events::Rule", 3)
    t.has_resource_properties("AWS::Events::Rule", {"EventPattern": Match.object_like({
        "detail": {"pipeline": ["safeship"], "state": ["STARTED"], "type": {"category": ["Approval"]}},
    })})
